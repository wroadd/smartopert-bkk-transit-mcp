import json

import httpx
import pytest
import respx
from starlette.testclient import TestClient

from smartopert_bkk_mcp.app import app
from smartopert_bkk_mcp.client import BASE_URL
from smartopert_bkk_mcp.guard import LIMITER
from smartopert_bkk_mcp.keys import MISSING_KEY_MESSAGE

MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}

SEARCH_DATA = {
    "entry": {"stopIds": ["BKK_CS011732"]},
    "references": {
        "stops": {"BKK_CS011732": {
            "name": "Deák Ferenc tér", "locationType": 1,
            "lat": 47.4979, "lon": 19.0544, "routeIds": ["BKK_5200"],
        }},
        "routes": {"BKK_5200": {"shortName": "M2"}},
    },
}


def _parse_mcp(response) -> dict:
    content_type = response.headers.get("content-type", "")
    if "text/event-stream" in content_type:
        for line in response.text.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:].strip())
        raise AssertionError(f"no SSE data in {response.text!r}")
    return response.json()


def _rpc(client: TestClient, method: str, params: dict | None = None, id_: int = 1,
         headers: dict | None = None, url: str = "/mcp"):
    payload = {"jsonrpc": "2.0", "id": id_, "method": method}
    if params is not None:
        payload["params"] = params
    merged = dict(MCP_HEADERS)
    if headers:
        merged.update(headers)
    return client.post(url, json=payload, headers=merged)


@pytest.fixture(autouse=True)
def _reset_limiter():
    LIMITER.limit = 1000
    LIMITER._hits.clear()
    yield
    LIMITER.limit = 60
    LIMITER._hits.clear()


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


def test_landing_and_health(client):
    home = client.get("/")
    assert home.status_code == 200
    assert "Smartopert BKK Transit MCP" in home.text
    assert "X-BKK-API-Key" in home.text
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"


def test_initialize_and_list_tools_without_key(client):
    init = _rpc(client, "initialize", {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    })
    assert init.status_code == 200, init.text
    body = _parse_mcp(init)
    assert body["result"]["serverInfo"]["name"] == "Smartopert BKK Transit MCP"

    listed = _rpc(client, "tools/list", {}, id_=2)
    assert listed.status_code == 200, listed.text
    names = {tool["name"] for tool in _parse_mcp(listed)["result"]["tools"]}
    assert names == {"find_stop", "departures", "plan_trip", "train_connections", "service_alerts"}


def test_tool_call_without_key_explains_how_to_get_one(client):
    response = _rpc(client, "tools/call", {
        "name": "find_stop",
        "arguments": {"query": "Deák"},
    }, id_=3)
    text = json.dumps(_parse_mcp(response), ensure_ascii=False)
    assert "opendata.bkk.hu" in text
    assert "X-BKK-API-Key" in text
    assert "Missing BKK" in text or MISSING_KEY_MESSAGE[:20] in text


@respx.mock
def test_tool_call_with_header_hits_mocked_upstream(client):
    route = respx.get(f"{BASE_URL}/search.json").mock(
        return_value=httpx.Response(200, json={"code": 200, "data": SEARCH_DATA})
    )
    response = _rpc(client, "tools/call", {
        "name": "find_stop",
        "arguments": {"query": "Deák"},
    }, id_=4, headers={"X-BKK-API-Key": "user-key-1"})
    body = _parse_mcp(response)
    dumped = json.dumps(body, ensure_ascii=False)
    assert "user-key-1" not in dumped
    assert "Deák Ferenc tér" in dumped
    assert route.called
    assert route.calls.last.request.url.params["key"] == "user-key-1"


@respx.mock
def test_query_param_key_is_accepted(client):
    route = respx.get(f"{BASE_URL}/search.json").mock(
        return_value=httpx.Response(200, json={"code": 200, "data": SEARCH_DATA})
    )
    response = _rpc(
        client, "tools/call",
        {"name": "find_stop", "arguments": {"query": "Deák"}},
        id_=5,
        url="/mcp?bkk_api_key=query-key-2",
    )
    dumped = json.dumps(_parse_mcp(response), ensure_ascii=False)
    assert "query-key-2" not in dumped
    assert route.called
    assert route.calls.last.request.url.params["key"] == "query-key-2"


def test_rate_limit(client):
    LIMITER.limit = 2
    LIMITER._hits.clear()
    first = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                        headers=MCP_HEADERS)
    second = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                         headers=MCP_HEADERS)
    third = client.post("/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}},
                        headers=MCP_HEADERS)
    assert first.status_code != 429
    assert second.status_code != 429
    assert third.status_code == 429
    assert "Rate limit exceeded: 2 requests per minute per IP" in third.text
