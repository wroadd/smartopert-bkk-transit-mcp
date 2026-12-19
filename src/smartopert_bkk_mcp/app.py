"""ASGI application: landing page, health check, Streamable HTTP MCP, optional SSE."""

from __future__ import annotations

import html
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Mount

from .guard import GuardMiddleware
from .logging_setup import install_redacting_access_log
from .shared_limits import SharedLimitError, get_shared_store
from .public_url import display_origin, origin_from_request
from .server import mcp

STATIC = Path(__file__).with_name("static")
LANDING = STATIC / "index.html"
STYLE = STATIC / "style.css"
logger = logging.getLogger("smartopert_bkk_mcp")


def _mcp_http_app():
    return mcp.http_app(
        path="/mcp",
        stateless_http=True,
        transport="http",
    )


def _mcp_sse_app():
    return mcp.http_app(
        path="/",
        transport="sse",
    )


mcp_http_app = _mcp_http_app()
mcp_sse_app = _mcp_sse_app()


@asynccontextmanager
async def lifespan(app: FastAPI):
    store = get_shared_store()
    if store is not None:
        try:
            await store.prepare()
        except SharedLimitError:
            logger.error("Shared rate limit store is unavailable.")
    async with mcp_http_app.lifespan(app):
        async with mcp_sse_app.lifespan(app):
            yield
    if store is not None:
        await store.close()


fastapi_app = FastAPI(
    title="Smartopert BKK Transit MCP",
    description="Public remote MCP server for Budapest and Hungarian public transport.",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    debug=False,
    redirect_slashes=False,
)


def _endpoint_urls(request: Request) -> tuple[str | None, str | None, str | None]:
    origin = display_origin(origin_from_request(request))
    if not origin:
        return None, None, None
    return origin, f"{origin}/mcp", f"{origin}/sse"


def render_landing(request: Request) -> str:
    _origin, mcp_url, sse_url = _endpoint_urls(request)
    if mcp_url and sse_url:
        shown_mcp = mcp_url
        shown_sse = sse_url
        config = json.dumps({
            "mcpServers": {
                "smartopert-bkk": {
                    "url": mcp_url,
                    "headers": {"X-BKK-API-Key": "YOUR_BKK_KEY"},
                }
            }
        }, indent=2)
    else:
        shown_mcp = "Open this page on its published https address. The MCP URL is that address with /mcp."
        shown_sse = "The SSE URL is the same address with /sse."
        config = "Copy the MCP URL from the published landing page into the client config."
    page = LANDING.read_text(encoding="utf-8")
    return (
        page.replace("{{MCP_URL}}", html.escape(shown_mcp))
        .replace("{{SSE_URL}}", html.escape(shown_sse))
        .replace("{{CURSOR_CONFIG}}", html.escape(config))
    )


@fastapi_app.get("/", response_class=HTMLResponse)
async def landing(request: Request) -> HTMLResponse:
    return HTMLResponse(render_landing(request))


@fastapi_app.get("/assets/style.css")
async def stylesheet() -> Response:
    return Response(STYLE.read_text(encoding="utf-8"), media_type="text/css")


@fastapi_app.get("/health")
async def health(request: Request) -> JSONResponse:
    _origin, mcp_url, sse_url = _endpoint_urls(request)
    payload = {
        "status": "ok",
        "service": "Smartopert BKK Transit MCP",
        "mcp": mcp_url or "/mcp",
        "sse": sse_url or "/sse",
    }
    return JSONResponse(payload)


@fastapi_app.get("/favicon.ico")
async def favicon() -> Response:
    return Response(status_code=204)


@fastapi_app.exception_handler(Exception)
async def unhandled_error(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled error on %s", request.url.path)
    return JSONResponse({"error": "Internal server error"}, status_code=500)


fastapi_app.router.routes.append(Mount("/sse", app=mcp_sse_app))
fastapi_app.router.routes.append(Mount("/", app=mcp_http_app))
fastapi_app.add_middleware(GuardMiddleware)

install_redacting_access_log()

# FastAPI instance so hosts that look for `app` can detect the framework.
app = fastapi_app
