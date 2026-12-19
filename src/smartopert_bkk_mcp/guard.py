"""ASGI abuse protection: proxy-aware limits, timeouts, Origin checks, headers."""

from __future__ import annotations

import asyncio
import ipaddress
import os
import time
from collections import defaultdict, deque
from typing import Callable
from urllib.parse import urlsplit

from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .keys import extract_api_key, reset_request_api_key, set_request_api_key
from .shared_limits import SharedLimitError, get_shared_store, shared_limits_required
from .public_url import (
    allowed_origin_hosts,
    hostname_of,
    is_trusted_proxy,
    origin_from_scope,
    peer_host,
    valid_host,
)

MCP_PATHS = ("/mcp", "/sse", "/messages")
SLASH_PATHS = {"/mcp/", "/sse/", "/messages/"}
RATE_LIMIT = 60
RATE_WINDOW_SECONDS = 60
REQUEST_TIMEOUT_SECONDS = 50
SSE_TIMEOUT_SECONDS = 120
MAX_BODY_BYTES = 64 * 1024
MAX_QUERY_BYTES = 1024
GLOBAL_CONCURRENCY = 64
PER_IP_CONCURRENCY = 8

SECURITY_HEADERS = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"permissions-policy", b"geolocation=(), microphone=(), camera=()"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (
        b"content-security-policy",
        b"default-src 'none'; style-src 'self'; img-src 'self'; base-uri 'none'; "
        b"form-action 'none'; frame-ancestors 'none'",
    ),
)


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


class ConcurrencyGate:
    def __init__(self, global_limit: int = GLOBAL_CONCURRENCY, per_ip: int = PER_IP_CONCURRENCY) -> None:
        self.global_limit = global_limit
        self.per_ip = per_ip
        self._global = 0
        self._counts: dict[str, int] = defaultdict(int)
        self._lock = asyncio.Lock()

    async def acquire(self, identity: str) -> str | None:
        """Return None when the request may proceed, otherwise the limit that blocked it."""
        async with self._lock:
            if self._global >= self.global_limit:
                return "global concurrency"
            if self._counts[identity] >= self.per_ip:
                return "per-IP concurrency"
            self._global += 1
            self._counts[identity] += 1
            return None

    async def release(self, identity: str) -> None:
        async with self._lock:
            self._global = max(0, self._global - 1)
            current = self._counts.get(identity, 0) - 1
            if current <= 0:
                self._counts.pop(identity, None)
            else:
                self._counts[identity] = current


LIMITER = SlidingWindowLimiter()
GATE = ConcurrencyGate()


def _headers_dict(scope: Scope) -> dict[str, str]:
    return {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}


def _valid_ip(value: str) -> str | None:
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return None


def client_ip(scope: Scope) -> str:
    """Client IP for rate limits. Forwarded headers count only from a trusted proxy."""
    peer = peer_host(scope) or "unknown"
    headers = _headers_dict(scope)
    if is_trusted_proxy(peer):
        forwarded = headers.get("x-forwarded-for", "")
        if forwarded:
            candidate = _valid_ip(forwarded.split(",")[0])
            if candidate:
                return candidate
        real_ip = _valid_ip(headers.get("x-real-ip", ""))
        if real_ip:
            return real_ip
    parsed_peer = _valid_ip(peer)
    return parsed_peer or peer


def normalize_path(path: str) -> str:
    if path in SLASH_PATHS:
        return path[:-1]
    return path


def is_mcp_path(path: str) -> bool:
    path = normalize_path(path)
    return path == "/mcp" or path.startswith("/mcp/") or path == "/sse" or path.startswith("/sse/") or path == "/messages" or path.startswith("/messages/")


def origin_is_allowed(scope: Scope, origin: str, sec_fetch_site: str) -> bool:
    if not origin:
        return True
    if origin == "null":
        return False
    parsed = urlsplit(origin)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        return False
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        return False
    if sec_fetch_site in {"same-origin", "none"}:
        return True
    allowed = allowed_origin_hosts(scope)
    netloc = parsed.netloc.lower()
    host = parsed.hostname.lower()
    return netloc in allowed or host in allowed or hostname_of(netloc) in allowed


def host_is_allowed(scope: Scope) -> bool:
    headers = _headers_dict(scope)
    host = (headers.get("host") or "").strip()
    if not valid_host(host):
        return False
    allowed = [item.strip().lower() for item in os.environ.get("ALLOWED_HOSTS", "").split(",") if item.strip()]
    if not allowed:
        return True
    public = urlsplit(origin_from_scope(scope))
    names = {host.lower(), hostname_of(host).lower()}
    if public.netloc:
        names.add(public.netloc.lower())
        names.add(hostname_of(public.netloc).lower())
    return any(name in allowed or hostname_of(name) in {hostname_of(item) for item in allowed} for name in names)


class GuardMiddleware:
    """Normalize MCP paths, rate-limit, time out, and bind the caller key."""

    def __init__(
        self,
        app: ASGIApp,
        limiter: SlidingWindowLimiter | None = None,
        gate: ConcurrencyGate | None = None,
        timeout: float = REQUEST_TIMEOUT_SECONDS,
        is_limited: Callable[[str], bool] | None = None,
    ) -> None:
        self.app = app
        self.limiter = limiter or LIMITER
        self.gate = gate or GATE
        self.timeout = timeout
        self.is_limited = is_limited or is_mcp_path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = normalize_path(scope.get("path") or "")
        if path != (scope.get("path") or ""):
            scope = dict(scope)
            scope["path"] = path
            raw = scope.get("raw_path")
            if isinstance(raw, (bytes, bytearray)):
                scope["raw_path"] = path.encode("ascii")

        headers = _headers_dict(scope)
        query = scope.get("query_string") or b""
        key = extract_api_key(headers, query)
        token = set_request_api_key(key)
        try:
            await self._handle(scope, receive, send, path, headers, query)
        finally:
            reset_request_api_key(token)

    async def _handle(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        path: str,
        headers: dict[str, str],
        query: bytes,
    ) -> None:
        send = self._secure_send(scope, send, headers.get("origin", ""))

        if len(query) > MAX_QUERY_BYTES:
            await self._reject(scope, send, 414, "Query string is too long.")
            return
        declared = headers.get("content-length")
        if declared:
            try:
                if int(declared) > MAX_BODY_BYTES:
                    await self._reject(scope, send, 413, "Request body is too large.")
                    return
            except ValueError:
                await self._reject(scope, send, 400, "Invalid Content-Length header.")
                return
        if not host_is_allowed(scope):
            await self._reject(scope, send, 421, "Invalid Host header.")
            return

        if self.is_limited(path):
            origin = headers.get("origin", "")
            if not origin_is_allowed(scope, origin, headers.get("sec-fetch-site", "")):
                await self._reject(scope, send, 403, "Invalid Origin header.")
                return
            if scope.get("method") == "OPTIONS":
                await self._preflight(scope, send, origin)
                return
            identity = client_ip(scope)
            timeout = SSE_TIMEOUT_SECONDS if path.startswith("/sse") and scope.get("method") == "GET" else self.timeout
            lease_id = None
            acquired_local = False
            try:
                allowed = await self._allow(identity)
            except SharedLimitError:
                await self._reject(scope, send, 503, "Rate limit store unavailable. Try again shortly.")
                return
            if not allowed:
                window = "minute" if self.limiter.window == 60 else f"{int(self.limiter.window)} seconds"
                response = JSONResponse(
                    {"error": f"Rate limit exceeded: {self.limiter.limit} requests per {window} per IP. Try again in a minute."},
                    status_code=429,
                    headers={"Retry-After": "60"},
                )
                await response(scope, receive, send)
                return
            try:
                blocked, lease_id, acquired_local = await self._acquire(identity, timeout + 10)
            except SharedLimitError:
                await self._reject(scope, send, 503, "Rate limit store unavailable. Try again shortly.")
                return
            if blocked == "global concurrency":
                await self._reject(
                    scope, send, 503,
                    f"Concurrency limit exceeded: {self.gate.global_limit} requests at once on this server. Try again shortly.",
                )
                return
            if blocked:
                await self._reject(
                    scope, send, 503,
                    f"Concurrency limit exceeded: {self.gate.per_ip} requests at once per IP. Try again shortly.",
                )
                return
            try:
                limited_receive = self._limit_body(receive)
                try:
                    await asyncio.wait_for(self.app(scope, limited_receive, send), timeout=timeout)
                except TimeoutError:
                    await self._reject(
                        scope, send, 504,
                        f"Request timeout: this request hit the {int(timeout)} second limit. Try a smaller time window.",
                    )
                except _BodyTooLarge:
                    await self._reject(scope, send, 413, "Request body is too large.")
            finally:
                await self._release(identity, lease_id, acquired_local)
            return

        await self.app(scope, receive, send)

    async def _allow(self, identity: str) -> bool:
        store = get_shared_store()
        if store is not None:
            return await store.allow(identity, self.limiter.limit, self.limiter.window)
        if shared_limits_required():
            raise SharedLimitError("Shared rate limit store is unavailable.")
        return self.limiter.allow(identity)

    async def _acquire(self, identity: str, lease_seconds: float) -> tuple[str | None, str | None, bool]:
        store = get_shared_store()
        if store is not None:
            blocked, lease_id = await store.acquire(
                identity, self.gate.global_limit, self.gate.per_ip, lease_seconds
            )
            return blocked, lease_id, False
        if shared_limits_required():
            raise SharedLimitError("Shared rate limit store is unavailable.")
        blocked = await self.gate.acquire(identity)
        return blocked, None, blocked is None

    async def _release(self, identity: str, lease_id: str | None, acquired_local: bool) -> None:
        store = get_shared_store()
        if store is not None:
            await store.release(lease_id)
            return
        if acquired_local:
            await self.gate.release(identity)

    def _limit_body(self, receive: Receive) -> Receive:
        seen = 0

        async def limited() -> Message:
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body") or b"")
                if seen > MAX_BODY_BYTES:
                    raise _BodyTooLarge()
            return message

        return limited

    def _secure_send(self, scope: Scope, send: Send, origin: str) -> Send:
        async def wrapped(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                existing = {key.lower() for key, _ in headers}
                for key, value in SECURITY_HEADERS:
                    if key not in existing:
                        headers.append((key, value))
                public = origin_from_scope(scope)
                if public.startswith("https://") and b"strict-transport-security" not in existing:
                    headers.append((b"strict-transport-security", b"max-age=31536000; includeSubDomains"))
                if origin and origin_is_allowed(scope, origin, "") and b"access-control-allow-origin" not in existing:
                    headers.append((b"access-control-allow-origin", origin.encode("latin-1")))
                    headers.append((b"vary", b"Origin"))
                    headers.append((b"access-control-allow-headers", b"Accept, Authorization, Content-Type, mcp-protocol-version, mcp-session-id, mcp-method, mcp-name, X-BKK-API-Key, Last-Event-ID"))
                    headers.append((b"access-control-expose-headers", b"mcp-session-id"))
                message = dict(message)
                message["headers"] = headers
            await send(message)

        return wrapped

    async def _preflight(self, scope: Scope, send: Send, origin: str) -> None:
        headers = {"Allow": "GET, POST, DELETE, OPTIONS"}
        if origin and origin_is_allowed(scope, origin, ""):
            headers["Access-Control-Allow-Origin"] = origin
            headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
            headers["Vary"] = "Origin"
        response = Response(status_code=204, headers=headers)
        await response(scope, _empty_receive, send)

    async def _reject(self, scope: Scope, send: Send, status: int, message: str) -> None:
        response = JSONResponse({"error": message}, status_code=status)
        await response(scope, _empty_receive, send)


class _BodyTooLarge(Exception):
    pass


async def _empty_receive() -> Message:
    return {"type": "http.request", "body": b"", "more_body": False}
