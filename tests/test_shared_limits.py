"""Shared counters keep the published limits across server instances."""

import os

import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from smartopert_bkk_mcp.app import app
from smartopert_bkk_mcp.guard import LIMITER, GuardMiddleware
from smartopert_bkk_mcp import shared_limits

MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


class MemorySharedStore:
    """One counter set shared by separate middleware instances."""

    def __init__(self) -> None:
        self.hits: dict[str, int] = {}
        self.leases: dict[str, str] = {}

    async def allow(self, identity: str, limit: int, window_seconds: float) -> bool:
        count = self.hits.get(identity, 0)
        if count >= limit:
            return False
        self.hits[identity] = count + 1
        return True

    async def acquire(self, identity: str, global_limit: int, per_ip: int, lease_seconds: float):
        if len(self.leases) >= global_limit:
            return "global concurrency", None
        if sum(1 for owner in self.leases.values() if owner == identity) >= per_ip:
            return "per-IP concurrency", None
        lease_id = f"lease-{len(self.leases) + 1}"
        self.leases[lease_id] = identity
        return None, lease_id

    async def release(self, lease_id: str | None) -> None:
        if lease_id:
            self.leases.pop(lease_id, None)


async def _ok(request):
    return PlainTextResponse("ok")


def _guarded(store_limit: int = 2) -> TestClient:
    inner = Starlette(routes=[Route("/mcp", _ok, methods=["POST"])])
    guarded = GuardMiddleware(inner, limiter=LIMITER)
    LIMITER.limit = store_limit
    LIMITER._hits.clear()
    return TestClient(guarded)


@pytest.fixture(autouse=True)
def _reset_store(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("CURSOR_APP_ID", raising=False)
    shared_limits._STORE = None
    LIMITER.limit = 60
    LIMITER._hits.clear()
    yield
    shared_limits._STORE = None
    LIMITER.limit = 60
    LIMITER._hits.clear()


def test_two_instances_share_one_rate_limit(monkeypatch):
    store = MemorySharedStore()
    monkeypatch.setattr("smartopert_bkk_mcp.guard.get_shared_store", lambda: store)
    first = _guarded(2)
    second = _guarded(2)
    assert first.post("/mcp", headers=MCP_HEADERS).status_code == 200
    assert second.post("/mcp", headers=MCP_HEADERS).status_code == 200
    blocked = first.post("/mcp", headers=MCP_HEADERS)
    assert blocked.status_code == 429
    assert "Rate limit exceeded: 2 requests per minute per IP" in blocked.text


def test_published_host_without_database_refuses_mcp(monkeypatch):
    monkeypatch.setenv("CURSOR_APP_ID", "app-test")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with TestClient(app) as client:
        home = client.get("/")
        blocked = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            headers=MCP_HEADERS,
        )
    assert home.status_code == 200
    assert blocked.status_code == 503
    assert "Rate limit store unavailable" in blocked.text


@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="Postgres is not available")
async def test_postgres_store_shares_limits_across_clients():
    from smartopert_bkk_mcp.shared_limits import PostgresLimitStore

    url = os.environ["TEST_DATABASE_URL"]
    first = PostgresLimitStore(url)
    second = PostgresLimitStore(url)
    await first.prepare()
    identity = "203.0.113.10"
    assert await first.allow(identity, 2, 60) is True
    assert await second.allow(identity, 2, 60) is True
    assert await first.allow(identity, 2, 60) is False
    blocked, lease = await first.acquire(identity, 64, 1, 30)
    assert blocked is None and lease
    blocked_again, _ = await second.acquire(identity, 64, 1, 30)
    assert blocked_again == "per-IP concurrency"
    await first.release(lease)
    blocked_after, lease_after = await second.acquire(identity, 64, 1, 30)
    assert blocked_after is None and lease_after
    await second.release(lease_after)
    await first.close()
    await second.close()

