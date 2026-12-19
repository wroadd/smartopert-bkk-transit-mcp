# Security

## Reporting a vulnerability

Please report security issues privately. Do not open a public GitHub issue for a vulnerability.

- Use GitHub private vulnerability reporting: [https://github.com/wroadd/smartopert-bkk-transit-mcp/security/advisories/new](https://github.com/wroadd/smartopert-bkk-transit-mcp/security/advisories/new)
- Or email the maintainer at peter.zsak@gmail.com

Include the affected endpoint or file, the impact, and steps to reproduce. You should receive an acknowledgement within a few days.

## Scope

This server is a public, read-only MCP front end for the official BKK FUTÁR API. Callers supply their own BKK API key on each request. The server does not store keys and has no key of its own.

Please do not include a real BKK API key in a report. A redacted example is enough.

## Handling keys

Send the key in the `X-BKK-API-Key` header. A query parameter is accepted only as a fallback. Query strings are often recorded by clients and proxies, and this server cannot redact those external logs.

## Abuse counters

The published host stores per-IP request counts and in-flight leases in its own database so the limits apply across server instances. Those rows hold a client IP and timestamps only. They do not hold BKK API keys. Expired rows are deleted.
