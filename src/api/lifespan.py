import asyncio
import time
import traceback
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, Optional

from fastapi import FastAPI
from langchain_mongodb import MongoDBAtlasVectorSearch
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import OperationFailure

from src.api.dependencies.injectables import get_embedding_model
from src.api.schemas import RecordData
from src.api.services.indexing_service import IndexingService
from src.api.services.query_log_service import QUERY_LOGS_COLLECTION
from src.core.config import settings
from src.mongo import get_asyncmongo_db, get_mongo_db
from src.mongo.models import (
    CalendarEvent,
    Candidacy,
    Election,
    ElectoralCalendar,
    NewsVerification,
    QuestionsAndAnswers,
)

# Where the change stream position of each watched collection is saved, so that changes made
# while the server was asleep or restarting are indexed when it starts again.
CHANGE_STREAM_STATE_COLLECTION = "change_stream_state"
# Error codes meaning the saved position is no longer in the oplog (or is unusable).
HISTORY_LOST_CODES = {
    260,
    280,
    286,
}  # InvalidResumeToken, ChangeStreamFatalError, ChangeStreamHistoryLost
TOKEN_SAVE_INTERVAL_SECONDS = 60
RETRY_DELAY_SECONDS = 10

WATCHED_COLLECTIONS = [
    NewsVerification.__collection_name__,
    Election.__collection_name__,
    ElectoralCalendar.__collection_name__,
    CalendarEvent.__collection_name__,
    Candidacy.__collection_name__,
    QuestionsAndAnswers.__collection_name__,
]


async def load_resume_token(async_db: AsyncDatabase, collection_name: str) -> Optional[Any]:
    state = await async_db[CHANGE_STREAM_STATE_COLLECTION].find_one({"_id": collection_name})
    return state.get("resume_token") if state else None


async def save_resume_token(async_db: AsyncDatabase, collection_name: str, token: Any) -> None:
    await async_db[CHANGE_STREAM_STATE_COLLECTION].update_one(
        {"_id": collection_name},
        {"$set": {"resume_token": token, "updated_at": datetime.now(UTC)}},
        upsert=True,
    )


async def process_change(change: dict, collection_name: str, service: IndexingService) -> None:
    actions = {
        "insert": service.index_record,
        "update": service.index_record,
        "replace": service.index_record,
        "delete": service.delete_index,
    }
    action = actions.get(change["operationType"])
    if action is None:
        return
    try:
        data = RecordData(
            _ids=[str(change["documentKey"]["_id"])],
            collection_name=collection_name,
        )
        await action(data)
    except Exception:
        print(
            f"Error processing {change.get('operationType', 'unknown')} "
            f"operation in '{collection_name}'"
        )
        traceback.print_exc()


async def watch_once(collection_name: str, service: IndexingService, async_db: AsyncDatabase):
    """Follow one collection's change stream, resuming from the saved position if any."""
    token = await load_resume_token(async_db, collection_name)

    collection = async_db[collection_name]
    async with await collection.watch(resume_after=token, max_await_time_ms=10_000) as stream:
        if token is None:
            # No saved position (first start with this feature, or history was lost): changes
            # made while the server was down are unknown, so rebuild this collection's index.
            # The stream is already open, so changes made during the rebuild are not missed.
            print(f"Sin posición guardada para '{collection_name}': reindexando la colección...")
            await service.reindex_collection(collection_name)

        # Save the starting position right away, so a restart soon after this one resumes here
        # instead of rebuilding the whole index again.
        last_saved_token = token
        if stream.resume_token is not None and stream.resume_token != token:
            await save_resume_token(async_db, collection_name, stream.resume_token)
            last_saved_token = stream.resume_token
        last_saved_at = time.monotonic()
        while stream.alive:
            change = await stream.try_next()
            if change is not None:
                await process_change(change, collection_name, service)

            current = stream.resume_token
            due = time.monotonic() - last_saved_at >= TOKEN_SAVE_INTERVAL_SECONDS
            if current is not None and current != last_saved_token and (change or due):
                await save_resume_token(async_db, collection_name, current)
                last_saved_token = current
                last_saved_at = time.monotonic()


async def watch_collection(collection_name: str, service: IndexingService, async_db: AsyncDatabase):
    """Keep indexing a collection's changes, recovering from errors and lost history."""
    while True:
        try:
            await watch_once(collection_name, service, async_db)
        except asyncio.CancelledError:
            raise
        except OperationFailure as e:
            if e.code in HISTORY_LOST_CODES:
                print(f"Historial de cambios perdido para '{collection_name}': se reindexará.")
                await async_db[CHANGE_STREAM_STATE_COLLECTION].delete_one({"_id": collection_name})
            else:
                print(f"Error en el monitoreo de '{collection_name}'")
                traceback.print_exc()
            await asyncio.sleep(RETRY_DELAY_SECONDS)
        except Exception:
            print(f"Error en el monitoreo de '{collection_name}'")
            traceback.print_exc()
            await asyncio.sleep(RETRY_DELAY_SECONDS)


@asynccontextmanager
async def lifespan(app: FastAPI):
    async_db = await get_asyncmongo_db()
    db = get_mongo_db()
    emb_model = get_embedding_model()
    collection = db.get_collection(settings.mongo.collection_name)
    vectordb = MongoDBAtlasVectorSearch(
        collection=collection,
        embedding=emb_model,
        index_name=settings.mongo.index_name,
        relevance_score_fn="cosine",
    )
    service = IndexingService(vectordb)

    try:
        db[QUERY_LOGS_COLLECTION].create_index("created_at", name="created_at_idx")
    except Exception:
        traceback.print_exc()

    print("Initializing database monitoring...")
    background_tasks = [
        asyncio.create_task(watch_collection(coll, service, async_db))
        for coll in WATCHED_COLLECTIONS
    ]
    yield
    for task in background_tasks:
        task.cancel()
    print("Stopping database monitoring...")
