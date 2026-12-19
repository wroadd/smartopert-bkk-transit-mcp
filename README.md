# Smartopert BKK Transit MCP

Public remote MCP server for **Budapest and Hungarian public transport**: BKK metro, tram, bus, trolleybus and HÉV, **MÁV trains nationwide** and Volánbusz. It uses the **official [BKK FUTÁR API](https://opendata.bkk.hu)** and is read-only.

[Magyarul lent ↓](#magyarul)

This is a Smartopert public endpoint. Every caller brings their **own** BKK API key. The server does not store, cache, log or persist keys, and it has **no** default key.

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

Fallback for clients that cannot set headers:

```text
https://YOUR-PUBLIC-HOST/mcp?bkk_api_key=YOUR_BKK_KEY
```

Prefer the header. Query strings are more likely to appear in client or proxy logs. This server redacts keys from its own logs and error messages.

If no key is sent, tool calls fail with a message that points to [opendata.bkk.hu](https://opendata.bkk.hu).

## Connect

Replace `https://YOUR-PUBLIC-HOST` with the published address. The MCP endpoint is `/mcp` (Streamable HTTP). `/sse` is available for older SSE clients.

**Cursor** (`mcp.json`)

```json
{
  "mcpServers": {
    "smartopert-bkk": {
      "url": "https://YOUR-PUBLIC-HOST/mcp",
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
      "url": "https://YOUR-PUBLIC-HOST/mcp",
      "headers": {
        "X-BKK-API-Key": "YOUR_BKK_KEY"
      }
    }
  }
}
```

If your Claude Desktop build only supports local servers, use a remote bridge:

```json
{
  "mcpServers": {
    "smartopert-bkk": {
      "command": "npx",
      "args": [
        "-y",
        "mcp-remote",
        "https://YOUR-PUBLIC-HOST/mcp",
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
      "url": "https://YOUR-PUBLIC-HOST/mcp",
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

- Per-IP rate limit on MCP endpoints (60 requests / minute).
- Request timeout (50 seconds).
- Upstream BKK errors are mapped to short messages (timeout, 401/403, 429, 5xx).

## Run locally

```bash
uv sync
uv run smartopert-bkk-transit-mcp
```

Then open `http://127.0.0.1:8000/` and point an MCP client at `http://127.0.0.1:8000/mcp` with your key.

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

Elsődleges mód: `X-BKK-API-Key` fejléc. Ha a kliens nem tud fejlécet küldeni: `?bkk_api_key=A_KULCS`. A fejléc a biztonságosabb.

### Kapcsolódás

A fenti Cursor / Claude Desktop / általános MCP JSON példákban a `https://YOUR-PUBLIC-HOST/mcp` címet a közzétett címre kell cserélni, a kulcs helyére pedig a saját BKK-kulcs kerül.

### Adatvédelem

A kulcs csak az adott kérés idejére él a memóriában. A szerver nem ment kulcsot, és hibaüzenetben sem adja vissza.

## License

MIT. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

Based on [kukshaus/hu-transit-mcp](https://github.com/kukshaus/hu-transit-mcp) by Sergej Kukshausen (MIT). Smartopert modifications: remote Streamable HTTP hosting, per-request bring-your-own BKK keys, landing page, rate limits and timeouts.

Not affiliated with BKK Zrt. or MÁV. Data © BKK Zrt. via BKK FUTÁR / opendata.bkk.hu.
