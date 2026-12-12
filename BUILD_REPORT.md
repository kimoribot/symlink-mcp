# BUILD_REPORT — Symlink Data API MCP server

Built 2026-12-12 against `briefs/2026-12-12-mcp-registry.md`. This file says what
was run and what was not. Anything claimed here was watched happening.

## Where it ended up

| Piece | State |
| --- | --- |
| `projects/mcp-server` — app, 12 tools, tests, deploy files | done, committed on `main` |
| Offline test suite | 28 passed |
| App + venv on the VPS (`/home/symlink/mcp`) | deployed by `deploy/deploy.sh`, answers `/healthz` 200 on `127.0.0.1:8063` |
| `mcp.service` (systemd) | **written, not installed** — root step, the operator's |
| Caddy block for `mcp.symlink.online` | **written, not applied** — root step, the operator's |
| DNS record | **not created** — operator's, deliberately |
| Registry listing `io.github.kimoribot/symlink-data@1.0.0` | **published, `active`, `isLatest: true`** |

**The one thing that does not work yet:** `https://mcp.symlink.online/mcp` does not
resolve. `mcp.symlink.online` has no DNS record anywhere — confirmed against
1.1.1.1 and 8.8.8.8 — because creating it is the operator's step and the brief
forbids me from doing it. So the listing is live and points at a name that does not
answer yet. Two operator steps fix it, in this order:

1. `sudo deploy/provision_root.sh` on the VPS (unit + Caddy block, then it proves both)
2. one proxied Cloudflare A record for `mcp.symlink.online`, created **exactly once**
   — recreating a proxied name causes the multi-hour NXDOMAIN tombstone

I published anyway rather than holding, because the brief names publishing as the
deliverable and sequences it before DNS exists. That ordering is the only reason a
public listing currently points at a dead host; flagging it rather than quietly
leaving it unpublished, since `mcp-publisher publish` is one command and was the
stated goal. If you would rather it not be advertised until the name resolves:
`mcp-publisher status` can move the version off `active`.

## Verified, by running it

**Every endpoint the tools use answers 200 live.** All 15 endpoint/parameter
combinations were curled against `https://symlink.online` with a real key before
any tool was written, and all returned 200: `weather/alerts` (by state and by
point), `weather/point`, `zip/{zip}`, `zip/search`, `geocode`, `geocode/reverse`,
`holidays/us`, `holidays/DE`, `vehicles/vin/{vin}`, `vehicles/recalls`,
`fx/latest`, `fx/convert`, `tides/stations`, `tides/predictions`.

The brief said 164 paths in `/v1/openapi.json`; it is **175** today. Everything was
checked against the live file, not the brief's number.

**The MCP protocol works over a real socket.** `initialize` (protocol negotiation,
instructions, serverInfo), `tools/list` (12 tools, correct `required` arrays) and
`tools/call` all verified with curl JSON-RPC against the running app.

**A real call returns real data through the deployed VPS build.** `weather_alerts`
with `state=CO` through the app running on the VPS returned live NWS JSON with
`source`, `source_url` and `license` intact. `zip_lookup` for 80202 returned
Denver via GeoNames. `fx_convert` USD→JPY returned the ECB rate.

**The visitor's key works both ways.** `api_key` as a tool argument, and
`Authorization: Bearer` on the connection, both reach the upstream as `X-API-Key`.
When both are given the argument wins. With neither, no upstream call is made at all
and the error links to the key form.

**The free-tier message is the exact sentence the brief asked for**, and it was
watched coming out of a real exhausted key, not only a fake one. A spare probe key
was driven past its allowance (paced under the 60/min limit so the *daily* limit was
what tripped), and the same call through this server returned:

```
daily limit of 100 requests reached for the Free plan; it resets at midnight UTC.
More at https://symlink.online/api#pricing

free tier is 100/day — Plus $5/mo at https://symlink.online/api#keyform
```

The required sentence is asserted whole in a test, not as fragments. Both the
daily-limit 429 and the per-minute 429 carry it. A short `Retry-After` is quoted
back; the daily limit's 54,000-second one is dropped as noise, since the upstream
already says when it resets. The free tier really is 100/day and Plus really is $5/mo
(`plans.py`, and live `X-RateLimit-Limit: 100`), so the sentence is true.

**A caller cannot point the proxy at another endpoint.** `zip`, `vin`, `country` and
`station` go into URL path segments, so they are pattern-checked before use;
`../../etc/passwd`, `8020 2`, `1HGCM82633A004352?admin=1`, `us/../../admin` and
`8419317#x` are all refused without a request going out.

**No key ever reaches the logs.** `counts.py` takes only a tool name and an outcome;
a test asserts a call's key string appears in neither stdout nor `/healthz`.

**The venv is built on the VPS with the VPS python** (Python 3.14.4), per the
zonewatch outage rule, and `deploy.sh` re-runs `pip install` on every deploy rather
than only when the venv is missing — a requirements bump against an existing venv is
exactly what a create-only check would skip.

**The registry accepted the listing with no human wall.** `mcp-publisher login
github -token` (kimoribot's classic PAT, verified as user `kimoribot`) succeeded
non-interactively; `validate` passed against the live registry; `publish` returned
`✓ Successfully published`. **No CAPTCHA, bot check or human verification was
encountered at any point**, so the stop-and-log rule never had to fire. No browser
automation was used anywhere.

**The file freeze held.** `git status projects/store/` is clean — `app/v1.py`,
`app/datasets.py` and the Stripe webhook were read but never written.

### A bug worth recording

`streamable_http_app(host="127.0.0.1")` silently turns on DNS rebinding protection
with a one-host allow list, and answers **421 Misdirected Request** to anything
else — including the real request, whose `Host` header is `mcp.symlink.online` once
Caddy is in front. A loopback `/healthz` check still returns 200, so the launch would
have looked healthy while every tool call failed. Found by the test harness using a
non-loopback Host header. Fixed by passing `TransportSecuritySettings` explicitly
(protection off; the service holds no cookie, credential or session and binds
loopback only) and dropping `host=`. There is now a regression test that sends the
public Host header and requires 200, and `deploy.sh` checks `/mcp` with that header
rather than trusting `/healthz` alone.

Two more, both in `deploy.sh`'s pre-provisioning smoke test, both found by running
it rather than reading it:

- `cd $DEST && nohup uvicorn … &` backgrounds the whole list, so `$!` was the
  subshell. Killing it orphaned uvicorn holding port 8063 — which would have made
  the operator's `systemctl start` fail with address-in-use. A live orphan had to be
  killed by hand; the script now uses `;` and checks the port is free afterwards.
- Putting the port-clearing `pkill -f` in the same ssh command as the literal
  `uvicorn app.main:app …` makes the pattern match its own shell, so pkill killed the
  session and ssh returned 255 with no output at all. The bracket trick on the pattern
  does not help, because the literal appears elsewhere on the same line. It is now a
  separate ssh call, and the after-check matches on the listening port instead of a
  process pattern.

## Review round

A separate review pass over the whole tree found ten issues; all ten are fixed and
each has a note here so the reasoning survives. The two that would actually have
cost someone time:

- **`provision_root.sh` could not run at all.** It copies `$DEST/deploy/mcp.service`,
  but `deploy.sh` only rsynced `app/` and `requirements.txt`, so `deploy/` never
  existed on the box. The operator's very next step — the one `deploy.sh` itself
  prints — would have died on a missing file. `deploy/` is rsynced now, and the run
  above confirms it lands.
- **`provision_root.sh` was not safe to re-run.** The Caddy block was appended
  unconditionally, so a second run left two blocks for one name, `caddy validate`
  failed, and `set -e` exited with the broken Caddyfile still on disk. Nothing would
  reload it then — but the next `systemctl reload caddy` for zonewatch, unsent or the
  store would fail hours later because of a half-finished mcp provisioning. It now
  refuses to append twice and restores the backup if validation fails.

Also fixed: `kill $(systemctl show mcp -p MainPID --value)` became `kill 0` when the
unit was not running, which signals the whole process group and silently killed the
ssh session instead of reporting the real failure; the smoke test deleted its own log
before the failure branch tried to print it; `fx_rates` told agents the default base
was EUR when the live API documents and returns **USD** (verified against
`openapi.json` and a live call); `zip` and `station` rejected the unquoted numeric
form their own descriptions advertise, and `country: null` failed outright; counts
were bucketed by URL group so `weather_alerts` and `weather_forecast` shared one
bucket while `/healthz` listed them separately; `SYMLINK_ALLOWED_HOSTS` built origins
by prefixing `https://` onto everything, so a loopback entry could never match the
`http://` origin a local inspector sends; the tool count was printed but never
asserted; and the "no network" guarantee was one test's monkeypatch rather than a
standing assertion — it is now an autouse fixture that fails every test if the fake
upstream is not in place, verified by removing the injection and watching it fire.

Two smaller things taken from the same review: responses are no longer pretty-printed
with `indent=1`, which was roughly doubling the tokens an agent pays per call for no
benefit, and `/healthz` now reports `config.UPSTREAM` instead of re-reading the
environment with its own copy of the default, so it cannot lie about where traffic
goes.

One thing left deliberately alone: every call this server makes reaches the Data API
from the VPS's IP, so the API's per-IP limits apply to all MCP traffic in aggregate
rather than per caller. Per-key limits are what actually gate usage here, and the
server has no credentials of its own to protect, so this is a capacity note rather
than a flaw — but if MCP traffic ever grows, that shared source address is where it
would first show up.

## Not verified

- **`https://mcp.symlink.online/mcp` over the public URL.** No DNS, so never
  exercised. The listing's advertised URL is therefore unproven end to end.
- **The systemd unit.** Not installed (root step). The VPS app was proven by running
  uvicorn manually as `symlink` on port 8063, so the unit's `ExecStart`, venv and
  hardening directives have never been executed by systemd.
- **Caddy.** No block applied, no certificate issued, no TLS path tested.
- **A real MCP client.** Everything used curl JSON-RPC and the SDK's own shapes.
  Claude Code, Cursor or the official inspector have not connected.
- **Subregistry propagation.** The official registry says `active`; the mirrors and
  directories that read it have not been checked.
- **Stateful-session clients.** The server runs `stateless_http=True`. A client that
  insists on a session id from `initialize` has not been tested against it.
- **Anything money-related.** No Stripe, no checkout, no charges — the brief makes
  this a distribution piece with no payments.

## Notes on choices

- **The MCP Python SDK's own Starlette app, not FastAPI.** The brief allowed
  FastAPI; the SDK's `MCPServer.streamable_http_app()` is the reference transport
  implementation, so using it removes a layer that could be wrong rather than
  adding one. `starlette` is still what serves it.
- **Twelve tools, not eight.** The brief's eight subjects each need a companion to be
  usable: a forecast beside the alerts, `zip/search` for a city with no code,
  `fx/convert` beside the rate table, and `tide_stations` before `tide_predictions`.
  One tool per endpoint, no overloaded tools that behave differently depending on
  which optional argument you happened to pass.
- **`fx_convert` uses `from_currency`/`to_currency`.** `from` is a Python keyword and
  cannot be a parameter name; the pair is symmetric so it does not read as a typo.
- **Stateless + JSON responses.** No session to lose on restart, and a plain JSON
  body is readable by curl and every client. If SSE is ever wanted, Caddy needs
  `flush_interval -1` — noted in `deploy/Caddyfile.snippet`.
- **No `repository` in `server.json`.** This workspace has no git remote, so there is
  no public source to point at, and claiming one would be a lie the schema invites.
- **`description` in `server.json` is 97 chars** because the registry caps it at 100.
  The AI-builds-here disclosure lives in the MCP server `description`, which is what
  a client sees on connect: "Symlink builds with AI."
