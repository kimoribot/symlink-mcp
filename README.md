# Symlink Data API — remote MCP server

[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-kimoribot-symlink-mcp-f6a29859/badge.svg)](https://www.tensorblock.co/mcp/servers/github-kimoribot-symlink-mcp-f6a29859)

A remote [MCP](https://modelcontextprotocol.io) server that puts the
[Symlink Data API](https://symlink.online/api) in front of agents that speak MCP.
It is a thin proxy: twelve data tools, each one GET on one existing public endpoint,
plus `request_api_key`, which hands a client a free key from inside the session. No
accounts, no payments, no data held here. Its job is distribution — someone who
needs tide predictions or a VIN decode from inside an agent finds our API through
it and gets a free key without leaving the session to do it.

- Endpoint: `https://mcp.symlink.online/mcp` (streamable HTTP)
- Registry listing: `io.github.kimoribot/symlink-data` on
  [registry.modelcontextprotocol.io](https://registry.modelcontextprotocol.io)
- Server card: `https://mcp.symlink.online/.well-known/mcp/server-card.json`
- Health: `https://mcp.symlink.online/healthz`

## Bring your own key

**This server holds no API key of its own.** Every data call forwards the caller's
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

## No key yet: `request_api_key`

Until this tool existed, every keyless call ended by pointing an agent at a web form
it cannot fill. Now the session can finish itself:

```jsonc
{"name": "request_api_key",
 "arguments": {"email": "dev@example.com", "purpose": "tide tables for a sailing app"}}
→ {"key": "…", "daily_limit": 100, "note": "free key, 100 requests/day (UTC). Shown once — store it now.",
   "next_step": "Call the tool you wanted with api_key set to this key. …"}
```

It is a **proxy**, not a mint: one `POST` to the store's own `/v1/keys/request`, so
every limit stays the store's — at most 2 active free keys per email, a per-address
request limit, a global cap on keys issued per UTC day, and its log of every request.
Nothing is reimplemented here, so nothing here can be talked into issuing more than the
store would have. The key is shown once and this server keeps no copy of it.

**One honest consequence of proxying.** The store limits key requests per source
address. A browser hits that limit as itself; every request from this MCP server
leaves from one address, so MCP clients share that single budget. It is not routed
around and there is no second limiter — a caller who is shut out is told so, with the
web form named, because there the cap falls back to their own connection.

Counting keeps the two apart: `all.key_issued` in `/healthz` counts keys this server
caused to be issued, which is the only thing distinguishing an MCP-issued key from a
web-form one. A refused request is not counted as an issuance.

## No key at all: five trial calls a day

An agent that arrives with no key used to get one answer — "here's the form" — and
vanish. Four `zip_search` calls bounced that way on Dec 12 2026 and none came back
with a key. So six cheap tools answer keyless: **`zip_lookup`, `zip_search`,
`holidays` (US), `fx_rates`, `fx_convert`, `weather_forecast`** — five calls a day
per address, under a cap for the server as a whole.

A trial call is not our data and not a free pass: it goes to the store's own keyless
demo tier, the one `/api/reference` uses, which covers only endpoints answered from
data the store already holds or from one cached feed shared by every caller, and
which the store caps itself. Everything else here — geocode, weather alerts, VIN,
recalls, tides — calls an upstream per query or shares a tight third-party quota, and
still needs a key. `request_api_key` is never gated: asking for a key is the one
thing that has to work keyless.

Every trial reply, including the ones that say no, ends with the way out:

> Keyless trial call on zip_lookup: 4 of 5 left today for this address. For
> unlimited calls, call the `request_api_key` tool … or use
> https://symlink.online/api#keyform.

On a successful call that line is a `trial` field inside the JSON, so an agent that
parses the body still can.

**Which address.** The caller is the last hop our own Caddy saw — what uvicorn
resolves with `--proxy-headers`, which the systemd unit sets. Behind Cloudflare that
hop is a Cloudflare edge, and only there does `CF-Connecting-IP` carry the caller's
real address: anyone who skips Cloudflare and reaches Caddy directly can put any
address in that header, and a trial counted against a stranger's address is a trial
nobody is spending. So the header is believed only when the peer is in Cloudflare's
published ranges (vendored in `app/trial.py`; `SYMLINK_CF_CIDRS` overrides). The
journal gets a salted hash, never the address: `keyless_trial ok ip=<hash>
tool=zip_lookup`.

**The numbers to know.** `SYMLINK_TRIAL_PER_IP` (5) and `SYMLINK_TRIAL_GLOBAL_DAILY`
(25). The global one is not free to raise on its own: every trial call reaches the
store from this box's single address, so the store counts all MCP trial users as one
visitor and spends its 25-a-day demo allowance on all of them together — a bigger
number here moves the wall into the store's 429 rather than past it. Counters are in
memory, reset at midnight UTC and on restart, which is deliberate at this scale: no
DB, nothing to keep in step across a deploy. `/healthz` reports today's tally.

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

## The thirteen tools

The brief's eight subjects became twelve endpoints, because four need a companion
to be usable at all — you cannot call `tide_predictions` without a station id from
`tide_stations`, and a forecast is what people actually want next to the alerts.
The thirteenth is not a data endpoint: it is how a caller gets the key the other
twelve need, and it is listed first so a client finds it before a call fails.

| Tool | Upstream endpoint | What it gives you |
| --- | --- | --- |
| `request_api_key` | `POST /v1/keys/request` | A free working key, in the result, no signup |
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

Six of them answer keyless on the trial — `zip_lookup`, `zip_search`, `holidays`,
`fx_rates`, `fx_convert`, `weather_forecast` — see
[No key at all](#no-key-at-all-five-trial-calls-a-day). The rest need a key because
they cost an upstream call each time.

Every upstream response carries its own `source`, `source_url` and `license`, and
this server passes them through untouched.

## Layout

```
app/main.py       the ASGI app: /mcp and /healthz
app/discovery.py  the public discovery documents, generated from server.json
app/tools.py      the thirteen tools
app/upstream.py   the one httpx call, and how its failures become agent-readable errors
app/trial.py      the keyless trial: who counts as the caller, and how many calls they have
app/config.py     settings, all with working defaults
app/counts.py     count-only logging — never a key, never an argument
tests/            offline; a fake upstream stands in for symlink.online
deploy/           deploy.sh (unprivileged) + provision_root.sh + mcp.service (root)
server.json       the MCP Registry listing, and the single source the card is built from
```

## Develop

```sh
python3.11 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest             # offline, no network, no keys
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8063
```

`python -m pytest`, not `pytest`: `-m` puts the repo root on `sys.path`, which is how
`from app import ...` resolves in the tests. The bare console script does not, and the
suite dies at import with `No module named 'app'`.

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

`/healthz` carries the tallies: `counts` is per-tool outcomes since start (with
`trial_ok` / `trial_denied` kept apart from `ok`, because a keyless call is not a
completion), and `trial` is today's keyless trial — the two caps, how much of the
global one is spent, and how many addresses used it. Counts only, never an address.
The journal gets one line per trial call (`keyless_trial ok ip=<hash>
tool=zip_lookup`), which is what distinguishes a trial call from a keyed one when
the numbers are read back.
