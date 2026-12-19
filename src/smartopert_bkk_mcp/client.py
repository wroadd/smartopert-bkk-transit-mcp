"""Small client for the official BKK FUTÁR API (Budapest public transport).

Docs and free key: https://opendata.bkk.hu
Covers BKK (metro, tram, bus, trolleybus, HÉV), MÁV trains around Budapest
(including long-distance and international departures) and Volánbusz.

Based on kukshaus/hu-transit-mcp (MIT, Copyright (c) 2026 Sergej Kukshausen).
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from html import unescape
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx

from .keys import MISSING_KEY_MESSAGE, redact_secret

BASE_URL = "https://futar.bkk.hu/api/query/v1/ws/otp/api/where"
ALLOWED_UPSTREAM_HOSTS = frozenset({"futar.bkk.hu"})
ALLOWED_ENDPOINTS = frozenset({
    "search.json",
    "arrivals-and-departures-for-stop.json",
    "plan-trip.json",
    "alert-search.json",
})
BUDAPEST = ZoneInfo("Europe/Budapest")
APP_VERSION = "smartopert-bkk-transit-mcp"
DEFAULT_TIMEOUT = 15.0
MAX_UPSTREAM_BYTES = 2_000_000
MAX_UPSTREAM_CALLS = 48
# Stop a long board scan before the 50 second request timeout.
TRAIN_TIME_BUDGET_SECONDS = 35.0


class BKKApiError(RuntimeError):
    """Raised when the API answers with an error the caller should see.

    Messages never contain the request URL or response body: the API echoes
    the key back in both.
    """


class QueryLimitError(BKKApiError):
    """A named limit stopped the query. The message says which limit hit."""

    def __init__(self, limit: str, message: str) -> None:
        self.limit = limit
        super().__init__(message)


def _test_upstream(url: str) -> str | None:
    """Allow a loopback mock only when tests opt in. User input never selects the host."""
    if os.environ.get("ALLOW_TEST_UPSTREAM") != "1":
        return None
    parsed = urlsplit(url)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost"}:
        return None
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return None
    return url.rstrip("/")


def get_base_url() -> str:
    """Official FUTÁR URL. The host cannot be changed by a caller."""
    override = (os.environ.get("FUTAR_BASE_URL") or "").strip()
    if override:
        allowed = _test_upstream(override)
        if allowed:
            return allowed
    return BASE_URL


def upstream_host_allowed(url: str) -> bool:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if host in ALLOWED_UPSTREAM_HOSTS and parsed.scheme == "https":
        return True
    if os.environ.get("ALLOW_TEST_UPSTREAM") == "1" and parsed.scheme == "http" and host in {"127.0.0.1", "localhost"}:
        return True
    return False


def ts(value: int | None, millis: bool = False) -> datetime | None:
    if value is None:
        return None
    return datetime.fromtimestamp(value / 1000 if millis else value, BUDAPEST)


def _hm(value: datetime | None) -> str | None:
    return value.strftime("%H:%M") if value else None


def _strip_html(text: str) -> str:
    text = re.sub(r"<li>", "\n- ", text)
    text = re.sub(r"<[^>]+>", "", text)
    return unescape(text).strip()


def _tr(obj: dict | None, lang: str) -> str:
    if not obj:
        return ""
    return (obj.get("translations") or {}).get(lang) or obj.get("someTranslation") or ""


_COORD = re.compile(r"^\s*(-?\d{1,2}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)\s*$")


def parse_coord(text: str) -> tuple[float, float] | None:
    m = _COORD.match(text)
    if not m:
        return None
    lat, lon = float(m.group(1)), float(m.group(2))
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    return (lat, lon)


@dataclass
class Stop:
    id: str
    name: str
    lat: float | None
    lon: float | None
    is_station: bool
    type: str | None
    lines: list[str]

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "kind": "station" if self.is_station else (self.type or "stop").lower(),
            "lines": self.lines,
            "lat": self.lat,
            "lon": self.lon,
        }


def parse_search(data: dict, limit: int = 10) -> list[Stop]:
    """Stops from a search.json response, in relevance order, stations first."""
    refs = data.get("references", {})
    stops, routes = refs.get("stops", {}), refs.get("routes", {})
    out: list[Stop] = []
    for sid in data.get("entry", {}).get("stopIds", []):
        s = stops.get(sid)
        if not s:
            continue
        lines = sorted(
            {routes[r]["shortName"] for r in s.get("routeIds", []) if r in routes and routes[r].get("shortName")},
            key=lambda x: (len(x), x),
        )
        out.append(Stop(
            id=sid,
            name=s.get("name", ""),
            lat=s.get("lat"),
            lon=s.get("lon"),
            is_station=s.get("locationType") == 1,
            type=s.get("type"),
            lines=lines,
        ))
    out.sort(key=lambda s: not s.is_station)  # stable: keeps relevance within groups
    return out[:limit]


def parse_departures(data: dict, now: datetime | None = None) -> list[dict]:
    entry, refs = data.get("entry", {}), data.get("references", {})
    trips, routes, stops = refs.get("trips", {}), refs.get("routes", {}), refs.get("stops", {})
    agencies = refs.get("agencies", {})
    rows: list[dict] = []
    for st in entry.get("stopTimes", []):
        trip = trips.get(st.get("tripId"), {})
        route = routes.get(trip.get("routeId"), {})
        planned = ts(st.get("departureTime") or st.get("arrivalTime"))
        predicted = ts(st.get("predictedDepartureTime") or st.get("predictedArrivalTime"))
        if planned is None:
            continue
        delay = round((predicted - planned).total_seconds() / 60) if predicted else None
        expected = predicted or planned
        stop = stops.get(st.get("stopId"), {})
        rows.append({
            "line": route.get("shortName") or route.get("longName") or "",
            "type": (route.get("type") or "").lower(),
            "operator": agencies.get(route.get("agencyId"), {}).get("name"),
            "to": st.get("stopHeadsign") or trip.get("tripHeadsign"),
            "planned": planned.strftime("%Y-%m-%d %H:%M"),
            "expected": _hm(expected),
            "in_min": max(0, round((expected - now).total_seconds() / 60)) if now else None,
            "delay_min": delay,
            "realtime": predicted is not None,
            "cancelled": bool(st.get("canceled")),
            "stop": stop.get("name"),
            "platform": stop.get("platformCode") or None,
            "wheelchair": trip.get("wheelchairAccessible"),
            "_sort": expected,
        })
    rows.sort(key=lambda r: r["_sort"])
    for r in rows:
        del r["_sort"]
    return rows


def parse_plan(data: dict, max_results: int = 3) -> list[dict]:
    plan = data.get("entry", {}).get("plan") or {}
    out: list[dict] = []
    for it in plan.get("itineraries", [])[:max_results]:
        legs = []
        for leg in it.get("legs", []):
            mode = leg.get("mode", "")
            start, end = ts(leg.get("startTime"), True), ts(leg.get("endTime"), True)
            frm, to = leg.get("from", {}), leg.get("to", {})
            if mode == "WALK":
                duration_ms = leg.get("duration")
                if duration_ms is None and start and end:
                    duration_ms = (end - start).total_seconds() * 1000
                minutes = round((duration_ms or 0) / 60000)
                if legs and legs[-1]["mode"] == "walk":  # merge consecutive walking legs
                    legs[-1]["to"] = to.get("name")
                    legs[-1]["minutes"] += minutes
                    legs[-1]["arrive"] = _hm(end)
                    continue
                legs.append({"mode": "walk", "from": frm.get("name"), "to": to.get("name"),
                             "depart": _hm(start), "arrive": _hm(end), "minutes": minutes,
                             "meters": round(leg.get("distance") or 0)})
                continue
            legs.append({
                "mode": mode.lower(),
                "line": leg.get("routeShortName") or leg.get("route"),
                "headsign": leg.get("headsign"),
                "from": frm.get("name"),
                "to": to.get("name"),
                "depart": _hm(start),
                "arrive": _hm(end),
                "delay_min": round((leg.get("departureDelay") or 0) / 60),
                "realtime": bool(leg.get("realTime")),
                "stops": (to.get("stopIndex", 0) - frm.get("stopIndex", 0)) or None,
            })
        for i, leg in enumerate(legs):  # walking legs named "Origin"/"Destination" by the planner
            if leg["from"] == "Origin" and i == 0:
                leg["from"] = "start"
            if leg["to"] == "Destination":
                leg["to"] = "destination"
        out.append({
            "depart": _hm(ts(it.get("startTime"), True)),
            "arrive": _hm(ts(it.get("endTime"), True)),
            "minutes": round(it.get("duration", 0) / 60),
            "transfers": it.get("transfers", 0),
            "walk_m": round(it.get("walkDistance") or 0),
            "legs": legs,
        })
    return out


def parse_alerts(data: dict, lang: str = "en", route: str | None = None,
                 include_future: bool = False) -> list[dict]:
    entry, refs = data.get("entry", {}), data.get("references", {})
    alerts, routes = refs.get("alerts", {}), refs.get("routes", {})
    active: set[str] = set()
    for group in entry.get("alertGroups", []):
        if group.get("id") == "ACTIVE-ALERT" or (include_future and group.get("id") == "FUTURE-ALERT"):
            active.update(group.get("alertIds", []))
    ids = [a for a in entry.get("alertIds", []) if a in active] if entry.get("alertGroups") else entry.get("alertIds", [])
    out: list[dict] = []
    for aid in ids:
        a = alerts.get(aid)
        if not a:
            continue
        lines = sorted({routes[r]["shortName"] for r in a.get("routeIds", []) if r in routes and routes[r].get("shortName")})
        header = _tr(a.get("header"), lang)
        if route and route.lower() not in {x.lower() for x in lines} and route.lower() not in header.lower():
            continue
        out.append({
            "title": header,
            "details": _strip_html(_tr(a.get("description"), lang)),
            "lines": lines,
            "from": ts(a.get("start")).strftime("%Y-%m-%d %H:%M") if a.get("start") else None,
            "until": ts(a.get("end")).strftime("%Y-%m-%d %H:%M") if a.get("end") else None,
            "url": _tr(a.get("url"), lang) or None,
        })
    return out


_RAIL_LINE = re.compile(r"^(IC|IR|Sz|EC|EN|Ex|rjx|RJX|RJ|NJ|IP|R|S\d*|G\d+|Z\d+)$")

# A city name alone finds street names ("Budapesti út"), so map cities to their rail terminals.
CITY_STATIONS = {
    "budapest": ["Budapest-Keleti", "Budapest-Nyugati", "Budapest-Déli", "Kelenföld"],
}


def is_rail_stop(stop: Stop) -> bool:
    return any(_RAIL_LINE.match(line) for line in stop.lines)


def _board_rows(data: dict, want_departure: bool) -> list[dict]:
    """Rail stop times of one board response, keyed by trip."""
    refs = data.get("references", {})
    trips, routes = refs.get("trips", {}), refs.get("routes", {})
    stops = refs.get("stops", {})
    rows = []
    for st in data.get("entry", {}).get("stopTimes", []):
        trip = trips.get(st.get("tripId"), {})
        route = routes.get(trip.get("routeId"), {})
        if route.get("type") != "RAIL":
            continue
        planned = st.get("departureTime") if want_departure else st.get("arrivalTime")
        if planned is None:
            continue
        predicted = st.get("predictedDepartureTime") if want_departure else st.get("predictedArrivalTime")
        rows.append({
            "trip": (st.get("tripId"), st.get("serviceDate")),
            "time": planned,
            "predicted": predicted,
            "line": route.get("shortName") or "",
            "headsign": st.get("stopHeadsign") or trip.get("tripHeadsign"),
            "station": stops.get(st.get("stopId"), {}).get("name"),
            "cancelled": bool(st.get("canceled")),
        })
    return rows


def match_connections(departures: list[dict], arrivals: list[dict]) -> list[dict]:
    """Direct trains: trips seen at the origin board and later at the destination board."""
    arr_by_trip: dict = {}
    for a in arrivals:
        arr_by_trip.setdefault(a["trip"], []).append(a)
    seen, out = set(), []
    for d in departures:
        for a in arr_by_trip.get(d["trip"], []):
            if a["time"] <= d["time"] or (d["trip"], d["time"]) in seen:
                continue
            seen.add((d["trip"], d["time"]))
            delay = round((d["predicted"] - d["time"]) / 60) if d["predicted"] else None
            out.append({
                "depart": ts(d["time"]).strftime("%H:%M"),
                "arrive": ts(a["time"]).strftime("%H:%M"),
                "arrive_date": ts(a["time"]).strftime("%Y-%m-%d"),
                "minutes": round((a["time"] - d["time"]) / 60),
                "train": d["line"],
                "headsign": d["headsign"],
                "from_station": d["station"],
                "to_station": a["station"],
                "delay_min": delay,
                "cancelled": d["cancelled"] or a["cancelled"],
                "_t": d["time"],
            })
            break
    out.sort(key=lambda c: c["_t"])
    fastest = min((c["minutes"] for c in out), default=0)
    for c in out:
        del c["_t"]
        c["detour"] = bool(fastest) and c["minutes"] > fastest * 1.5  # e.g. the long way round via Debrecen
    return out


class FutarClient:
    def __init__(
        self,
        api_key: str,
        http: httpx.AsyncClient | None = None,
        base_url: str | None = None,
    ) -> None:
        key = (api_key or "").strip()
        if not key:
            raise BKKApiError(MISSING_KEY_MESSAGE)
        self._key = key
        self._owns_http = http is None
        self._calls = 0
        self._deadline: float | None = None
        self.partial_limit: str | None = None
        self.next_from_time: str | None = None
        chosen = base_url or get_base_url()
        if not upstream_host_allowed(chosen):
            raise BKKApiError("Upstream host is not allowed.")
        self._http = http or httpx.AsyncClient(
            base_url=chosen,
            timeout=httpx.Timeout(DEFAULT_TIMEOUT, connect=5.0),
            follow_redirects=False,
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
        )

    def _safe(self, text: object) -> str:
        return redact_secret(str(text or ""), self._key)

    async def _get(self, endpoint: str, **params) -> dict:
        if endpoint not in ALLOWED_ENDPOINTS:
            raise BKKApiError("Upstream endpoint is not allowed.")
        if self._deadline is not None and time.monotonic() >= self._deadline:
            raise QueryLimitError(
                "time budget",
                f"Time budget reached ({int(TRAIN_TIME_BUDGET_SECONDS)} seconds) before the 50 second request timeout.",
            )
        if self._calls >= MAX_UPSTREAM_CALLS:
            raise QueryLimitError(
                "upstream call limit",
                f"Upstream call limit reached ({MAX_UPSTREAM_CALLS} BKK requests for one tool call).",
            )
        self._calls += 1
        params.update(key=self._key, version=4, appVersion=APP_VERSION, includeReferences="true")
        try:
            resp = await self._http.get(f"/{endpoint}", params=params)
        except httpx.TimeoutException:
            raise QueryLimitError(
                "BKK timeout",
                "The BKK FUTÁR API timed out (15 second upstream limit). Try again shortly.",
            ) from None
        except httpx.HTTPError as exc:  # message would include the URL with the key
            raise BKKApiError(f"Could not reach the BKK FUTÁR API ({type(exc).__name__}).") from None
        if not upstream_host_allowed(str(resp.url)):
            raise BKKApiError("Upstream host is not allowed.")
        if len(resp.content) > MAX_UPSTREAM_BYTES:
            raise BKKApiError("BKK API response was too large.")
        if resp.status_code in (301, 302, 303, 307, 308):
            raise BKKApiError("BKK API returned an unexpected redirect.")
        if resp.status_code in (401, 403):
            raise BKKApiError(
                "BKK API refused the key (401/403). Check the X-BKK-API-Key header "
                "and that the key from https://opendata.bkk.hu is active."
            )
        if resp.status_code == 429:
            raise QueryLimitError("BKK rate limit", "BKK rate limit hit (HTTP 429). Try again shortly.")
        if resp.status_code >= 500:
            raise QueryLimitError(
                "BKK unavailable",
                f"BKK API is unavailable (HTTP {resp.status_code}). Try again shortly.",
            )
        try:
            body = resp.json()
        except ValueError:
            raise BKKApiError(f"BKK API returned HTTP {resp.status_code} without JSON.") from None
        if body.get("code") != 200:
            status = self._safe(body.get("status"))
            text = self._safe(body.get("text"))
            raise BKKApiError(f"BKK API error: {status} - {text}")
        return body.get("data", {})

    async def search_stops(self, query: str, limit: int = 10) -> list[Stop]:
        return parse_search(await self._get("search.json", query=query), limit)

    async def resolve_stop(self, query: str) -> Stop:
        query = query.strip()
        if query.startswith(("BKK_", "STOP_", "volan_")):
            found = await self.search_stops(query, limit=8)
            for stop in found:
                if stop.id == query:
                    return stop
            if found:
                return found[0]
            return Stop(id=query, name=query, lat=None, lon=None, is_station=False, type=None, lines=[])
        found = await self.search_stops(query, limit=1)
        if not found:
            raise BKKApiError(f"No stop found for '{query}'. Try a shorter name, e.g. 'Deák' or 'Keleti'.")
        return found[0]

    async def departures(self, stop_id: str, start: datetime | None, minutes: int,
                         limit: int, include_arrivals: bool = False) -> tuple[dict, list[dict]]:
        params = dict(stopId=stop_id, minutesBefore=0, minutesAfter=minutes, limit=limit,
                      onlyDepartures=str(not include_arrivals).lower())
        if start:  # FUTÁR silently ignores "startTime"; the board start is "time" in Unix seconds
            params["time"] = int(start.timestamp())
        data = await self._get("arrivals-and-departures-for-stop.json", **params)
        stop = data.get("references", {}).get("stops", {}).get(stop_id, {})
        now = start or datetime.now(BUDAPEST)
        return stop, parse_departures(data, now)

    async def plan_trip(self, origin: tuple[float, float], destination: tuple[float, float],
                        when: datetime | None, arrive_by: bool, max_results: int) -> list[dict]:
        params = dict(fromPlace=f"{origin[0]},{origin[1]}", toPlace=f"{destination[0]},{destination[1]}",
                      mode="TRANSIT,WALK", arriveBy=str(arrive_by).lower())
        if when:
            params.update(date=when.strftime("%Y-%m-%d"), time=when.strftime("%H:%M"))
        return parse_plan(await self._get("plan-trip.json", **params), max_results)

    async def rail_stations(self, query: str) -> list[Stop]:
        """Rail stops for a station or city name (a city may map to several terminals)."""
        names = CITY_STATIONS.get(query.strip().lower(), [query])
        out: list[Stop] = []
        for name in names:
            found = [s for s in await self.search_stops(name, limit=8) if is_rail_stop(s)]
            exact = [s for s in found if s.name.lower() == name.lower()]
            if exact or found:
                out.append((exact or found)[0])
        if not out:
            raise BKKApiError(f"No railway station found for '{query}'. Try e.g. 'Miskolc-Tiszai' or 'Budapest-Keleti'.")
        return out

    async def _board(self, stop: Stop, start: int, minutes: int, departures: bool) -> list[dict]:
        data = await self._get(
            "arrivals-and-departures-for-stop.json", stopId=stop.id, time=start, minutesBefore=0,
            minutesAfter=minutes, limit=200,  # 200 is the API maximum; more is rejected
            onlyDepartures=str(departures).lower(),
        )
        if data.get("limitExceeded") and minutes > 30:  # busy station: split the window
            half = minutes // 2
            rows: list[dict] = []
            try:
                rows += await self._board(stop, start, half, departures)
                rows += await self._board(stop, start + half * 60, minutes - half, departures)
            except QueryLimitError as exc:
                self.partial_limit = exc.limit
                if rows:
                    return rows
                raise
            return rows
        rows = _board_rows(data, departures)
        for r in rows:
            r["station"] = r["station"] or stop.name
        return rows

    async def train_connections(self, origin: list[Stop], destination: list[Stop], day: datetime,
                                from_time: str | None = None) -> list[dict]:
        start = day.replace(hour=0, minute=0, second=0, microsecond=0)
        if from_time:
            h, m = map(int, from_time.split(":"))
            start = start.replace(hour=h, minute=m)
        t0 = int(start.timestamp())
        end_of_day = int(day.replace(hour=23, minute=59).timestamp())
        dep_minutes = max(1, (end_of_day - t0) // 60 + 1)
        deps, arrs = [], []
        self.partial_limit = None
        self.next_from_time = None
        self._deadline = time.monotonic() + TRAIN_TIME_BUDGET_SECONDS
        arr_minutes = dep_minutes + 720  # arrivals run up to 12h past midnight for long and night trains
        fetched_arr = {stop.id: 0 for stop in destination}
        covered = 0
        current_off = 0
        read_any_board = False

        async def fetch_arrivals_until(until_min: int) -> None:
            nonlocal read_any_board
            last_start = ((arr_minutes - 1) // 240) * 240
            full_end = last_start + 240
            if until_min >= arr_minutes:
                target = full_end
            else:
                target = min(full_end, ((max(until_min, 1) + 239) // 240) * 240)
            for stop in destination:
                off = fetched_arr[stop.id]
                while off < target:
                    arrs.extend(await self._board(stop, t0 + off * 60, 240, False))
                    read_any_board = True
                    off += 240
                    fetched_arr[stop.id] = off

        try:
            # Walk the day in slices so a stop still leaves matched trains, not only departures.
            for off in range(0, dep_minutes, 240):
                current_off = off
                window = min(240, dep_minutes - off)
                for stop in origin:
                    deps += await self._board(stop, t0 + off * 60, window, True)
                    read_any_board = True
                    await fetch_arrivals_until(off + window + 720)
                covered = off + window
        except QueryLimitError as exc:
            self.partial_limit = exc.limit
            if not read_any_board:
                raise
            if covered < dep_minutes:
                self.next_from_time = (start + timedelta(minutes=current_off)).strftime("%H:%M")
        return match_connections(deps, arrs)

    async def alerts(self, lang: str, route: str | None, include_future: bool) -> list[dict]:
        data = await self._get("alert-search.json", query="")
        return parse_alerts(data, lang, route, include_future)

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()
