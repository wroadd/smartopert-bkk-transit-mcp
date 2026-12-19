"""Whole-day train queries return a partial result when a named limit hits."""

import json
from datetime import datetime

import httpx
import pytest
import respx
from starlette.testclient import TestClient

from smartopert_bkk_mcp.app import app
from smartopert_bkk_mcp.client import BASE_URL, BUDAPEST, FutarClient, QueryLimitError
from smartopert_bkk_mcp.guard import LIMITER

MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}

DAY = datetime(2026, 12, 20, tzinfo=BUDAPEST)
DEPART = int(DAY.replace(hour=8, minute=0).timestamp())
ARRIVE = int(DAY.replace(hour=10, minute=0).timestamp())


def _search_response(name: str) -> httpx.Response:
    sid = "S_" + name.replace(" ", "_")
    return httpx.Response(200, json={
        "code": 200,
        "data": {
            "entry": {"stopIds": [sid]},
            "references": {
                "stops": {sid: {"name": name, "lat": 47.5, "lon": 19.1, "locationType": 1, "routeIds": ["R1"]}},
                "routes": {"R1": {"shortName": "IC", "type": "RAIL"}},
            },
        },
    })


def _board_response(stop_id: str, departures: bool, limit_exceeded: bool = False) -> httpx.Response:
    when = DEPART if departures else ARRIVE
    time_key = "departureTime" if departures else "arrivalTime"
    return httpx.Response(200, json={
        "code": 200,
        "data": {
            "limitExceeded": limit_exceeded,
            "entry": {"stopTimes": [{
                "tripId": "T1",
                "serviceDate": "20261220",
                "stopId": stop_id,
                time_key: when,
                "stopHeadsign": "Miskolc",
            }]},
            "references": {
                "trips": {"T1": {"routeId": "R1", "tripHeadsign": "Miskolc"}},
                "routes": {"R1": {"shortName": "IC", "type": "RAIL"}},
                "stops": {stop_id: {"name": stop_id}},
            },
        },
    })


def _handler(limit_exceeded: bool = False, board_status: int = 200, fail_after: int | None = None):
    boards = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("search.json"):
            return _search_response(request.url.params.get("query", "Station"))
        boards["n"] += 1
        if fail_after is not None and boards["n"] > fail_after:
            return httpx.Response(board_status, json={"code": board_status, "status": "ERROR", "text": "busy"})
        stop_id = request.url.params.get("stopId", "S")
        departures = request.url.params.get("onlyDepartures") == "true"
        # Busy departure boards split; arrival boards stay within the limit so a partial scan can still match trains.
        return _board_response(stop_id, departures, limit_exceeded=limit_exceeded and departures)

    return handler


def _parse_mcp(response) -> dict:
    for line in response.text.splitlines():
        if line.startswith("data:"):
            return json.loads(line[5:].strip())
    return response.json()


@pytest.fixture(autouse=True)
def _reset_limits():
    LIMITER.limit = 1000
    LIMITER._hits.clear()
    yield
    LIMITER.limit = 60
    LIMITER._hits.clear()


@respx.mock
async def test_busy_whole_day_returns_partial_trains_instead_of_an_error():
    respx.route(host="futar.bkk.hu").mock(side_effect=_handler(limit_exceeded=True))
    client = FutarClient(api_key="k", http=httpx.AsyncClient(base_url=BASE_URL))
    frm = await client.rail_stations("Budapest")
    to = await client.rail_stations("Miskolc")
    rows = await client.train_connections(frm, to, DAY, None)
    await client.aclose()
    assert client.partial_limit == "upstream call limit"
    assert client.next_from_time
    assert rows
    assert rows[0]["train"] == "IC"


@respx.mock
async def test_empty_boards_still_return_partial_when_the_call_cap_hits():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("search.json"):
            return _search_response(request.url.params.get("query", "Station"))
        return httpx.Response(200, json={
            "code": 200,
            "data": {"limitExceeded": False, "entry": {"stopTimes": []}, "references": {"trips": {}, "routes": {}, "stops": {}}},
        })

    respx.route(host="futar.bkk.hu").mock(side_effect=handler)
    client = FutarClient(api_key="k", http=httpx.AsyncClient(base_url=BASE_URL))
    frm = await client.rail_stations("Budapest")
    to = await client.rail_stations("Budapest")
    rows = await client.train_connections(frm, to, DAY, None)
    await client.aclose()
    assert rows == []
    assert client.partial_limit == "upstream call limit"
    assert client.next_from_time


@respx.mock
async def test_short_window_without_splits_is_complete():
    respx.route(host="futar.bkk.hu").mock(side_effect=_handler(limit_exceeded=False))
    client = FutarClient(api_key="k", http=httpx.AsyncClient(base_url=BASE_URL))
    frm = await client.rail_stations("Miskolc")
    to = await client.rail_stations("Debrecen")
    rows = await client.train_connections(frm, to, DAY, "07:00")
    await client.aclose()
    assert client.partial_limit is None
    assert client.next_from_time is None
    assert rows


@respx.mock
async def test_bkk_429_after_some_boards_returns_partial():
    respx.route(host="futar.bkk.hu").mock(side_effect=_handler(fail_after=6, board_status=429))
    client = FutarClient(api_key="k", http=httpx.AsyncClient(base_url=BASE_URL))
    frm = await client.rail_stations("Miskolc")
    to = await client.rail_stations("Debrecen")
    rows = await client.train_connections(frm, to, DAY, None)
    await client.aclose()
    assert client.partial_limit == "BKK rate limit"
    assert rows


@respx.mock
async def test_time_budget_names_the_limit(monkeypatch):
    monkeypatch.setattr("smartopert_bkk_mcp.client.TRAIN_TIME_BUDGET_SECONDS", 0)
    respx.route(host="futar.bkk.hu").mock(side_effect=_handler())
    client = FutarClient(api_key="k", http=httpx.AsyncClient(base_url=BASE_URL))
    frm = await client.rail_stations("Miskolc")
    to = await client.rail_stations("Debrecen")
    with pytest.raises(QueryLimitError) as exc:
        await client.train_connections(frm, to, DAY, None)
    await client.aclose()
    assert exc.value.limit == "time budget"
    assert "0 seconds" in str(exc.value)
    assert "50 second" in str(exc.value)


@respx.mock
def test_tool_note_names_the_call_limit_and_how_to_continue():
    respx.route(host="futar.bkk.hu").mock(side_effect=_handler(limit_exceeded=True))
    with TestClient(app) as client:
        response = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "train_connections",
                    "arguments": {"origin": "Budapest", "destination": "Miskolc", "date": "2026-12-20"},
                },
            },
            headers={**MCP_HEADERS, "X-BKK-API-Key": "user-key-1"},
        )
    text = response.text
    assert "user-key-1" not in text
    payload = _parse_mcp(response)
    assert payload["result"].get("isError") is not True
    result = json.loads(payload["result"]["content"][0]["text"])
    assert result["partial"] is True
    assert result["limit"] == "upstream call limit"
    assert result["connections"]
    assert "from_time" in result["note"]
    assert result["next_from_time"]


def test_named_limit_errors():
    call_limit = QueryLimitError("upstream call limit", "Upstream call limit reached (48 BKK requests for one tool call).")
    rate_limit = QueryLimitError("BKK rate limit", "BKK rate limit hit (HTTP 429). Try again shortly.")
    time_limit = QueryLimitError("time budget", "Time budget reached (35 seconds) before the 50 second request timeout.")
    assert "48" in str(call_limit) and call_limit.limit == "upstream call limit"
    assert "429" in str(rate_limit)
    assert "35 seconds" in str(time_limit) and "50 second" in str(time_limit)
