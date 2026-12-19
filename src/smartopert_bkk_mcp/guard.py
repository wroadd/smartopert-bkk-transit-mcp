"""ASGI abuse protection: per-IP rate limits, timeouts, and key redaction."""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict, deque
from typing import Callable

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .keys import extract_api_key, reset_request_api_key, set_request_api_key

MCP_PATHS = ("/mcp", "/sse", "/messages")
RATE_LIMIT = 60
RATE_WINDOW_SECONDS = 60
REQUEST_TIMEOUT_SECONDS = 50


class SlidingWindowLimiter:
    def __init__(self, limit: int = RATE_LIMIT, window: float = RATE_WINDOW_SECONDS) -> None:
        self.limit = limit
        self.window = window
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, identity: str) -> bool:
        now = time.monotonic()
        hits = self._hits[identity]
        cutoff = now - self.window
        while hits and hits[0] < cutoff:
            hits.popleft()
        if len(hits) >= self.limit:
            return False
        hits.append(now)
        if len(self._hits) > 10_000:
            self._prune(cutoff)
        return True

    def _prune(self, cutoff: float) -> None:
        stale = [key for key, hits in self._hits.items() if not hits or hits[-1] < cutoff]
        for key in stale:
            self._hits.pop(key, None)


LIMITER = SlidingWindowLimiter()


def client_ip(scope: Scope) -> str:
    headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
    forwarded = headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip() or "unknown"
    real_ip = headers.get("x-real-ip", "").strip()
    if real_ip:
        return real_ip
    client = scope.get("client")
    if client:
        return client[0]
    return "unknown"


def _headers_dict(scope: Scope) -> dict[str, str]:
    return {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}


class GuardMiddleware:
    """Rate-limit MCP traffic, time out slow requests, and bind the caller key."""

    def __init__(
        self,
        app: ASGIApp,
        limiter: SlidingWindowLimiter | None = None,
        timeout: float = REQUEST_TIMEOUT_SECONDS,
        is_limited: Callable[[str], bool] | None = None,
    ) -> None:
        self.app = app
        self.limiter = limiter or LIMITER
        self.timeout = timeout
        self.is_limited = is_limited or (lambda path: path.startswith(MCP_PATHS))

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path") or ""
        headers = _headers_dict(scope)
        query = scope.get("query_string") or b""
        key = extract_api_key(headers, query)
        token = set_request_api_key(key)
        try:
            if self.is_limited(path):
                if not self.limiter.allow(client_ip(scope)):
                    response = JSONResponse(
                        {"error": "Rate limit exceeded. Try again in a minute."},
                        status_code=429,
                        headers={"Retry-After": "60"},
                    )
                    await response(scope, receive, send)
                    return
                try:
                    await asyncio.wait_for(self.app(scope, receive, send), timeout=self.timeout)
                except TimeoutError:
                    response = JSONResponse(
                        {"error": "Request timed out. Try a smaller time window."},
                        status_code=504,
                    )
                    await response(scope, receive, send)
                return
            await self.app(scope, receive, send)
        finally:
            reset_request_api_key(token)
