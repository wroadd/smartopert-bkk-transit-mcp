"""Tiny BKK FUTÁR stand-in for MCP integration tests. No real API key is required."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

app = FastAPI()

SEARCH = {
    "entry": {"stopIds": ["BKK_CS011732"]},
    "references": {
        "stops": {
            "BKK_CS011732": {
                "name": "Deák Ferenc tér",
                "locationType": 1,
                "lat": 47.4979,
                "lon": 19.0544,
                "routeIds": ["BKK_5200"],
            }
        },
        "routes": {"BKK_5200": {"id": "BKK_5200", "shortName": "M2", "type": "SUBWAY"}},
    },
}


def _ok(data: dict) -> JSONResponse:
    return JSONResponse({"code": 200, "data": data})


@app.get("/search.json")
async def search(request: Request):
    if not request.query_params.get("key"):
        return JSONResponse({"code": 403, "status": "FORBIDDEN", "text": "missing key"}, status_code=403)
    return _ok(SEARCH)


@app.get("/arrivals-and-departures-for-stop.json")
async def departures(request: Request):
    if not request.query_params.get("key"):
        return JSONResponse({"code": 403, "status": "FORBIDDEN", "text": "missing key"}, status_code=403)
    return _ok({"entry": {"stopTimes": []}, "references": {"stops": {}, "trips": {}, "routes": {}}})


@app.get("/plan-trip.json")
async def plan(request: Request):
    if not request.query_params.get("key"):
        return JSONResponse({"code": 403, "status": "FORBIDDEN", "text": "missing key"}, status_code=403)
    return _ok({"entry": {"plan": {"itineraries": []}}})


@app.get("/alert-search.json")
async def alerts(request: Request):
    if not request.query_params.get("key"):
        return JSONResponse({"code": 403, "status": "FORBIDDEN", "text": "missing key"}, status_code=403)
    return _ok({"entry": {"alertIds": [], "alertGroups": []}, "references": {"alerts": {}, "routes": {}}})
