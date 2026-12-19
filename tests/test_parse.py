from datetime import datetime

import httpx
import pytest
import respx

from smartopert_bkk_mcp.client import (
    BASE_URL,
    BUDAPEST,
    BKKApiError,
    FutarClient,
    parse_alerts,
    parse_coord,
    parse_departures,
    parse_plan,
    parse_search,
)

ROUTES = {
    "BKK_5200": {"id": "BKK_5200", "shortName": "M2", "type": "SUBWAY", "agencyId": "BKK_BKK"},
    "BKK_0090": {"id": "BKK_0090", "shortName": "9", "type": "BUS", "agencyId": "BKK_BKK"},
}


def test_search_puts_stations_first_and_lists_lines():
    data = {
        "entry": {"stopIds": ["BKK_F00961", "BKK_CS011732"]},
        "references": {
            "routes": ROUTES,
            "stops": {
                "BKK_F00961": {"name": "Deák Ferenc tér", "type": "SUBWAY", "locationType": 0,
                               "lat": 47.49, "lon": 19.05, "routeIds": ["BKK_5200"]},
                "BKK_CS011732": {"name": "Deák Ferenc tér", "locationType": 1, "lat": 47.49,
                                 "lon": 19.05, "routeIds": ["BKK_5200", "BKK_0090"]},
            },
        },
    }
    stops = parse_search(data)
    assert [s.id for s in stops] == ["BKK_CS011732", "BKK_F00961"]
    assert stops[0].to_dict()["kind"] == "station"
    assert stops[0].lines == ["9", "M2"]


def test_departures_delay_cancel_and_order():
    base = int(datetime(2026, 11, 9, 8, 0, tzinfo=BUDAPEST).timestamp())
    data = {
        "entry": {"stopTimes": [
            {"tripId": "t2", "stopId": "s", "departureTime": base + 300, "stopHeadsign": "Örs vezér tere"},
            {"tripId": "t1", "stopId": "s", "departureTime": base, "predictedDepartureTime": base + 240,
             "stopHeadsign": "Óbuda", "canceled": False},
            {"tripId": "t1", "stopId": "s", "departureTime": base + 120, "canceled": True},
        ]},
        "references": {
            "trips": {"t1": {"routeId": "BKK_0090", "tripHeadsign": "Óbuda"}, "t2": {"routeId": "BKK_5200"}},
            "routes": ROUTES,
            "stops": {"s": {"name": "Deák Ferenc tér"}},
            "agencies": {"BKK_BKK": {"name": "BKK"}},
        },
    }
    rows = parse_departures(data, now=datetime(2026, 11, 9, 8, 0, tzinfo=BUDAPEST))
    assert [r["expected"] for r in rows] == ["08:02", "08:04", "08:05"]
    cancelled, bus, metro = rows
    assert cancelled["cancelled"] and cancelled["to"] == "Óbuda"
    assert bus["line"] == "9" and bus["delay_min"] == 4 and bus["realtime"] and bus["in_min"] == 4
    assert metro["delay_min"] is None and not metro["realtime"] and metro["type"] == "subway"


def test_plan_merges_walks_and_names_ends():
    ms = int(datetime(2026, 11, 9, 8, 0, tzinfo=BUDAPEST).timestamp() * 1000)
    m = 60_000
    data = {"entry": {"plan": {"itineraries": [{
        "startTime": ms, "endTime": ms + 18 * m, "duration": 1080, "transfers": 0, "walkDistance": 330,
        "legs": [
            {"mode": "WALK", "startTime": ms, "endTime": ms + 2 * m, "duration": 120_000, "distance": 60,
             "from": {"name": "Origin"}, "to": {"name": "Deák (Sütő utca)"}},
            {"mode": "WALK", "startTime": ms + 2 * m, "endTime": ms + 4 * m, "duration": 120_000, "distance": 40,
             "from": {"name": "Deák (Sütő utca)"}, "to": {"name": "Deák Ferenc tér"}},
            {"mode": "SUBWAY", "routeShortName": "M2", "headsign": "Örs vezér tere",
             "startTime": ms + 4 * m, "endTime": ms + 15 * m, "departureDelay": 120, "realTime": True,
             "from": {"name": "Deák Ferenc tér", "stopIndex": 4}, "to": {"name": "Örs vezér tere", "stopIndex": 10}},
            {"mode": "WALK", "startTime": ms + 15 * m, "endTime": ms + 18 * m, "duration": 180_000,
             "from": {"name": "Örs vezér tere"}, "to": {"name": "Destination"}},
        ],
    }]}}}
    (opt,) = parse_plan(data)
    assert (opt["depart"], opt["arrive"], opt["minutes"]) == ("08:00", "08:18", 18)
    walk, metro, last = opt["legs"]
    assert walk == {"mode": "walk", "from": "start", "to": "Deák Ferenc tér", "depart": "08:00",
                    "arrive": "08:04", "minutes": 4, "meters": 60}
    assert metro["line"] == "M2" and metro["delay_min"] == 2 and metro["stops"] == 6
    assert last["to"] == "destination"


def test_alerts_active_only_line_filter_and_html():
    data = {
        "entry": {"alertIds": ["a", "b", "c"], "alertGroups": [
            {"id": "ACTIVE-ALERT", "alertIds": ["a", "b"]}, {"id": "FUTURE-ALERT", "alertIds": ["c"]}]},
        "references": {"routes": ROUTES, "alerts": {
            "a": {"routeIds": ["BKK_5200"], "start": 1794122277,
                  "header": {"translations": {"en": "M2 closed", "hu": "M2 zárva"}},
                  "description": {"translations": {"en": "<ul><li>Use <strong>M2</strong> replacement</li></ul>"}}},
            "b": {"routeIds": ["BKK_0090"], "header": {"translations": {"en": "Bus 9 diverted"}}},
            "c": {"routeIds": ["BKK_5200"], "header": {"translations": {"en": "M2 works next week"}}},
        }},
    }
    assert [a["title"] for a in parse_alerts(data, "en", "m2")] == ["M2 closed"]
    assert parse_alerts(data, "en", "M2")[0]["details"] == "- Use M2 replacement"
    assert parse_alerts(data, "hu", "M2")[0]["title"] == "M2 zárva"
    assert len(parse_alerts(data, "en", "M2", include_future=True)) == 2


def test_parse_coord():
    assert parse_coord("47.4979, 19.0544") == (47.4979, 19.0544)
    assert parse_coord("Deák Ferenc tér") is None


@respx.mock
async def test_errors_never_leak_the_key():
    secret = "secret-key-123"
    respx.get(f"{BASE_URL}/search.json").mock(return_value=httpx.Response(
        200, json={"code": 400, "status": "MISSING_MODE", "text": "Mode missing",
                   "data": {"entry": {"requestParameters": {"key": secret}}}}))
    client = FutarClient(api_key=secret, http=httpx.AsyncClient(base_url=BASE_URL))
    with pytest.raises(BKKApiError) as exc:
        await client.search_stops("x")
    assert secret not in str(exc.value)

    respx.get(f"{BASE_URL}/search.json").mock(side_effect=httpx.ConnectTimeout("boom"))
    with pytest.raises(BKKApiError) as exc:
        await client.search_stops("x")
    assert secret not in str(exc.value)
    assert "timed out" in str(exc.value).lower()
    assert "15 second" in str(exc.value)


@respx.mock
async def test_departures_sends_start_as_time_seconds():
    route = respx.get(f"{BASE_URL}/arrivals-and-departures-for-stop.json").mock(
        return_value=httpx.Response(200, json={"code": 200, "data": {"entry": {"stopTimes": []}}}))
    client = FutarClient(api_key="k", http=httpx.AsyncClient(base_url=BASE_URL))
    start = datetime(2026, 11, 9, 5, 0, tzinfo=BUDAPEST)
    await client.departures("BKK_X", start, 60, 10)
    params = route.calls.last.request.url.params
    assert params["time"] == str(int(start.timestamp()))
    assert "startTime" not in params


def _row(trip, t, line="IC", station="X", predicted=None):
    return {"trip": (trip, "20261109"), "time": t, "predicted": predicted, "line": line,
            "headsign": "H", "station": station, "cancelled": False}


def test_match_connections_direct_order_delay_and_detour():
    from smartopert_bkk_mcp.client import match_connections
    base = int(datetime(2026, 11, 9, 8, 0, tzinfo=BUDAPEST).timestamp())
    deps = [_row("fast", base + 3600, predicted=base + 3600 + 300, station="Miskolc-Tiszai"),
            _row("loop", base, station="Miskolc-Tiszai"),
            _row("other", base, station="Miskolc-Tiszai")]  # never reaches the destination
    arrs = [_row("fast", base + 3600 + 132 * 60, station="Budapest-Keleti"),
            _row("loop", base + 261 * 60, station="Budapest-Nyugati"),
            _row("fast", base - 600, station="Budapest-Keleti")]  # earlier pass: wrong direction
    loop, fast = match_connections(deps, arrs)
    assert (fast["depart"], fast["arrive"], fast["minutes"], fast["delay_min"]) == ("09:00", "11:12", 132, 5)
    assert fast["to_station"] == "Budapest-Keleti" and not fast["detour"]
    assert loop["depart"] == "08:00" and loop["minutes"] == 261 and loop["detour"]


def test_is_rail_stop():
    from smartopert_bkk_mcp.client import Stop, is_rail_stop
    assert is_rail_stop(Stop("a", "Miskolc-Tiszai", None, None, True, None, ["IC", "IR", "Sz"]))
    assert is_rail_stop(Stop("b", "Budapest-Déli", None, None, False, None, ["S10", "G44"]))
    assert not is_rail_stop(Stop("c", "Budapesti út", None, None, True, None, ["92", "92A"]))
