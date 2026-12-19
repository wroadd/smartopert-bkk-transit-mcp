import httpx
import pytest
import respx

from smartopert_bkk_mcp.client import BASE_URL, BKKApiError, FutarClient
from smartopert_bkk_mcp.keys import MISSING_KEY_MESSAGE


def test_client_requires_explicit_key(monkeypatch):
    monkeypatch.setenv("BKK_API_KEY", "server-side-should-be-ignored")
    with pytest.raises(BKKApiError) as exc:
        FutarClient(api_key="")
    assert "opendata.bkk.hu" in str(exc.value)
    assert "server-side-should-be-ignored" not in str(exc.value)
    assert MISSING_KEY_MESSAGE.split(".")[0] in str(exc.value)


@respx.mock
async def test_upstream_error_text_is_redacted():
    secret = "leaky-key-999"
    respx.get(f"{BASE_URL}/search.json").mock(return_value=httpx.Response(
        200, json={"code": 400, "status": "BAD_KEY", "text": f"invalid key {secret}"}))
    client = FutarClient(api_key=secret, http=httpx.AsyncClient(base_url=BASE_URL))
    with pytest.raises(BKKApiError) as exc:
        await client.search_stops("x")
    assert secret not in str(exc.value)
    assert "[redacted]" in str(exc.value)


@respx.mock
async def test_resolve_stop_id_loads_coordinates():
    respx.get(f"{BASE_URL}/search.json").mock(return_value=httpx.Response(200, json={
        "code": 200,
        "data": {
            "entry": {"stopIds": ["BKK_F00961"]},
            "references": {"stops": {"BKK_F00961": {
                "name": "Deák Ferenc tér", "lat": 47.49, "lon": 19.05, "locationType": 0,
            }}, "routes": {}},
        },
    }))
    client = FutarClient(api_key="k", http=httpx.AsyncClient(base_url=BASE_URL))
    stop = await client.resolve_stop("BKK_F00961")
    assert stop.lat == 47.49 and stop.name == "Deák Ferenc tér"
