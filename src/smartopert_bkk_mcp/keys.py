"""Per-request BKK FUTÁR API key handling.

Keys arrive on the current HTTP request only. They are never stored, cached,
logged, or given a server-side default.
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from urllib.parse import parse_qsl, urlencode

MISSING_KEY_MESSAGE = (
    "Missing BKK FUTÁR API key. Request a free key at https://opendata.bkk.hu "
    "and send it with every MCP request as the HTTP header X-BKK-API-Key. "
    "If your MCP client cannot set headers, append ?bkk_api_key=YOUR_KEY to the MCP URL. "
    "This server does not store keys and has no default key of its own."
)

HEADER_NAME = "x-bkk-api-key"
QUERY_NAMES = ("bkk_api_key", "api_key")
REDACTED = "[redacted]"

_api_key: ContextVar[str | None] = ContextVar("bkk_api_key", default=None)


def set_request_api_key(key: str | None) -> Token:
    return _api_key.set(key)


def reset_request_api_key(token: Token) -> None:
    _api_key.reset(token)


def current_api_key() -> str | None:
    key = _api_key.get()
    return key or None


def extract_api_key(headers: dict[str, str] | None, query_string: str | bytes | None) -> str | None:
    """Read a caller-supplied key from headers first, then the query string."""
    headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    header_key = (headers.get(HEADER_NAME) or "").strip()
    if header_key:
        return header_key

    auth = (headers.get("authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        bearer = auth[7:].strip()
        if bearer:
            return bearer

    raw_query = query_string.decode("latin-1") if isinstance(query_string, bytes) else (query_string or "")
    params = dict(parse_qsl(raw_query, keep_blank_values=False))
    for name in QUERY_NAMES:
        value = (params.get(name) or "").strip()
        if value:
            return value
    return None


def redact_secret(text: str, secret: str | None) -> str:
    if not text or not secret:
        return text
    return text.replace(secret, REDACTED)


def redact_query(query_string: str | bytes | None) -> str:
    raw = query_string.decode("latin-1") if isinstance(query_string, bytes) else (query_string or "")
    if not raw:
        return ""
    pairs = []
    for key, value in parse_qsl(raw, keep_blank_values=True):
        if key in QUERY_NAMES or key.lower() in {HEADER_NAME, "key"}:
            pairs.append((key, REDACTED))
        else:
            pairs.append((key, value))
    return urlencode(pairs)


def redact_headers(headers: dict[str, str]) -> dict[str, str]:
    redacted = {}
    for key, value in headers.items():
        lowered = key.lower()
        if lowered in {HEADER_NAME, "authorization", "cookie"}:
            redacted[key] = REDACTED
        else:
            redacted[key] = value
    return redacted
