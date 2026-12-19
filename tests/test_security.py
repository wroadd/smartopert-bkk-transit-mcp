import json

import pytest
from starlette.testclient import TestClient

from smartopert_bkk_mcp.app import app
from smartopert_bkk_mcp.client import BASE_URL, BKKApiError, FutarClient, get_base_url
from smartopert_bkk_mcp.guard import LIMITER, client_ip
from smartopert_bkk_mcp.public_url import display_origin, is_trusted_proxy, public_origin

MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}

PROXY_HEADERS = {
    "X-Forwarded-Proto": "https",
    "X-Forwarded-Host": "transit.example.test",
    "Host": "internal.provider.test",
}


@pytest.fixture(autouse=True)
def _reset_limits():
    LIMITER.limit = 1000
    LIMITER._hits.clear()
    yield
    LIMITER.limit = 60
    LIMITER._hits.clear()


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


def test_public_origin_uses_forwarded_headers_from_proxy(monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://transit.example.test")
    origin = public_origin(
        peer="127.0.0.1",
        scheme="http",
        host_header="internal.provider.test",
        forwarded_host="bkk-futar-apps-grok.vercel.app",
        forwarded_proto="https",
    )
    assert origin == "https://transit.example.test"


def test_deployed_public_base_url_hides_internal_host(monkeypatch):
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    origin = public_origin(
        peer="127.0.0.1",
        scheme="http",
        host_header="internal.provider.test",
        forwarded_host="bkk-futar-apps-grok.vercel.app",
        forwarded_proto="https",
    )
    assert origin == "https://bkk-futar.apps.grok.bot"


def test_trust_proxy_flag_does_not_trust_every_peer(monkeypatch):
    monkeypatch.setenv("TRUST_PROXY", "1")
    assert is_trusted_proxy("203.0.113.9") is False
    assert is_trusted_proxy("8.8.8.8") is False
    assert is_trusted_proxy("127.0.0.1") is True


def test_untrusted_peer_cannot_spoof_forwarded_host(monkeypatch):
    monkeypatch.setattr("smartopert_bkk_mcp.public_url.DEPLOYED_PUBLIC_BASE_URL", "")
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    origin = public_origin(
        peer="203.0.113.9",
        scheme="http",
        host_header="transit.example.test",
        forwarded_host="evil.example",
        forwarded_proto="https",
    )
    assert origin == "http://transit.example.test"


def test_loopback_origin_is_not_displayed():
    assert display_origin("http://127.0.0.1:8000") is None
    assert display_origin("http://localhost:8000") is None
    assert display_origin("https://transit.example.test") == "https://transit.example.test"


def test_landing_shows_forwarded_public_mcp_url(client):
    home = client.get("/", headers=PROXY_HEADERS)
    assert home.status_code == 200
    assert "https://bkk-futar.apps.grok.bot/mcp" in home.text
    assert "https://bkk-futar.apps.grok.bot/sse" in home.text
    assert "127.0.0.1" not in home.text
    assert "localhost" not in home.text
    assert "YOUR-PUBLIC-HOST" not in home.text
    assert "internal.provider.test" not in home.text
    assert "vercel.app" not in home.text
    assert home.headers["x-content-type-options"] == "nosniff"
    assert home.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in home.headers["content-security-policy"]
    assert home.headers["strict-transport-security"].startswith("max-age=")


def test_landing_hides_loopback_host(client):
    home = client.get("/", headers={"Host": "127.0.0.1:8000"})
    assert home.status_code == 200
    assert "127.0.0.1" not in home.text
    assert "localhost" not in home.text
    assert "/mcp" in home.text


def test_health_uses_public_forwarded_url(client):
    health = client.get("/health", headers=PROXY_HEADERS)
    assert health.status_code == 200
    assert health.json()["mcp"] == "https://bkk-futar.apps.grok.bot/mcp"
    assert health.json()["sse"] == "https://bkk-futar.apps.grok.bot/sse"


def _initialize(client, url: str):
    return client.post(
        url,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "0"},
            },
        },
        headers={**MCP_HEADERS, **PROXY_HEADERS},
        follow_redirects=False,
    )


def test_mcp_accepts_path_with_and_without_trailing_slash(client):
    for url in ("/mcp", "/mcp/"):
        response = _initialize(client, url)
        assert response.status_code == 200, response.text
        assert "location" not in {key.lower() for key in response.headers}
        assert "http://127.0.0.1" not in response.headers.get("location", "")
        body = response.text
        assert "Smartopert BKK Transit MCP" in body


def test_invalid_origin_is_rejected(client):
    response = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        headers={**MCP_HEADERS, "Origin": "https://evil.example"},
        follow_redirects=False,
    )
    assert response.status_code == 403


def test_matching_origin_is_allowed(client):
    response = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        headers={**MCP_HEADERS, **PROXY_HEADERS, "Origin": "https://bkk-futar.apps.grok.bot"},
        follow_redirects=False,
    )
    assert response.status_code == 200, response.text


def test_oversized_body_is_rejected(client):
    response = client.post(
        "/mcp",
        content=b"{" + b"a" * 70000,
        headers={**MCP_HEADERS, "Content-Type": "application/json"},
        follow_redirects=False,
    )
    assert response.status_code == 413


def test_cors_does_not_allow_every_origin(client):
    response = client.options(
        "/mcp",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
    )
    assert response.status_code == 403
    assert response.headers.get("access-control-allow-origin") != "*"


def test_forwarded_ip_ignored_from_untrusted_peer():
    scope = {
        "type": "http",
        "client": ("203.0.113.9", 1234),
        "headers": [(b"x-forwarded-for", b"198.51.100.7")],
    }
    assert client_ip(scope) == "203.0.113.9"


def test_forwarded_ip_used_from_trusted_proxy():
    scope = {
        "type": "http",
        "client": ("127.0.0.1", 1234),
        "headers": [(b"x-forwarded-for", b"198.51.100.7")],
    }
    assert client_ip(scope) == "198.51.100.7"


def test_upstream_host_ignores_caller_and_unsafe_override(monkeypatch):
    monkeypatch.delenv("ALLOW_TEST_UPSTREAM", raising=False)
    monkeypatch.setenv("FUTAR_BASE_URL", "https://evil.example/steal")
    assert get_base_url() == BASE_URL
    with pytest.raises(BKKApiError):
        FutarClient(api_key="k", base_url="https://evil.example/steal")


def test_tool_rejects_url_as_stop_name(client):
    response = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {"name": "find_stop", "arguments": {"query": "https://evil.example"}},
        },
        headers={**MCP_HEADERS, "X-BKK-API-Key": "user-key-1"},
        follow_redirects=False,
    )
    assert response.status_code == 200
    dumped = json.dumps(response.text)
    assert "evil.example" not in dumped or "stop name" in response.text or "coordinates" in response.text
    assert "user-key-1" not in response.text


def test_errors_do_not_include_traceback(client):
    response = client.get("/no-such-route")
    assert "Traceback" not in response.text
    assert "Internal server error" not in response.text or response.status_code >= 400
