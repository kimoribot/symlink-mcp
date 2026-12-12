# Symlink Data API — remote MCP server

A remote [MCP](https://modelcontextprotocol.io) server that puts the
[Symlink Data API](https://symlink.online/api) in front of agents that speak MCP.
It is a thin proxy: twelve tools, each one GET on one existing public endpoint. No
accounts, no payments, no data held here. Its job is distribution — someone who
needs tide predictions or a VIN decode from inside an agent finds our API through
it and gets a free key.

- Endpoint: `https://mcp.symlink.online/mcp` (streamable HTTP)
- Registry listing: `io.github.kimoribot/symlink-data` on
  [registry.modelcontextprotocol.io](https://registry.modelcontextprotocol.io)
- Server card: `https://mcp.symlink.online/.well-known/mcp/server-card.json`
- Health: `https://mcp.symlink.online/healthz`

## Bring your own key

**This server holds no API key of its own.** Every tool call forwards the caller's
own key to the Data API, so usage is charged to the person calling, never to us,
and there is no admin token sitting in a service that is open to the internet.

Two ways to supply it, and the argument wins if you give both:

```jsonc
// 1. as a tool argument — works in every client
{"name": "zip_lookup", "arguments": {"zip": "80202", "api_key": "…"}}
```

```jsonc
// 2. as a header on the connection, if your client can set headers
{"type": "http", "url": "https://mcp.symlink.online/mcp",
 "headers": {"Authorization": "Bearer …"}}
```

A key is free, instant, no card, 100 requests a day:
<https://symlink.online/api#keyform>. Past that, Plus is $5/mo at
<https://symlink.online/api#pricing>. When a caller hits the limit the tool error
says exactly that, with both links, so an agent can tell a human what to do.

## Discovery, before you connect

Public, unauthenticated, no counters touched — so a client or a person can find this
server without being told where it is:

| Path | |
| --- | --- |
| `/.well-known/mcp/server-card.json` | the MCP Server Card ([SEP-2127](https://modelcontextprotocol.io/seps/2127-mcp-server-cards.md)) |
| `/mcp/server-card` | the same card at the path SEP-2127 reserves |
| `/.well-known/mcp.json` | the client-config shape, with the key requirement spelled out |
| `/.well-known/ai-catalog.json` | AI Catalog v0.9 entry pointing at the card |
| `/robots.txt` | `User-agent: *` / `Allow: /` (Cloudflare prepends its own zone policy) |

Every one of them is generated from `server.json`, the same manifest that gets
published to the registry, so the card and the registry listing cannot drift. The
card deliberately lists no tools — SEP-2127 excludes primitives because a static
list would drift from what `tools/list` actually returns. See `app/discovery.py` for
why each field is where it is.

## The twelve tools

The brief's eight subjects became twelve endpoints, because four need a companion
to be usable at all — you cannot call `tide_predictions` without a station id from
`tide_stations`, and a forecast is what people actually want next to the alerts.

| Tool | Upstream endpoint | What it gives you |
| --- | --- | --- |
| `weather_alerts` | `/v1/weather/alerts` | Active NWS alerts, by state or by point |
| `weather_forecast` | `/v1/weather/point` | Hourly forecast at a lat/lon |
| `zip_lookup` | `/v1/zip/{zip}` | ZIP → city, state, county, coordinates |
| `zip_search` | `/v1/zip/search` | City → every ZIP serving it |
| `geocode` | `/v1/geocode` | Address or place → coordinates, county, tract |
| `holidays` | `/v1/holidays/{country}` | Public holidays, default US |
| `vin_decode` | `/v1/vehicles/vin/{vin}` | VIN → make, model, year, engine, plant |
| `vehicle_recalls` | `/v1/vehicles/recalls` | NHTSA recalls by make, model, year |
| `fx_rates` | `/v1/fx/latest` | ECB rate table against one base |
| `fx_convert` | `/v1/fx/convert` | Convert an amount between two currencies |
| `tide_stations` | `/v1/tides/stations` | Nearest NOAA stations, with their ids |
| `tide_predictions` | `/v1/tides/predictions` | Tide highs and lows at a station |

Every upstream response carries its own `source`, `source_url` and `license`, and
this server passes them through untouched.

## Layout

```
app/main.py       the ASGI app: /mcp and /healthz
app/discovery.py  the public discovery documents, generated from server.json
app/tools.py      the twelve tools
app/upstream.py   the one httpx call, and how its failures become agent-readable errors
app/config.py     settings, all with working defaults
app/counts.py     count-only logging — never a key, never an argument
tests/            offline; a fake upstream stands in for symlink.online
deploy/           deploy.sh (unprivileged) + provision_root.sh + mcp.service (root)
server.json       the MCP Registry listing, and the single source the card is built from
```

## Develop

```sh
python3.11 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest                       # offline, no network, no keys
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8063
```

The tests run the real ASGI app on a real loopback socket (uvicorn in a thread)
rather than an in-process transport, because the streamable-HTTP session manager
needs the ASGI lifespan and an in-process transport skips it — which is also how a
421 from Host-header validation would have gone unnoticed. One test asserts that a
request carrying the public `Host` header is accepted, and another makes any real
network use a test failure.

## Deploy

`deploy/deploy.sh` as the `symlink` user: rsyncs `app/`, builds the venv **on the
VPS with the VPS python**, restarts, and proves `/healthz` **and** `/mcp`. The
`/mcp` check is not decoration — see the SECURITY comment in `app/main.py`.

`deploy/provision_root.sh` is the one-time root part (systemd unit + Caddy block)
and is **not** run by deploy.sh; the deploy user has no root here. DNS is created
separately, from the Mac, exactly once, proxied — see the warning at the top of
that file about the NXDOMAIN tombstone.

## What is not here, on purpose

- No accounts or payments. This is distribution for the Data API, not a product.
- No caching. The Data API already caches upstream and stamps every answer with
  its source and fetch time; a second cache here would only make staleness harder
  to see.
- No logs of who called what. `counts.py` records tool name and outcome only.
- No key of our own, and no way to configure one.

## Monitoring

[![symlink.online: TLS, DMARC status](https://zonewatch.symlink.online/badge/symlink.online.svg)](https://zonewatch.symlink.online/report/symlink.online)

This server's domain is watched by [Zonewatch](https://zonewatch.symlink.online) — expiry, TLS and
email-security status, checked continuously.
