import asyncio
import traceback
from datetime import UTC, datetime
from typing import Literal

from pymongo.database import Database

QUERY_LOGS_COLLECTION = "query_logs"

Channel = Literal["web", "telegram"]
Status = Literal["ok", "error"]


class QueryLogService:
    """Stores one anonymous record per question answered by the chatbot.

    Only usage metadata is kept (date, channel, detected topics, duration and outcome): never the
    text of the question, IP addresses or Telegram chat ids. It is meant for usage statistics,
    e.g. how many questions were asked per month.
    """

    def __init__(self, db: Database) -> None:
        self.__collection = db[QUERY_LOGS_COLLECTION]

    def _insert(self, record: dict) -> None:
        self.__collection.insert_one(record)

    async def record(
        self,
        channel: Channel,
        status: Status,
        topics: list[str] | None,
        duration_ms: int,
    ) -> None:
        record = {
            "created_at": datetime.now(UTC),
            "channel": channel,
            "status": status,
            "topics": topics or [],
            "duration_ms": duration_ms,
        }
        try:
            await asyncio.to_thread(self._insert, record)
        except Exception:
            # Statistics must never break a conversation.
            print("ERROR: no se pudo registrar la consulta en query_logs")
            traceback.print_exc()
