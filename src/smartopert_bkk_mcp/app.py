"""ASGI application: landing page, health check, Streamable HTTP MCP, optional SSE."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.routing import Mount

from .guard import GuardMiddleware
from .logging_setup import install_redacting_access_log
from .server import mcp

LANDING = Path(__file__).with_name("static") / "index.html"

CORS = Middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=[
        "Accept",
        "Authorization",
        "Content-Type",
        "mcp-protocol-version",
        "mcp-session-id",
        "mcp-method",
        "mcp-name",
        "X-BKK-API-Key",
        "Last-Event-ID",
    ],
    expose_headers=["mcp-session-id"],
)


def _mcp_http_app():
    return mcp.http_app(
        path="/mcp",
        stateless_http=True,
        middleware=[CORS],
        transport="http",
    )


def _mcp_sse_app():
    return mcp.http_app(
        path="/",
        middleware=[CORS],
        transport="sse",
    )


mcp_http_app = _mcp_http_app()
mcp_sse_app = _mcp_sse_app()


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with mcp_http_app.lifespan(app):
        async with mcp_sse_app.lifespan(app):
            yield


fastapi_app = FastAPI(
    title="Smartopert BKK Transit MCP",
    description="Public remote MCP server for Budapest and Hungarian public transport.",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@fastapi_app.get("/", response_class=HTMLResponse)
async def landing() -> HTMLResponse:
    return HTMLResponse(LANDING.read_text(encoding="utf-8"))


@fastapi_app.get("/health")
async def health() -> JSONResponse:
    return JSONResponse({
        "status": "ok",
        "service": "Smartopert BKK Transit MCP",
        "mcp": "/mcp",
        "sse": "/sse",
    })


@fastapi_app.get("/favicon.ico")
async def favicon() -> Response:
    return Response(status_code=204)


fastapi_app.router.routes.append(Mount("/sse", app=mcp_sse_app))
fastapi_app.router.routes.append(Mount("/", app=mcp_http_app))
fastapi_app.add_middleware(GuardMiddleware)

install_redacting_access_log()

# FastAPI instance so hosts that look for `app` can detect the framework.
# GuardMiddleware is installed on the FastAPI stack.
app = fastapi_app
