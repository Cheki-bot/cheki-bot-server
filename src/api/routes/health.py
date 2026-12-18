from fastapi import APIRouter

health_router = APIRouter(tags=["Health"])


@health_router.get("/health")
async def health() -> dict:
    """Lightweight liveness check: used to wake the server up and to keep it awake."""
    return {"status": "ok"}
