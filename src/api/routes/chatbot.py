import hmac
import json
import re
import time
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
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from pydantic import ValidationError
from telegram import Bot

from src.agent.agent import GENERIC_ERROR_MESSAGE
from src.agent.schemas import AgentResponseChunk, Platform
from src.api.dependencies import AgentDep
from src.api.dependencies.injectables import MongoDBDep
from src.api.dependencies.rate_limit_dep import LimitEndpoint, LimitWebSocket
from src.api.schemas import QueryRequest
from src.api.services.query_log_service import QueryLogService, Status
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


def build_conversation(query: QueryRequest) -> list[BaseMessage]:
    """Return the conversation in chronological order, ending with the current query.

    The web client already sends the current query as the last history item, so it is only
    appended when it is missing.
    """
    messages: list[BaseMessage] = [
        HumanMessage(content=msg.content) if msg.role == "user" else AIMessage(content=msg.content)
        for msg in query.history
    ]
    last = query.history[-1] if query.history else None
    if last is None or last.role != "user" or last.content != query.content:
        messages.append(HumanMessage(content=query.content))
    return messages


def elapsed_ms(start: float) -> int:
    return int((time.perf_counter() - start) * 1000)


@chatbot_router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket, agent: AgentDep, db: MongoDBDep):
    """Handle one question over WebSocket and stream the answer back.

    The client sends {"content": ..., "history": [...]} and receives AgentResponseChunk JSON
    messages until one has done=true.
    """
    limit = LimitWebSocket(10, 1)
    await websocket.accept()

    try:
        data = await websocket.receive_json()

        # limit request per ip
        await limit(websocket, db)

        query = QueryRequest.model_validate(data)
        messages = build_conversation(query)

    except ValidationError as e:
        res = AgentResponseChunk(content=f"{json.dumps(e.json())}", type="error", done=True)
        await websocket.send_text(res.model_dump_json())
        await websocket.close(code=1008)
        return

    except HTTPException as e:
        res = AgentResponseChunk(content=e.detail, type="error", done=True)
        await websocket.send_text(res.model_dump_json())
        await websocket.close(code=1008, reason=res.content)
        return

    except JSONDecodeError:
        res = AgentResponseChunk(content="Formato de mensaje inválido.", type="error", done=True)
        await websocket.send_text(res.model_dump_json())
        await websocket.close(code=1003)
        return

    except WebSocketDisconnect:
        return

    except Exception:
        traceback.print_exc()
        res = AgentResponseChunk(content=GENERIC_ERROR_MESSAGE, type="error", done=True)
        await websocket.send_text(res.model_dump_json())
        await websocket.close(code=1011)
        return

    start = time.perf_counter()
    meta: dict = {}
    status: Status = "error"
    try:
        async for token in agent.stream(messages, meta=meta):
            await websocket.send_text(token.model_dump_json())
        status = "ok"
        await websocket.close()

    except WebSocketDisconnect:
        pass

    except Exception:
        # The agent already sent an error chunk to the client before raising.
        traceback.print_exc()
        try:
            await websocket.close(code=1011)
        except Exception:
            pass

    finally:
        await QueryLogService(db).record("web", status, meta.get("topics"), elapsed_ms(start))


@chatbot_router.post(
    "/webhook",
    dependencies=[Depends(verify_telegram_secret), Depends(LimitEndpoint(10, 1))],
)
async def telegram_webhook(
    update: Dict[str, Any],
    agent: AgentDep,
    db: MongoDBDep,
):
    if not update or "message" not in update or "chat" not in update["message"]:
        return {"status": "ok", "detail": "Update no válido o sin mensaje."}

    message = update["message"]
    chat_id = message["chat"]["id"]
    text = message.get("text", "")

    if not text:
        return {"status": "ok", "detail": "Mensaje de texto vacío."}

    start = time.perf_counter()
    meta: dict = {}
    status: Status = "error"
    try:
        response_de_la_ia = await agent.invoke(
            [HumanMessage(content=text)], platform=Platform.TELEGRAM, meta=meta
        )
        status = "ok"
    except Exception:
        traceback.print_exc()
        response_de_la_ia = GENERIC_ERROR_MESSAGE
    finally:
        await QueryLogService(db).record("telegram", status, meta.get("topics"), elapsed_ms(start))

    texto_para_telegram = limpiar_markdown(response_de_la_ia)

    telegram_token = settings.telegram_token.get_secret_value()
    if not telegram_token:
        print("ERROR: TELEGRAM_TOKEN no está configurado.")
        return {"status": "error"}

    try:
        await Bot(token=telegram_token).send_message(chat_id=chat_id, text=texto_para_telegram)
    except Exception:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail="Error sending the Telegram message")

    return {"status": "success"}
