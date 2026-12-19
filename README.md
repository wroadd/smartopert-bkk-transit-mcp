# Smartopert BKK Transit MCP

Public remote MCP server for **Budapest and Hungarian public transport**: BKK metro, tram, bus, trolleybus and HÉV, **MÁV trains nationwide** and Volánbusz. It uses the **official [BKK FUTÁR API](https://opendata.bkk.hu)** and is read-only.

[Magyarul lent ↓](#magyarul)

This is a Smartopert public endpoint. Every caller brings their **own** BKK API key. The server does not store, cache, log or persist keys, and it has **no** default key.

## MCP endpoint

Open the landing page of the running server. It derives the public address from the incoming request, including `X-Forwarded-Proto` and `X-Forwarded-Host` behind the hosting proxy, and shows the full MCP URL for that host.

The Streamable HTTP endpoint is that address with `/mcp`. `/mcp/` is accepted as the same endpoint. Older SSE clients can use `/sse`.

Copy the URL from the landing page into the client config. Do not invent a host.

## Tools

| Tool | What it returns |
|---|---|
| `find_stop` | Stops and stations by name, with lines and coordinates. Stations come first |
| `departures` | Departure board: planned and live time, delay, cancellations, operator. Optional `line`, `start` and `minutes` (up to 240) |
| `plan_trip` | Trip options between two stop names or `lat,lon` points: walking, lines, transfers, live delays. Optional `time` and `arrive_by` |
| `train_connections` | All direct MÁV trains between two stations for a whole day. `Budapest` covers Keleti, Nyugati, Déli and Kelenföld |
| `service_alerts` | Current disruptions and diversions (BKK and MÁV) in English or Hungarian, optional `line` filter |

## Get a BKK key

1. Open [https://opendata.bkk.hu](https://opendata.bkk.hu) and request a free API key.
2. Put that key on every MCP request. The public URL is not enough by itself.

## How the key is passed

Preferred: HTTP header

```http
X-BKK-API-Key: YOUR_BKK_KEY
```

`Authorization: Bearer YOUR_BKK_KEY` is also accepted.

A query parameter is a fallback only, for clients that cannot set headers:

```text
<MCP URL from the landing page>?bkk_api_key=YOUR_BKK_KEY
```

Prefer the header. Query strings are more likely to appear in client, proxy, or access logs. This server redacts keys from its own logs and error messages. It cannot redact logs kept by a proxy in front of it.

If no key is sent, tool calls fail with a message that points to [opendata.bkk.hu](https://opendata.bkk.hu).

## Connect

Use the MCP URL printed on the landing page. It ends in `/mcp`.

**Cursor** (`mcp.json`)

```json
{
  "mcpServers": {
    "smartopert-bkk": {
      "url": "<MCP URL from the landing page>",
      "headers": {
        "X-BKK-API-Key": "YOUR_BKK_KEY"
      }
    }
  }
}
```

**Claude Desktop** (`claude_desktop_config.json`)

```json
{
  "mcpServers": {
    "smartopert-bkk": {
      "url": "<MCP URL from the landing page>",
      "headers": {
        "X-BKK-API-Key": "YOUR_BKK_KEY"
      }
    }
  }
}
```

If your Claude Desktop build only supports local servers, use a remote bridge and pass the same landing-page URL:

```json
{
  "mcpServers": {
    "smartopert-bkk": {
      "command": "npx",
      "args": [
        "-y",
        "mcp-remote",
        "<MCP URL from the landing page>",
        "--header",
        "X-BKK-API-Key: YOUR_BKK_KEY"
      ]
    }
  }
}
```

**Generic MCP JSON**

```json
{
  "mcpServers": {
    "smartopert-bkk": {
      "type": "http",
      "url": "<MCP URL from the landing page>",
      "headers": {
        "X-BKK-API-Key": "YOUR_BKK_KEY"
      }
    }
  }
}
```

## Privacy

- The BKK key is read from the current request only.
- Keys are not written to disk, not cached, and not reused for another caller.
- There is no server-side `BKK_API_KEY` fallback.
- Error messages and logs must not contain the key. Query parameters that carry a key are redacted.
- The landing page and `/health` do not need a key. Tool calls do.

## Abuse protection

- Per-IP rate limit on MCP endpoints (60 requests / minute). Forwarded client IPs are trusted only from the local proxy.
- Concurrent MCP requests are capped globally and per IP.
- Request timeout (50 seconds; SSE GET 120 seconds).
- Request bodies are limited to 64 KiB.
- Upstream BKK errors are mapped to short messages (timeout, 401/403, 429, 5xx).
- The upstream host is fixed to the official BKK FUTÁR API.

## Run locally

```bash
uv sync
uv run smartopert-bkk-transit-mcp
```

Open the landing page served by that process. For a local process the page does not print a loopback URL; point a local MCP client at the same host and port with `/mcp`.

```bash
uv run pytest
```

Tests mock the BKK API. CI does not need a real key.

## Limits

- Live predictions exist for buses, trams and trolleybuses. Metro and MÁV trains mostly show the timetable (`realtime: false`).
- `train_connections` lists direct trains only. For journeys with a change, use `plan_trip`.
- No ticket prices or sales. The API has none.

---

## Magyarul

Nyilvános MCP-szerver a **budapesti és magyarországi közösségi közlekedéshez**: BKK metró, villamos, busz, troli és HÉV, **MÁV-vonatok országosan**, valamint Volánbusz. A **hivatalos [BKK FUTÁR API](https://opendata.bkk.hu)**-t használja, csak olvas.

Ez a Smartopert nyilvános végpontja. Minden hívó a **saját** BKK API-kulcsát küldi. A szerver a kulcsot nem tárolja, nem gyorsítótárazza, nem naplózza, és **nincs** saját alapértelmezett kulcsa.

### MCP-végpont

Nyisd meg a futó szerver nyitóoldalát. Az oldal a bejövő kérésből állítja elő a nyilvános címet, a proxy `X-Forwarded-Proto` és `X-Forwarded-Host` fejlécét is figyelembe véve, és kiírja a teljes MCP URL-t. A Streamable HTTP végpont ennek a címnek a `/mcp` útvonala. A `/mcp/` ugyanaz a végpont.

### Eszközök

| Eszköz | Mit ad vissza |
|---|---|
| `find_stop` | Megállók és állomások név szerint, járatokkal és koordinátákkal. Az állomások elöl |
| `departures` | Indulási tábla: menetrend szerinti és valós idejű indulás, késés, kimaradás, üzemeltető |
| `plan_trip` | Útvonaltervezés két megállónév vagy `lat,lon` pont között |
| `train_connections` | Két állomás közötti összes közvetlen MÁV-vonat egy teljes napra |
| `service_alerts` | Aktuális forgalmi változások és zavarok (BKK és MÁV) |

### BKK-kulcs

1. Igényelj ingyenes kulcsot: [https://opendata.bkk.hu](https://opendata.bkk.hu).
2. A kulcsot minden MCP-kéréshez küldd el. A nyilvános URL önmagában nem elég.

Elsődleges mód: `X-BKK-API-Key` fejléc. A `?bkk_api_key=` csak tartalék, mert a lekérdezési sztring gyakran bekerül a proxy naplóiba.

### Kapcsolódás

A Cursor / Claude Desktop / általános MCP JSON példákban a nyitóoldalon kiírt MCP URL-t használd, a kulcs helyére pedig a saját BKK-kulcs kerül.

### Adatvédelem

A kulcs csak az adott kérés idejére él a memóriában. A szerver nem ment kulcsot, és hibaüzenetben sem adja vissza.

## License

MIT. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

Based on [kukshaus/hu-transit-mcp](https://github.com/kukshaus/hu-transit-mcp) by Sergej Kukshausen (MIT). Smartopert modifications: remote Streamable HTTP hosting, per-request bring-your-own BKK keys, landing page, rate limits and timeouts.

Not affiliated with BKK Zrt. or MÁV. Data © BKK Zrt. via BKK FUTÁR / opendata.bkk.hu.
