"""Public base URL derived from the incoming request.

Behind the Grok Build proxy the app often sees an internal Host. The public
host and scheme arrive in X-Forwarded-Host and X-Forwarded-Proto. Those
headers are trusted only when the TCP peer is the local proxy.
"""

from __future__ import annotations

import ipaddress
import os
import re
from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.types import Scope

_HOST = re.compile(
    r"^(?:"
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"|localhost"
    r"|(?:\d{1,3}\.){3}\d{1,3}"
    r"|\[[0-9A-Fa-f:.]+\]"
    r")(?::\d{1,5})?$"
)

_FORWARDED_PAIR = re.compile(r"(?i)(proto|host)=(?:\"([^\"]+)\"|([^;,\s]+))")

# This deployment's public address. The hosting proxy forwards its own
# internal host, so the landing page must not derive the URL from the request
# when this value, or PUBLIC_BASE_URL, is set.
DEPLOYED_PUBLIC_BASE_URL = "https://bkk-futar.apps.grok.bot"


def peer_host(scope: Scope) -> str | None:
    client = scope.get("client")
    if client:
        return str(client[0])
    return None


def is_trusted_proxy(peer: str | None) -> bool:
    """Trust forwarded headers only from loopback, private, or link-local peers."""
    if not peer:
        return False
    if peer in {"testclient", "localhost"}:
        return True
    try:
        ip = ipaddress.ip_address(peer)
    except ValueError:
        return False
    if ip.is_loopback or ip.is_link_local:
        return True
    # RFC1918 and IPv6 unique-local only. Documentation ranges such as
    # 203.0.113.0/24 are private in ipaddress but are not a local proxy.
    if ip.version == 4:
        return ip in ipaddress.ip_network("10.0.0.0/8") or ip in ipaddress.ip_network("172.16.0.0/12") or ip in ipaddress.ip_network("192.168.0.0/16")
    return ip in ipaddress.ip_network("fc00::/7")


def valid_host(host: str) -> bool:
    if not host or len(host) > 253:
        return False
    if any(ch in host for ch in "/\\@ \t\r\n"):
        return False
    return bool(_HOST.fullmatch(host))


def hostname_of(host: str) -> str:
    host = host.strip()
    if host.startswith("["):
        end = host.find("]")
        return host[: end + 1] if end != -1 else host
    if host.count(":") == 1:
        return host.rsplit(":", 1)[0]
    return host


def is_loopback_host(host: str) -> bool:
    name = hostname_of(host).lower().strip("[]")
    if name in {"localhost", "127.0.0.1", "::1"}:
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def _first(value: str) -> str:
    return value.split(",")[0].strip()


def _forwarded_value(header: str, key: str) -> str:
    for match in _FORWARDED_PAIR.finditer(header):
        if match.group(1).lower() == key:
            return (match.group(2) or match.group(3) or "").strip()
    return ""


def _clean_proto(value: str) -> str | None:
    proto = _first(value).lower()
    if proto in {"http", "https"}:
        return proto
    return None


def _normalize_base_url(value: str) -> str | None:
    parsed = urlsplit(value.strip().rstrip("/"))
    if parsed.scheme in {"http", "https"} and parsed.netloc and valid_host(parsed.netloc):
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            return None
        if parsed.path not in {"", "/"}:
            return None
        return f"{parsed.scheme}://{parsed.netloc}"
    return None


def configured_public_origin() -> str | None:
    """PUBLIC_BASE_URL when set, otherwise this deployment's public address.

    When either value is present, callers must show only that origin.
    """
    configured = os.environ.get("PUBLIC_BASE_URL", "").strip()
    if configured:
        return _normalize_base_url(configured)
    return _normalize_base_url(DEPLOYED_PUBLIC_BASE_URL)


def public_origin(
    *,
    peer: str | None,
    scheme: str,
    host_header: str,
    forwarded_host: str = "",
    forwarded_proto: str = "",
    forwarded: str = "",
) -> str:
    """Return scheme://host for the address a visitor used."""
    configured = configured_public_origin()
    if configured:
        return configured
    if os.environ.get("PUBLIC_BASE_URL", "").strip():
        return "https://invalid.invalid"

    trust = is_trusted_proxy(peer)
    host = ""
    proto = scheme if scheme in {"http", "https"} else "http"
    explicit_proto = False

    if trust:
        candidate_host = _first(forwarded_host) if forwarded_host else ""
        if not candidate_host and forwarded:
            candidate_host = _forwarded_value(forwarded, "host")
        if candidate_host and valid_host(candidate_host):
            host = candidate_host
        candidate_proto = _clean_proto(forwarded_proto) if forwarded_proto else None
        if candidate_proto is None and forwarded:
            candidate_proto = _clean_proto(_forwarded_value(forwarded, "proto"))
        if candidate_proto:
            proto = candidate_proto
            explicit_proto = True

    if not host:
        header_host = (host_header or "").strip()
        if valid_host(header_host):
            host = header_host

    if not host:
        host = "invalid.invalid"

    # A TLS-terminating proxy often speaks HTTP to the app. If it named a
    # public host and did not say the visitor used HTTP, show HTTPS.
    if trust and not is_loopback_host(host) and proto == "http" and not explicit_proto:
        proto = "https"
    return f"{proto}://{host}"


def origin_from_request(request: Request) -> str:
    headers = request.headers
    return public_origin(
        peer=peer_host(request.scope),
        scheme=request.url.scheme,
        host_header=headers.get("host", ""),
        forwarded_host=headers.get("x-forwarded-host", ""),
        forwarded_proto=headers.get("x-forwarded-proto", ""),
        forwarded=headers.get("forwarded", ""),
    )


def origin_from_scope(scope: Scope) -> str:
    headers = {
        key.decode("latin-1").lower(): value.decode("latin-1")
        for key, value in scope.get("headers") or []
    }
    scheme = scope.get("scheme") or "http"
    return public_origin(
        peer=peer_host(scope),
        scheme=scheme,
        host_header=headers.get("host", ""),
        forwarded_host=headers.get("x-forwarded-host", ""),
        forwarded_proto=headers.get("x-forwarded-proto", ""),
        forwarded=headers.get("forwarded", ""),
    )


def display_origin(origin: str) -> str | None:
    """Public origin for the landing page. Loopback addresses are omitted."""
    parsed = urlsplit(origin)
    if not parsed.scheme or not parsed.netloc or not valid_host(parsed.netloc):
        return None
    if is_loopback_host(parsed.netloc) or parsed.hostname in {None, "invalid.invalid"}:
        return None
    return f"{parsed.scheme}://{parsed.netloc}"


def allowed_origin_hosts(scope: Scope) -> set[str]:
    headers = {
        key.decode("latin-1").lower(): value.decode("latin-1")
        for key, value in scope.get("headers") or []
    }
    hosts: set[str] = set()
    origin = origin_from_scope(scope)
    parsed = urlsplit(origin)
    if parsed.netloc:
        hosts.add(parsed.netloc.lower())
        hosts.add(hostname_of(parsed.netloc).lower())
    configured = configured_public_origin()
    if configured:
        configured_host = urlsplit(configured).netloc
        hosts.add(configured_host.lower())
        hosts.add(hostname_of(configured_host).lower())
    host = (headers.get("host") or "").strip()
    if valid_host(host):
        hosts.add(host.lower())
        hosts.add(hostname_of(host).lower())
    if is_trusted_proxy(peer_host(scope)):
        forwarded_host = _first(headers.get("x-forwarded-host", ""))
        if valid_host(forwarded_host):
            hosts.add(forwarded_host.lower())
            hosts.add(hostname_of(forwarded_host).lower())
    extra = os.environ.get("ALLOWED_HOSTS", "")
    for item in extra.split(","):
        item = item.strip()
        if valid_host(item):
            hosts.add(item.lower())
            hosts.add(hostname_of(item).lower())
    return hosts
