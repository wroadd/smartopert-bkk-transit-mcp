"""Small client for the official BKK FUTÁR API (Budapest public transport).

Docs and free key: https://opendata.bkk.hu
Covers BKK (metro, tram, bus, trolleybus, HÉV), MÁV trains around Budapest
(including long-distance and international departures) and Volánbusz.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime
from html import unescape
from zoneinfo import ZoneInfo

import httpx

BASE_URL = "https://futar.bkk.hu/api/query/v1/ws/otp/api/where"
BUDAPEST = ZoneInfo("Europe/Budapest")
APP_VERSION = "hu-transit-mcp"


class BKKApiError(RuntimeError):
    """Raised when the API answers with an error the caller should see.

    Messages never contain the request URL or response body: the API echoes
    the key back in both.
    """


def _keychain(service: str) -> str | None:
    if not shutil.which("security"):
        return None
    out = subprocess.run(
        ["security", "find-generic-password", "-s", service, "-w"],
        capture_output=True,
        text=True,
    )
    return out.stdout.strip() or None


def load_api_key() -> str:
    """Env var BKK_API_KEY first, then the macOS Keychain entry 'bkk-api-key'."""
    key = os.environ.get("BKK_API_KEY") or _keychain("bkk-api-key")
    if not key:
        raise BKKApiError(
            "Missing API key. Set BKK_API_KEY (free at https://opendata.bkk.hu)."
        )
    return key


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
    return (float(m.group(1)), float(m.group(2))) if m else None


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
                minutes = round((leg.get("duration") or (end - start).total_seconds() * 1000) / 60000)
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


class FutarClient:
    def __init__(self, api_key: str | None = None, http: httpx.AsyncClient | None = None) -> None:
        self._key = api_key or load_api_key()
        self._http = http or httpx.AsyncClient(base_url=BASE_URL, timeout=20)

    async def _get(self, endpoint: str, **params) -> dict:
        params.update(key=self._key, version=4, appVersion=APP_VERSION, includeReferences="true")
        try:
            resp = await self._http.get(f"/{endpoint}", params=params)
        except httpx.HTTPError as exc:  # message would include the URL with the key
            raise BKKApiError(f"Could not reach the BKK FUTÁR API ({type(exc).__name__}).") from None
        if resp.status_code in (401, 403):
            raise BKKApiError("BKK API refused the key (401/403). Check BKK_API_KEY.")
        if resp.status_code == 429:
            raise BKKApiError("BKK API rate limit reached. Try again shortly.")
        try:
            body = resp.json()
        except ValueError:
            raise BKKApiError(f"BKK API returned HTTP {resp.status_code} without JSON.") from None
        if body.get("code") != 200:
            raise BKKApiError(f"BKK API error: {body.get('status')} - {body.get('text')}")
        return body.get("data", {})

    async def search_stops(self, query: str, limit: int = 10) -> list[Stop]:
        return parse_search(await self._get("search.json", query=query), limit)

    async def resolve_stop(self, query: str) -> Stop:
        query = query.strip()
        if query.startswith(("BKK_", "STOP_", "volan_")):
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

    async def alerts(self, lang: str, route: str | None, include_future: bool) -> list[dict]:
        data = await self._get("alert-search.json", query="")
        return parse_alerts(data, lang, route, include_future)

    async def aclose(self) -> None:
        await self._http.aclose()
