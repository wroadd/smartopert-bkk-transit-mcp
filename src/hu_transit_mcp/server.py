"""FastMCP server for Budapest and Hungarian public transport (official BKK FUTÁR API, read-only)."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from .client import BUDAPEST, BKKApiError, FutarClient, parse_coord

mcp = FastMCP(
    name="Hungarian Transit (BKK FUTÁR)",
    instructions=(
        "Live public transport data for Budapest and around from the official BKK FUTÁR API: "
        "BKK metro, tram, bus, trolleybus and HÉV, MÁV trains nationwide (including long-distance and "
        "international) and Volánbusz. Stop search, live "
        "departures with delays, trip planning, day timetables between stations and service alerts. Read-only. Times are "
        "Budapest local time. Stop names are Hungarian (e.g. 'Deák Ferenc tér', "
        "'Keleti pályaudvar', 'Budapest-Nyugati')."
    ),
)

_client: FutarClient | None = None


def _get_client() -> FutarClient:
    global _client
    if _client is None:
        try:
            _client = FutarClient()
        except BKKApiError as exc:
            raise ToolError(str(exc)) from exc
    return _client


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ToolError(f"time must look like '2026-11-09T07:30', got '{value}'") from exc
    return dt.replace(tzinfo=BUDAPEST) if dt.tzinfo is None else dt.astimezone(BUDAPEST)


async def _place(client: FutarClient, text: str) -> tuple[tuple[float, float], str]:
    coord = parse_coord(text)
    if coord:
        return coord, text
    stop = await client.resolve_stop(text)
    if stop.lat is None or stop.lon is None:
        raise ToolError(f"'{text}' has no coordinates. Use a stop name or 'lat,lon'.")
    return (stop.lat, stop.lon), stop.name


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True})
async def find_stop(
    query: Annotated[str, Field(description="Stop or station name, e.g. 'Deák', 'Keleti', 'Széll Kálmán tér'")],
    limit: Annotated[int, Field(ge=1, le=30)] = 10,
) -> list[dict]:
    """Search stops and stations. Stations (which group several platforms) come first."""
    try:
        stops = await _get_client().search_stops(query, limit)
    except BKKApiError as exc:
        raise ToolError(str(exc)) from exc
    return [s.to_dict() for s in stops]


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True})
async def departures(
    stop: Annotated[str, Field(description="Stop name (e.g. 'Deák Ferenc tér', 'Budapest-Keleti') or a stop id from find_stop")],
    start: Annotated[str | None, Field(description="Budapest local time, ISO format. Default: now")] = None,
    minutes: Annotated[int, Field(ge=1, le=240, description="How far ahead to look")] = 30,
    line: Annotated[str | None, Field(description="Only this line, e.g. 'M2', '4', '105', 'S70'")] = None,
    limit: Annotated[int, Field(ge=1, le=100)] = 20,
) -> dict:
    """Departure board with live predictions, delays and cancellations."""
    client = _get_client()
    try:
        resolved = await client.resolve_stop(stop)
        info, rows = await client.departures(resolved.id, _parse_time(start), minutes,
                                             100 if line else limit)
    except BKKApiError as exc:
        raise ToolError(str(exc)) from exc
    if line:
        rows = [r for r in rows if r["line"].lower() == line.lower()][:limit]
    return {
        "stop": info.get("name") or resolved.name,
        "stop_id": resolved.id,
        "count": len(rows),
        "delayed": sum(1 for r in rows if (r["delay_min"] or 0) >= 3),
        "cancelled": sum(1 for r in rows if r["cancelled"]),
        "departures": rows,
    }


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True})
async def plan_trip(
    origin: Annotated[str, Field(description="Start: stop name or 'lat,lon'")],
    destination: Annotated[str, Field(description="Destination: stop name or 'lat,lon'")],
    time: Annotated[str | None, Field(description="Budapest local time, ISO format. Default: now")] = None,
    arrive_by: Annotated[bool, Field(description="Treat time as the latest arrival instead of departure")] = False,
    max_results: Annotated[int, Field(ge=1, le=5)] = 3,
) -> dict:
    """Plan a public transport trip with walking, transfers and live delays."""
    client = _get_client()
    try:
        frm, frm_name = await _place(client, origin)
        to, to_name = await _place(client, destination)
        options = await client.plan_trip(frm, to, _parse_time(time), arrive_by, max_results)
    except BKKApiError as exc:
        raise ToolError(str(exc)) from exc
    return {"from": frm_name, "to": to_name, "options": options}


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True})
async def train_connections(
    origin: Annotated[str, Field(description="Railway station or city, e.g. 'Miskolc', 'Debrecen', 'Budapest' (= Keleti, Nyugati, Déli, Kelenföld)")],
    destination: Annotated[str, Field(description="Railway station or city")],
    date: Annotated[str | None, Field(description="Day, ISO format '2026-11-09'. Default: today")] = None,
    from_time: Annotated[str | None, Field(description="Only trains leaving at or after this time, 'HH:MM'")] = None,
    include_detours: Annotated[bool, Field(description="Also list direct trains taking more than 1.5x the fastest (long way round)")] = False,
) -> dict:
    """All direct MÁV trains between two stations for a whole day, like a timetable. Use this for
    'which trains go from A to B tomorrow'; use plan_trip for door-to-door routes with transfers."""
    if from_time and not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", from_time):
        raise ToolError(f"from_time must look like '07:30', got '{from_time}'")
    try:
        day = datetime.fromisoformat(date).replace(tzinfo=BUDAPEST) if date else datetime.now(BUDAPEST)
    except ValueError as exc:
        raise ToolError(f"date must look like '2026-11-09', got '{date}'") from exc
    client = _get_client()
    try:
        frm = await client.rail_stations(origin)
        to = await client.rail_stations(destination)
        rows = await client.train_connections(frm, to, day, from_time)
    except BKKApiError as exc:
        raise ToolError(str(exc)) from exc
    detours = sum(1 for r in rows if r["detour"])
    if not include_detours:
        rows = [r for r in rows if not r["detour"]]
    return {
        "date": day.strftime("%Y-%m-%d"),
        "from": [s.name for s in frm],
        "to": [s.name for s in to],
        "count": len(rows),
        "fastest_min": min((r["minutes"] for r in rows), default=None),
        "hidden_detours": 0 if include_detours else detours,
        "note": "Direct trains only. For journeys with a change, use plan_trip.",
        "connections": rows,
    }


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True})
async def service_alerts(
    line: Annotated[str | None, Field(description="Only alerts for this line, e.g. 'M3' or '56'")] = None,
    language: Annotated[Literal["en", "hu"], Field(description="Alert language")] = "en",
    include_future: Annotated[bool, Field(description="Also include planned future disruptions")] = False,
    limit: Annotated[int, Field(ge=1, le=100)] = 30,
) -> dict:
    """Current disruptions, closures and diversions (BKK and MÁV)."""
    try:
        alerts = await _get_client().alerts(language, line, include_future)
    except BKKApiError as exc:
        raise ToolError(str(exc)) from exc
    return {"count": len(alerts), "alerts": alerts[:limit]}


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
