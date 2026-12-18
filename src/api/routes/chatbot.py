import hmac
import json
import os
import re
import traceback
from json import JSONDecodeError
from typing import Any, Dict

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    WebSocket,
    WebSocketDisconnect,
)
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import ValidationError
from telegram import Bot

from src.agent.schemas import AgentResponseChunk
from src.api.dependencies import AgentDep
from src.api.dependencies.injectables import MongoDBDep
from src.api.dependencies.rate_limit_dep import LimitEndpoint, LimitWebSocket
from src.api.schemas import QueryRequest
from src.core.config import settings


def limpiar_markdown(texto: str) -> str:
    texto = re.sub(r"(\*\*|__|\*|_)", "", texto)
    texto = re.sub(r"#+\s", "", texto)
    texto = re.sub(r"^\s*[\*\-]\s*|\d+\.\s*", "", texto, flags=re.MULTILINE)
    texto = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", texto)
    return texto.strip()


def verify_telegram_secret(
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
) -> None:
    """Reject webhook calls that do not come from Telegram.

    Telegram sends the secret_token given to setWebhook in this header. Without this check anyone
    could call the webhook, spend LLM credits and make the bot message any chat_id.
    """
    expected = settings.telegram_webhook_secret
    if expected is None or not expected.get_secret_value():
        print("ERROR: TELEGRAM_WEBHOOK_SECRET no está configurado; se rechaza el webhook.")
        raise HTTPException(status_code=403, detail="Forbidden")

    received = x_telegram_bot_api_secret_token or ""
    if not hmac.compare_digest(received.encode(), expected.get_secret_value().encode()):
        raise HTTPException(status_code=403, detail="Forbidden")


chatbot_router = APIRouter(prefix="/chatbot", tags=["Chatbot"])


@chatbot_router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket, agent: AgentDep, db: MongoDBDep):
    """
    Handles WebSocket connections for real-time chatbot interaction.

    Args:
        websocket (WebSocket): The WebSocket connection.
        agent (AsyncAgent): The chatbot agent dependency.

    Raises:
        ValidationError: If the received data is not valid.
        JSONDecodeError: If the received data is not valid JSON.
        WebSocketDisconnect: If the WebSocket connection is disconnected.
        Exception: For any unexpected errors.
    """
    limit = LimitWebSocket(10, 1)
    await websocket.accept()

    try:
        data = await websocket.receive_json()

        # limit request per ip
        await limit(websocket, db)

        query = QueryRequest.model_validate(data)

        messages = [HumanMessage(content=query.content)] + [
            HumanMessage(content=msg.content)
            if msg.role == "user"
            else AIMessage(content=msg.content)
            for msg in query.history
        ]

        async for token in agent.stream(messages):
            await websocket.send_text(token.model_dump_json())
        await websocket.close()

    except ValidationError as e:
        # TODO: Standardize error responses
        res = AgentResponseChunk(content=f"{json.dumps(e.json())}", type="error", done=True)
        await websocket.send_text(res.model_dump_json())
        await websocket.close(code=1008)

    except HTTPException as e:
        res = AgentResponseChunk(content=e.detail, type="error", done=True)
        await websocket.send_text(res.model_dump_json())
        await websocket.close(code=1008, reason=res.content)

    except JSONDecodeError as e:
        res = AgentResponseChunk(
            content=f"ERROR de decodificación JSON: {e}", type="error", done=True
        )
        await websocket.send_text(res.model_dump_json())
        await websocket.close(code=1003)

    except WebSocketDisconnect:
        await websocket.close()

    except Exception as e:
        res = AgentResponseChunk(content=f"ERROR inesperado: {str(e)}", type="error", done=True)
        await websocket.send_text(res.model_dump_json())
        await websocket.close(code=1011)


@chatbot_router.post(
    "/webhook",
    dependencies=[Depends(verify_telegram_secret), Depends(LimitEndpoint(10, 1))],
)
async def telegram_webhook(
    update: Dict[str, Any],
    agent: AgentDep,
):
    try:
        if not update or "message" not in update or "chat" not in update["message"]:
            return {"status": "ok", "detail": "Update no válido o sin mensaje."}

        message = update["message"]
        chat_id = message["chat"]["id"]
        text = message.get("text", "")

        if not text:
            return {"status": "ok", "detail": "Mensaje de texto vacío."}

        response_de_la_ia = await agent.invoke([HumanMessage(content=text)])

        texto_para_telegram = limpiar_markdown(response_de_la_ia)

        TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
        if TELEGRAM_TOKEN:
            bot = Bot(token=TELEGRAM_TOKEN)
            await bot.send_message(chat_id=chat_id, text=texto_para_telegram)
        else:
            print("ERROR: TELEGRAM_TOKEN no está configurado.")

        return {"status": "success"}

    except Exception as e:
        print("error")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Error processing message: {str(e)}")
