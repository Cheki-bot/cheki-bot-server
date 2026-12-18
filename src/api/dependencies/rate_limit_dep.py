import asyncio
from abc import ABC, abstractmethod
from typing import Any

from fastapi import HTTPException, Request, WebSocket

from src.api.dependencies.injectables import MongoDBDep
from src.core.config import settings
from src.core.rate_limiting import RateLimiter


class LimitRequest(ABC):
    def __init__(self, max_requests=10, window_minutes=1):
        self.max_requests = max_requests
        self.window_minutes = window_minutes

    def get_client_identifier(self, conn: Request | WebSocket):
        """Return the client IP, using only X-Forwarded-For entries added by trusted proxies.

        The leftmost entries of X-Forwarded-For are whatever the client sent, so trusting them
        lets anyone bypass the limit with a fake IP per request. Each trusted proxy appends the
        address it saw, so the real client IP is `trusted_proxy_hops` entries from the right.
        """
        forwarded_for = conn.headers.get("x-forwarded-for")
        hops = settings.trusted_proxy_hops
        if forwarded_for and hops > 0:
            ips = [ip.strip() for ip in forwarded_for.split(",") if ip.strip()]
            if ips:
                return ips[-hops] if len(ips) >= hops else ips[0]
        return conn.client.host if conn.client else "unknown"

    def rate_limit_dependency(
        self,
        endpoint: str,
        conn: Request | WebSocket,
        rate_limiter: RateLimiter,
    ):
        identifier = self.get_client_identifier(conn)
        allowed, error_message = rate_limiter.is_allowed(identifier, endpoint)

        if not allowed:
            raise HTTPException(status_code=429, detail=error_message)

        return True

    def _check(self, endpoint: str, conn: Request | WebSocket, db) -> bool:
        # Blocking MongoDB calls run in a worker thread so they do not stall other users.
        rate_limiter = RateLimiter(db, self.max_requests, self.window_minutes)
        return self.rate_limit_dependency(endpoint, conn, rate_limiter)

    @abstractmethod
    def get_endpoint_identifier(self, *args, **kwargs) -> str: ...


class LimitWebSocket(LimitRequest):
    def __init__(self, max_requests=10, window_minutes=1):
        self.max_requests = max_requests
        self.window_minutes = window_minutes

    def get_endpoint_identifier(self, websocket: WebSocket) -> str:
        return f"WS {websocket.url.path}"

    async def __call__(self, websocket: WebSocket, db: MongoDBDep) -> Any:
        endpoint = self.get_endpoint_identifier(websocket)
        return await asyncio.to_thread(self._check, endpoint, websocket, db)


class LimitEndpoint(LimitRequest):
    def __init__(self, max_requests=10, window_minutes=1):
        self.max_requests = max_requests
        self.window_minutes = window_minutes

    def get_endpoint_identifier(self, request: Request) -> str:
        return f"{request.method}:{request.url.path}"

    async def __call__(self, request: Request, db: MongoDBDep):
        endpoint = self.get_endpoint_identifier(request)
        return await asyncio.to_thread(self._check, endpoint, request, db)
