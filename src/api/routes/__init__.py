from fastapi import APIRouter

from .chatbot import chatbot_router
from .health import health_router

api = APIRouter(prefix="/api")
api.include_router(chatbot_router)
api.include_router(health_router)
