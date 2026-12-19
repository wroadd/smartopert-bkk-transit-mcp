from smartopert_bkk_mcp.keys import (
    extract_api_key,
    redact_headers,
    redact_query,
    redact_secret,
)


def test_header_beats_query_and_bearer():
    key = extract_api_key(
        {"X-BKK-API-Key": "header-key", "Authorization": "Bearer bearer-key"},
        "bkk_api_key=query-key",
    )
    assert key == "header-key"


def test_query_param_fallback():
    assert extract_api_key({}, "bkk_api_key=query-key") == "query-key"
    assert extract_api_key({}, "api_key=legacy") == "legacy"


def test_missing_key():
    assert extract_api_key({}, "") is None
    assert extract_api_key({"X-BKK-API-Key": "  "}, "") is None
    assert extract_api_key({"X-BKK-API-Key": "x" * 200}, "") is None
    assert extract_api_key({"X-BKK-API-Key": "bad key"}, "") is None


def test_redaction_hides_keys():
    secret = "super-secret-bkk-key"
    assert secret not in redact_secret(f"failed for {secret}", secret)
    assert "bkk_api_key=%5Bredacted%5D" in redact_query(f"bkk_api_key={secret}&x=1") or \
        "bkk_api_key=[redacted]" in redact_query(f"bkk_api_key={secret}&x=1")
    headers = redact_headers({"X-BKK-API-Key": secret, "Accept": "application/json"})
    assert headers["X-BKK-API-Key"] == "[redacted]"
    assert headers["Accept"] == "application/json"
