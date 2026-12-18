import traceback
from typing import Optional, Sequence

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage

from src.agent.commands import AsyncClassifyTopic, AsyncRAGRetrieve, BuildTopicContext
from src.agent.context_managers.prompts import CHAT_RESPONSE_PROMPT
from src.agent.schemas import AgentResponseChunk, Platform
from src.core.tools import get_bo_current_datetime_str


GENERIC_ERROR_MESSAGE = "Lo siento, ocurrió un problema al procesar tu consulta. Por favor, intenta de nuevo en unos minutos."


class AsyncAgent:
    """Answers a conversation using only information retrieved from the database.

    Steps: classify the query into topics, build the context for those topics (vector search
    plus MongoDB lookups) and ask the chat model to answer with that context.
    """

    def __init__(
        self,
        chat_model: BaseChatModel,
        classify_topic: AsyncClassifyTopic,
        rag_retrieve: AsyncRAGRetrieve,
        build_topic_context: BuildTopicContext,
    ):
        """Args:
        chat_model: Model that writes the final answer.
        classify_topic: Rewrites the query and detects its topics.
        rag_retrieve: Generic vector search over the indexed documents.
        build_topic_context: Builds the context text for the detected topics.
        """
        self.chat_model = chat_model
        self.classify_topic = classify_topic
        self.rag_retrieve = rag_retrieve
        self.build_topic_context = build_topic_context

    async def _classify(self, messages: Sequence[BaseMessage], meta: Optional[dict]):
        topic_selections = await self.classify_topic(messages)
        if meta is not None:
            meta["topics"] = [selection.topic.value for selection in topic_selections]
        return topic_selections

    def _prompt_messages(self, topic_selections, context: str, platform: Platform):
        prompt = CHAT_RESPONSE_PROMPT.format(
            content=context,
            platform="Markdown" if platform is Platform.WEB else platform.value,
            date=get_bo_current_datetime_str(),
        )
        return [
            SystemMessage(content=prompt),
            HumanMessage(content=topic_selections[0].user_query),
            SystemMessage(content=topic_selections[0].description),
        ]

    async def stream(
        self,
        messages: Sequence[BaseMessage],
        platform: Platform = Platform.WEB,
        meta: Optional[dict] = None,
    ):
        """Stream response chunks for a conversation.

        Args:
            messages: Conversation in chronological order; the last message is the user's query.
            platform: Platform the answer is formatted for.
            meta: Optional dict that receives the detected topics under "topics".

        Yields:
            AgentResponseChunk: progress messages, then the answer text.
        """
        try:
            yield AgentResponseChunk(content="Analizando consulta ...")
            topic_selections = await self._classify(messages, meta)

            yield AgentResponseChunk(content="Obteniendo información...")
            context: str = await self.build_topic_context(topic_selections)

            yield AgentResponseChunk(content="Procesando información...")
            context_messages = self._prompt_messages(topic_selections, context, platform)

            yield AgentResponseChunk(content="Generando respuesta...")
            async for chunk in self.chat_model.astream(context_messages):
                yield AgentResponseChunk(content=str(chunk.content), type="text")

            yield AgentResponseChunk(content="", type="text", done=True)

        except Exception:
            traceback.print_exc()
            yield AgentResponseChunk(content=GENERIC_ERROR_MESSAGE, type="error", done=True)
            raise

    async def invoke(
        self,
        messages: Sequence[BaseMessage],
        platform: Platform = Platform.WEB,
        meta: Optional[dict] = None,
    ) -> str:
        """Generate a complete answer for a conversation.

        Args:
            messages: Conversation in chronological order; the last message is the user's query.
            platform: Platform the answer is formatted for.
            meta: Optional dict that receives the detected topics under "topics".

        Returns:
            str: The generated answer.
        """
        topic_selections = await self._classify(messages, meta)
        context = await self.build_topic_context(topic_selections)
        context_messages = self._prompt_messages(topic_selections, context, platform)
        output = await self.chat_model.ainvoke(context_messages)
        return str(output.content)
