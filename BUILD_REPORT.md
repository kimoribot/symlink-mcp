# BUILD_REPORT — Symlink Data API MCP server

Built 2026-12-12 against `briefs/2026-12-12-mcp-registry.md`. This file says what
was run and what was not. Anything claimed here was watched happening.

**Three rounds, same day.** The first (below, "First build") built the server and
published the registry listing, when `mcp.symlink.online` did not resolve yet. The
second ("Discovery files") added the public discovery documents and ran against the
now-live host. The third ("Self-serve key") added `request_api_key`, so a client can
get a key without leaving the session. Several lines in the first round were true when
written and are now out of date; each is marked `[superseded]` rather than quietly
rewritten.

## Where it stands now (Dec 13 2026, after the keyless-trial round)

| Piece | State |
| --- | --- |
| `projects/mcp-server` — app, 13 tools, tests, deploy files | done, committed on `main` |
| Offline test suite | **83 passed**, no network |
| App + venv on the VPS (`/home/symlink/mcp`) | deployed by `deploy/deploy.sh` |
| `mcp.service` (systemd) | **installed, `enabled`, `active`** — the operator ran the root step |
| Caddy block for `mcp.symlink.online` | **applied** — `https://` answers with a real certificate |
| DNS record | **created** — `mcp.symlink.online` resolves, through Cloudflare |
| `https://mcp.symlink.online/mcp` | **live** — `tools/list` returns 13 tools over public TLS |
| Registry listing `io.github.kimoribot/symlink-data@1.0.0` | published, `active`, `isLatest: true` |
| Discovery files (card, mcp.json, ai-catalog, robots) | **live and verified**, see below |
| Keyless trial (6 tools, 5 calls/IP/day) | **live and verified** from outside, see below |
| Public mirror `github.com/kimoribot/symlink-mcp` | `origin` of this checkout; pushed with each round |

## Keyless trial (Dec 13 2026, `briefs/2026-12-13-mcp-keyless-trial.md`)

Four outside `zip_search` calls hit the key wall and none came back with a key. A key
is free and instant, but that is not evidence — an agent has to see real data once.
So six cheap tools now answer keyless: **5 calls per address per UTC day**, under a
cap for the whole server, and every trial reply (data *or* refusal) names
`request_api_key` and https://symlink.online/api#keyform.

`app/trial.py` is the whole feature: who counts as the caller, how many calls they
have, and the note. `upstream.fetch` is the policy layer now — a key goes through
`_forward` exactly as before, keyless goes through the gate — and `tools.py` passes
`trial.identify(context)` on all twelve data calls so no tool has to know which path
it is on.

### Where the free data actually comes from

The brief said "the ones already keyless-capable in design", and the store already had
that: `/api/reference`'s **keyless demo** (`store-fx/app/dataapi/demo.py`) — ask with
`X-Symlink-Demo: 1` + `Sec-Fetch-Site: same-origin`, and `serve()` answers from the
endpoints in `catalog.DEMO`, which are the ones answered from data the store holds or
one cached feed shared by every caller. The store caps it itself (25 per source IP per
UTC day, a site-wide daily cap, a burst limit) and its answers carry `"demo": true`.
Nothing is minted or bypassed here; the store keeps every limit.

Which of the twelve are in it was checked against the live store, not read off a list:
`/v1/zip/{zip}`, `/v1/zip/search`, `/v1/fx/latest`, `/v1/fx/convert`,
`/v1/holidays/us` and `/v1/weather/point` answer 200 with `x-symlink-demo: true`;
`/v1/geocode`, `/v1/weather/alerts`, `/v1/tides/*` and `/v1/vehicles/*` answer 401
"this endpoint isn't in the keyless demo". So `TRIAL_TOOLS` is those six. `holidays`
is in for the US only — the store's demo set lists the literal `/v1/holidays/us` — and
a keyless `country: "DE"` comes back from the store as a refusal, which gives the
trial call back (see refund) rather than charging for it.

**The one number the brief got wrong, on purpose.** It suggested a global cap of ~500.
Every trial call reaches the store from this box's single address, so the store counts
all MCP trial users as **one visitor** and spends its 25-a-day allowance on all of
them together. A 500 here could never be reached; it would only move the wall into the
store's 429. So `SYMLINK_TRIAL_GLOBAL_DAILY` defaults to **25**, matching the store,
with the reason in a comment in both `config.py` and `trial.py`. Raising it means
raising the store's demo allowance too, on the other box.

### Who the caller is, and when `CF-Connecting-IP` is believed

The peer is `request.client.host`, which is what uvicorn resolves with
`--proxy-headers` (the systemd unit sets it, `forwarded_allow_ips` left at its default
of loopback): the last hop our own Caddy saw, which is the one address an off-box
caller cannot forge, because Caddy appends it. Behind Cloudflare that hop is a
Cloudflare edge, and **only there** is `CF-Connecting-IP` the caller's real address —
anyone who skips Cloudflare and reaches Caddy on 443 directly (which still works: the
origin is not firewalled to CF-only) can put any address in that header, and a trial
counted against a stranger's address is a trial nobody is spending. The ranges are
vendored in `trial.py` from https://www.cloudflare.com/ips-v4 + ips-v6 (Dec 13 2026),
overridable with `SYMLINK_CF_CIDRS`; a malformed entry in an override is dropped
rather than trusted.

The journal gets `keyless_trial ok ip=<hash> tool=<name>` and the same with `denied`,
plus `reason=ip|global` so the two caps can be told apart. The hash is salted —
`SYMLINK_IP_SALT` if set, else random per process, so the numbers cannot be lined up
across a restart (the counters do not survive one either). `/healthz` grew a `trial`
block (caps, `used`, `addresses`) and `counts` grew `trial_ok` / `trial_denied`, kept
apart from `ok` because the plan counts stranger completions and explicitly does not
count keyless calls.

A trial slot is spent only when data came back: a call the store refused or could not
serve is given back, mirroring the store's own `demo.refund`, so the two budgets stay
in step. Counters are in memory, reset at midnight UTC and on restart — no DB, nothing
to keep in step across a deploy, which the brief asked for and `trial.py` says so.

### Verified, by running it against the public URL

From this Mac, through Cloudflare, six keyless `zip_search` calls:

| Call | Result |
| --- | --- |
| 1 | real data (14 Boulder ZIPs) + `trial` field: "4 of 5 left today for this address" |
| 2-5 | real data, note counting down 3, 2, 1, 0 |
| 6 | `isError` — "That is today's keyless trial used up on this address — 5 calls a day, and they reset at midnight UTC", then the key prompt with `request_api_key` and the form |

Spoofing, from a peer that is not Cloudflare (curl `--resolve` straight to
`178.104.191.79:443`, so the request never touched Cloudflare):

| Attempt | Result |
| --- | --- |
| `CF-Connecting-IP: 8.8.8.8` | refused — counted against this Mac's real address, which was already spent |
| `CF-Connecting-IP: 1.1.1.1` | refused, same |
| `CF-Connecting-IP: 9.9.9.9` + `X-Forwarded-For: 104.16.0.1` (a CF range) | refused — Caddy appends the true peer after anything a client sends, so the rightmost hop is what counts |

Had the header been believed, each claim would have been a fresh five-call bucket and
all three would have returned data. The trusted side of that rule — a peer inside
Cloudflare's ranges, where the header is the only way to tell callers apart — is
covered offline (`test_cf_connecting_ip_is_trusted_when_the_peer_is_cloudflare`),
because getting a second real address through Cloudflare is not something a test can
manufacture.

Journal, live: `keyless_trial ok ip=b4471cd8c15d tool=zip_search` ×5, then
`keyless_trial denied ip=b4471cd8c15d tool=zip_search reason=ip`. No raw address
anywhere, and no traceback — a refusal is an anticipated `ToolError`. `/healthz`
afterwards: `{"per_day": 5, "global_per_day": 25, "used": 5, "addresses": 1}`,
`all.trial_ok: 5`, `all.trial_denied: 5`.

### Tests: 67 → 83

`tests/test_trial.py`, 16 of them: the gate (call 6 refused, refused calls never reach
upstream), the global cap, the refund, the tools outside the trial (no upstream call,
no counter moved), `request_api_key` never gated, a keyed call untouched by any of it,
both halves of the identity rule over HTTP plus `identify()` and `from_cloudflare()`
directly, the trial set pinned as a policy, the journal line carrying a hash and not
the address, `/healthz`, and the UTC rollover.

Two existing tests had to move, both because they used a keyless `zip_lookup` to reach
the key wall and `zip_lookup` is on the trial now: `test_no_key_means_no_upstream_call_…`
and `test_the_keyless_error_names_the_tool` now use `vin_decode` and `geocode`, and the
`no_key` line in `test_counts_separate_ok_error_and_rate_limit` uses `geocode`. That is
the feature changing a documented behaviour, not a test being in the way.

### Not verified (keyless-trial round)

- The refund path live (a trial call the store refused giving the slot back) and the
  global cap live (would need 26 trial calls from 6 addresses today). Both are covered
  offline with the caps monkeypatched; live they were only reachable as far as the
  single-address budget allowed.
- The store's own demo behaviour under load — its burst limit (10/60s per source IP)
  will bite all MCP trial users together before ours does, since they share one
  address at the store. Not fixed here: it is the store's limit doing its job, same
  shape as the shared key-request budget above.
- `holidays` with a non-US country keyless: expected refusal, reasoned from the
  store's route table and its 401 copy, not exercised live (this address's five were
  spent by the time it was thought of).

## Self-serve key (Dec 12 2026, `briefs/2026-12-12-mcp-selfserve-key-tool.md`)

The channel was warm and dead-ending. 152 `POST /mcp` in the 6h before this round, and
**zero** tool calls with a key: every keyless call returned "free at
https://symlink.online/api#keyform", which is a web form, which an agent cannot fill.
The session ended there.

`request_api_key(email, purpose)` now proxies the store's own
`POST /v1/keys/request`, so a client gets a working key in the tool result and can
call a data tool on the next message.

### Why a proxy and not a mint

The store already had the endpoint, the caps and the log. Proxying means every limit
stays the store's to decide — at most **2 active free keys per email**, a
**per-address** request limit, a **global cap of 50 keys issued per UTC day**, and its
`{email, purpose, at}` log of every request. This server cannot be talked into issuing
more than the store would have, and it does not become a second place keys come from
with a second set of limits to keep honest. No store code was touched.

The store's refusal bodies are passed through rather than rewritten, including the
fields beside the headline: `limit` and `help` are the store's own number and its own
way out (an account, or `/help` for a lost key), and a generic "call failed" would
throw away the only actionable part. `_refusal_detail` reads them; nothing here
hardcodes a cap the store is free to change.

### The honest cost of proxying, stated instead of hidden

The store limits key requests **per source address** (5 an hour, read from
`app/dataapi/limits.py` on the store). A browser hits that as itself. Every request
this server makes leaves from the VPS, so **all MCP clients share one 5/hour budget**,
and they also spend the same global 50/day pool the web form spends from.

That is the store's limit doing its job, so it is not routed around: no `X-Forwarded-For`
forgery (Cloudflare sets `CF-Connecting-IP` itself, which is what the store reads, so
forging would not work anyway), and no second limiter bolted on here. What was added is
the explanation, and the two different 429s get **different** advice because the useful
answer is opposite:

- per-address limit spent → the web form *is* the way out, there the cap is your own
  connection again;
- store-wide daily pool spent → the web form *cannot* help, it spends the same pool.

### Counting, kept separate

`counts.py` gained `key_issued` beside `no_key`. `/healthz` after the live-verify:

```
{"request_api_key.key_issued": 1, "all.key_issued": 1, "weather_forecast.ok": 3,
 "all.ok": 4, "zip_search.ok": 1, "zip_search.no_key": 1, "all.no_key": 1}
```

`all.key_issued` is the number of keys this server caused to be issued — the only
thing that distinguishes an MCP-issued key from a web-form one, since the store logs
both identically. Deliberately **not** folded into `all.ok`, which has meant "a data
call answered" since launch. A refused request is not counted as an issuance: it lands
in `err` / `rate_limited` / `outage` under the same tool name.

### Verified, by running it against the public URL

All of it from the Mac over public TLS, after the deploy, not from the test suite:

- `initialize` → `io.github.kimoribot/symlink-data` 1.0.0, protocol 2025-06-18, and
  `instructions` contains `request_api_key`.
- `tools/list` → **13** tools, `request_api_key` first, `required: ["email","purpose"]`.
- `request_api_key` with `purpose` = `"mcp-live-verify-2026-12-12 (Claude Code, brief
  selfserve-key-tool)"` → a 32-hex `key` (shown in full in the session, not repeated
  here — it is a live key and this file is public), `"daily_limit": 100`, `"note":
  "free key, 100 requests/day (UTC). Shown once — store it now."}`, plus the
  `next_step` this server adds.
- **that key on `weather_forecast`** (Denver, 3 h) → real NOAA HRRR 3 km, run
  2026-12-12T21:00:00Z, steps with temperature 25.3 °F at 2026-12-13T01:00:00Z, wind
  3.7 mph WNW; `source`/`license`/`fetched_at` passed through untouched.
- **that key on `zip_search`** (Boulder CO) → `count: 11`, 80301/80302…, Boulder County.
- keyless `zip_search` → error now names `request_api_key` *and* the form.
- server card and `/.well-known/mcp.json`, fetched from outside → both mention
  `request_api_key` and the 100/day free tier.
- **the cap, live**: two more requests on the same test email — the second issued, the
  third refused with `this email already has free keys | Each email can hold at most 2
  active free keys. | Create an account at https://symlink.online/account …`. The
  store's own words, limit and way out, through the proxy.
- Before deploying, the same flow was run locally against the real store (not the
  fake), because the fake is written by the same person who writes the parser.

### Test keys this round created on the store

Excludable by their `purpose` string, which is what the brief asked for:
`mcp-live-verify-20261212@example.com` (2 keys, at its cap),
`mcp-selfserve-probe@example.com` (1), `mcp-local-smoke@example.com` (1). All free
tier, none used after issue. There is no public revoke-without-an-account path, so they
sit until the store's own housekeeping.

### Tests: 49 → 65

Sixteen new — 15 in `tests/test_mcp_server.py`, 1 in `tests/test_discovery.py`:
success and what it POSTs, a key used straight through on a data call, store refusal
passthrough, the per-email cap, the two 429s told apart, a malformed email or blank
purpose sending nothing, a 200 with no key in it not being called a success, no key
material in stdout/healthz/counts, honest separate counting, a timeout saying no key
arrived, the keyless error naming the tool, the instructions and discovery docs naming
the self-serve path, the tool being listed first, and the description's stated tool
count matching `tools/list`.

Four existing tests pinned "12 tools" and were **updated to 13, not removed**: the
wiring-table list, the argument-shape loop, the healthz tool count, and the discovery
test's `/mcp` count. Two of them got better while at it — the argument-shape loop now
also asserts the key tool has *no* `api_key` argument (asking for a key must not
require one), and the `/mcp` count now reads `EXPECTED_TOOLS` out of `deploy.sh` so the
number the deploy refuses to finish without and the number the suite demands are one
fact.

### A number that went stale mid-round, and the test that now stops it

After the deploy, reading the live `initialize` response to check the AI disclosure
turned up that `serverInfo.description` still opened "**Twelve** tools over the Symlink
Data API" with thirteen on the wire. A client reads that number and has no other way to
check it, so it is now "Twelve **data** tools" — accurate, since the thirteenth is not a
data endpoint — and `test_the_description_counts_its_own_tools_honestly` derives the
count from `tools/list` and fails if the prose disagrees. Checked both ways: it passes
as shipped and fails when the description is set back to "Twelve tools", so it is not a
test that can only ever pass.

That check also corrected a claim from the first round. The AI disclosure is not at the
top level of the `initialize` result — it is inside `serverInfo.description`, which is
where a client does get it. Verified live: `serverInfo.description` contains "Symlink
builds with AI.", and the server card and `mcp.json` each carry it too.

One existing assertion was wrong in a way this round exposed:
`assert "api_key" not in json.dumps(body)` on `/healthz` was always a loose way of
saying "no key in here", and a tool *named* `request_api_key` set it off. It now checks
for something key-shaped (`\b[0-9a-f]{32}\b`) and that counts are only `tool.status`
tallies — which is what it meant.

### Not verified (self-serve round)

- **A real MCP client** driving the key flow. Everything here is curl JSON-RPC and the
  SDK's own shapes; Claude Code, Cursor and the official inspector have not asked for a
  key through this tool.
- **The per-address limit firing.** The 429 copy is tested against the store's exact
  body shape, but nobody has actually spent the VPS's 5/hour budget to watch it.
- **Whether 5/hour is enough.** It is one number read from the store's source on Dec 12
  2026. If MCP traffic grows, this is the first thing that will need a conversation with
  the store side — not a limiter here.
- **Registry listing text.** `server.json` was left alone on purpose, so the live
  registry description still says "Bring your own free key" and does not mention the
  tool. Changing it means a republish, and the card is generated from that file, so
  editing it without republishing would put the card and the listing out of step —
  exactly the drift the single-source design exists to prevent.

## Discovery files (Dec 12 2026, `briefs/2026-12-12-mcp-discovery-files.md`)

External clients were probing standard discovery endpoints and getting 404. Five
public unauthenticated GET routes now answer them, all generated from `server.json`:

| Route | What it is |
| --- | --- |
| `/.well-known/mcp/server-card.json` | the MCP Server Card (SEP-2127, **Final**) |
| `/mcp/server-card` | the same bytes at the location SEP-2127 actually reserves |
| `/.well-known/mcp.json` | the client-config shape clients probe for |
| `/.well-known/ai-catalog.json` | AI Catalog v0.9 entry pointing at the card |
| `/robots.txt` | permissive two lines (see the Cloudflare note) |

### What the spec said, where it differed from the brief

I read the spec before writing fields, and it overrode the brief in four places. The
brief said "do not guess fields", so the spec won each time:

- **The card's schema is not the registry's `server.schema.json`.** SEP-2127 is Final
  but keeps its normative wire format in the extension repo
  (`modelcontextprotocol/ext-server-card`, `schema.json`). Required there:
  `$schema`, `name`, `description`, `version`. Optional: `title`, `websiteUrl`,
  `remotes`, `icons`, `repository`, `_meta`. So the field is **`websiteUrl`**, not the
  `website_url` the brief listed, and `$schema` must be exactly
  `https://static.modelcontextprotocol.io/schemas/v1/server-card.schema.json` — its
  pattern rejects the date-versioned form `server.json` uses.
- **There is no auth field and no pricing field.** The schema's only place to say how
  to authenticate is a remote's `headers`, so the key requirement is a real
  `KeyValueInput` there (`Authorization`, `isSecret`, `value: "Bearer {api_key}"`,
  `isRequired: false` — honest, because connecting and `tools/list` work keyless and
  only `tools/call` needs a key). Pricing and the AI disclosure went into namespaced
  `_meta`, which is what `_meta` is for. Inventing top-level `auth`/`pricing` keys
  would have produced a document a strict validator rejects.
- **Cards must not list tools.** SEP-2127 excludes primitives deliberately, because a
  static tool list drifts from what a server serves. The card lists none; a test
  asserts it stays that way.
- **`.well-known` is the spec's *rejected* location.** `docs/discovery.md` lists it
  under "Alternatives considered and not recommended"; what's reserved is
  `<streamable-http-url>/server-card`, i.e. `/mcp/server-card` — which is also one of
  the paths in the Dec 12 journal. Both are served, same bytes, same ETag.

Two brief items I want on the record:

- **`/.well-known/ai-catalog.json` was included**, because a real published spec does
  exist: AI Catalog **v0.9 release candidate** (ai-catalog.io, `Agent-Card/ai-catalog`),
  referenced normatively by SEP-2127, with the MCP entry shape spelled out
  (`identifier`, `type: application/mcp-server-card+json`, `url`). It is a release
  candidate, not final v1.0, so `specVersion` is `"0.9"` as that spec instructs. If
  you'd rather not advertise a pre-final format, deleting one `custom_route` line in
  `app/discovery.py` removes it and nothing else depends on it.
- **`Content-Type` is negotiated rather than always `application/json`.** The brief
  asked for `application/json` on all JSON routes; the spec's own interaction model is
  that a client asks for `application/mcp-server-card+json` via `Accept` and the
  server echoes it back. So: `application/json` by default (curl, browsers, health
  checks — what the brief was protecting), the spec type when asked. Both are tested.

### Verified, by running it against the public URL

All from this laptop over public TLS, after `deploy/deploy.sh`:

```
/.well-known/mcp/server-card.json        200  application/json              2595B
/mcp/server-card                         200  application/json              2595B
/.well-known/mcp.json                    200  application/json               555B
/.well-known/ai-catalog.json             200  application/json               287B
/robots.txt                              200  text/plain; charset=utf-8     3282B
```

- **The served card validates against the official schema** — `jsonschema.validate`
  against the schema fetched from the extension repo, run against the JSON that
  `https://mcp.symlink.online/.well-known/mcp/server-card.json` actually returned.
- **The card matches the live registry entry**, field for field, fetched from
  `registry.modelcontextprotocol.io`: `name`, `description`, `version`, `title`,
  `websiteUrl` and the remote URL all compare equal. That is the drift guarantee
  demonstrated against the published record, not just against the local file. A test
  pins the same equality against `server.json` on every run.
- **`Accept: application/mcp-server-card+json` → `content-type:
  application/mcp-server-card+json; charset=utf-8`**, with
  `access-control-allow-origin: *` and `cache-control: public, max-age=3600`.
- **`If-None-Match` → 304** through Cloudflare (it did not before; see the ETag bug).
  The weakening was traced by asking the same question at each hop: uvicorn on loopback
  sends `"103490…"`, Caddy (reached over TLS with `--resolve …:443:127.0.0.1` from the
  VPS) passes it through unchanged, and Cloudflare returns `W/"103490…"`. So the weak
  comparison is needed for the CDN, not the reverse proxy.
- **`supportedProtocolVersions` is measured, not guessed.** Sending `initialize` at
  each released version, the endpoint answers 2024-11-05, 2025-03-26, 2025-06-18 and
  2025-11-25 as themselves, and answers **2025-11-25 when asked for 2026-07-28** —
  that is a decline, so 2026-07-28 is not claimed. Re-checked through the public URL
  after deploy, and a test re-measures it against the running app every run.
- **`/mcp` is untouched.** `tools/list` over the public URL still returns the same 12
  tools; `POST /mcp` behaviour, counters and key issuance are unchanged, and a test
  asserts the discovery routes leave `counts` empty.
- **Prices were checked against the live pricing page before being written down**:
  Free $0 (100/day, 60/min), Plus **$5 a month** (10,000/day), Business **$49 a month**
  (500,000/day). Enterprise is a conversation, so it is not in the card.
- **A missing `server.json` cannot take the server down.** The manifest is read at
  import and the failure is captured, so the discovery routes answer 503 while `/mcp`
  carries on — tested. `deploy.sh` now rsyncs `server.json` and refuses to run without
  it, and a test fails if that rsync is ever removed.

### Three bugs found by running the deploy, not reading it

All three were already on this box before this brief; the first was killing production.

1. **`deploy.sh` was killing the live service on every deploy.** It asked "is
   `mcp.service` installed?" with `systemctl cat mcp`, which has to read
   `/etc/systemd/system/mcp.service` — and that file is `-rw------- root root`. As the
   unprivileged `symlink` user the read fails *even while the unit is loaded and
   running*, so the script took its "unit not installed yet" branch and ran
   `pkill -f 'uvicorn app.main:app … --port 8063'` against the live process.
   `Restart=always` brought it back in ~2s, which is the only reason nobody noticed;
   the branch then reported a false `ORPHAN` when systemd's restarted process was
   still holding the port. Now detected with `systemctl show mcp -p LoadState --value`
   (verified: `loaded` for the real unit, `not-found` for a bogus one, no read access
   needed), and the smoke branch refuses to touch a port it does not own.
2. **The tool-count check had never run on a provisioned box.** It piped to
   `.venv/bin/python` with no `cd`, so it died with `No such file or directory` and
   `set -e` ended the deploy. Latent only because bug 1 meant that branch was never
   reached. Now `$DEST/.venv/bin/python`; the deploy prints `tools advertised: 12`.
3. **The card's ETag never validated in production.** I compared `If-None-Match` to the
   ETag with `==`, but Cloudflare rewrites `"abc"` to `W/"abc"` on the way out, so a
   client faithfully returning the validator it was given got a full 200 forever.
   RFC 9110 §8.8.3 allows weak comparison; that's what it does now, and a test covers
   the weak, list and `*` forms.

### One thing that is not what it looks like

`/robots.txt` returns 200 and my two lines **are** in it — at the very bottom. What
comes back from the public URL is 3,282 bytes, because **Cloudflare's Managed
Robots.txt is prepending its own policy** for the whole zone, including
`Content-Signal: search=yes,ai-train=no,use=reference` and `Disallow: /` for
GPTBot, ClaudeBot, CCBot, anthropic-ai and ~40 other training crawlers. So the
effective robots.txt on `mcp.symlink.online` is not permissive for AI *training*
crawlers, and most parsers take the first matching group, which is Cloudflare's.

I left that alone: it is Kevin's zone-wide policy, it is set in the Cloudflare
dashboard rather than in this repo, and it is arguably exactly what you want on an
API host. It does not affect MCP clients — robots.txt governs crawlers, and nothing
in the MCP discovery flow is a crawler. Flagging it because "tiny permissive file"
was the brief's words and the public response is not that.

### Not verified (discovery round)

- **No real MCP client has read the card.** Claude Code, Cursor, Goose and the
  official inspector have not been pointed at it. Everything used curl and
  `jsonschema`. Whether a given client reads `.well-known`, the reserved
  `/mcp/server-card`, or only the AI Catalog is each client's choice, and none of
  that was observed.
- **No registry or directory has re-read the listing** since the card went up, and no
  crawler has been observed fetching it. The Dec 12 journal probes predate this work.
- **The AI Catalog entry is unvalidated by any tool.** v0.9 publishes no JSON Schema
  that I could find; the entry follows the prose spec and the example in
  `docs/discovery.md`, and its `url` is checked to resolve, but nothing machine-checked
  the document itself.
- **`icons` and `repository` are absent on purpose.** There is no published icon URL
  and no public git remote for this workspace, and inventing either would be a lie the
  schema invites.
- **The card's `description` differs in wording from the MCP `description` a client
  sees on `initialize`.** `server.json` caps its description at 100 chars (registry
  limit), so the card carries the short one and `app/main.py` carries the long one
  that ends "Symlink builds with AI." Same facts, different length — but they are two
  strings, and unifying them would change what `/mcp` advertises, which this brief
  ruled out. The AI disclosure therefore reaches a card reader through
  `_meta.<name>.builtWith` and the `mcp.json` note, not through the card description.
- **Caching behaviour through Cloudflare's edge** (whether it honours
  `max-age=3600` and serves 304s on its own) was not measured; only that the origin
  and the CDN path agree on the validator.

## First build (Dec 12 2026, `briefs/2026-12-12-mcp-registry.md`)

### Where it ended up at the time

| Piece | State then |
| --- | --- |
| `projects/mcp-server` — app, 12 tools, tests, deploy files | done, committed on `main` |
| Offline test suite | 28 passed (31 by the time the discovery work started) |
| App + venv on the VPS (`/home/symlink/mcp`) | deployed by `deploy/deploy.sh`, answers `/healthz` 200 on `127.0.0.1:8063` |
| `mcp.service` (systemd) | written, not installed — `[superseded: installed and active]` |
| Caddy block for `mcp.symlink.online` | written, not applied — `[superseded: applied, TLS working]` |
| DNS record | not created — `[superseded: created, resolving through Cloudflare]` |
| Registry listing `io.github.kimoribot/symlink-data@1.0.0` | published, `active`, `isLatest: true` |

**The one thing that did not work yet** `[superseded: it works now]`:
`https://mcp.symlink.online/mcp` did not resolve. `mcp.symlink.online` had no DNS
record anywhere — confirmed against 1.1.1.1 and 8.8.8.8 — because creating it is the
operator's step and the brief forbade me from doing it. So the listing was live and
pointed at a name that did not answer yet. The two steps that fixed it:

1. `sudo deploy/provision_root.sh` on the VPS (unit + Caddy block, then it proves both)
2. one proxied Cloudflare A record for `mcp.symlink.online`, created **exactly once**
   — recreating a proxied name causes the multi-hour NXDOMAIN tombstone

Both have since been done by the operator; `https://mcp.symlink.online/healthz` and
`POST /mcp` were verified over public TLS during the discovery round.

I published anyway rather than holding, because the brief names publishing as the
deliverable and sequences it before DNS exists. That ordering is the only reason a
public listing currently points at a dead host; flagging it rather than quietly
leaving it unpublished, since `mcp-publisher publish` is one command and was the
stated goal. If you would rather it not be advertised until the name resolves:
`mcp-publisher status` can move the version off `active`.

### Verified, by running it (first build)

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

#### A bug worth recording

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

### Review round (first build)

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

### Not verified (first build)

- **`https://mcp.symlink.online/mcp` over the public URL.** No DNS, so never
  exercised. The listing's advertised URL is therefore unproven end to end.
  `[superseded: proven during the discovery round — tools/list returns 12 tools over
  public TLS, and initialize negotiates normally]`
- **The systemd unit.** Not installed (root step). The VPS app was proven by running
  uvicorn manually as `symlink` on port 8063, so the unit's `ExecStart`, venv and
  hardening directives have never been executed by systemd.
  `[superseded: systemd has been running it since; deploy.sh restarts it and proves
  /mcp afterwards, and the hardening directives have held]`
- **Caddy.** No block applied, no certificate issued, no TLS path tested.
  `[superseded: applied. Verified by curling https://mcp.symlink.online with
  --resolve …:443:127.0.0.1 from the VPS, so the request terminates in Caddy without
  leaving the box: TLS handshake fine, and the card's strong ETag comes back
  unchanged — it is Cloudflare that weakens it, not Caddy.]`
- **A real MCP client.** Everything used curl JSON-RPC and the SDK's own shapes.
  Claude Code, Cursor or the official inspector have not connected.
- **Subregistry propagation.** The official registry says `active`; the mirrors and
  directories that read it have not been checked.
- **Stateful-session clients.** The server runs `stateless_http=True`. A client that
  insists on a session id from `initialize` has not been tested against it.
- **Anything money-related.** No Stripe, no checkout, no charges — the brief makes
  this a distribution piece with no payments.

### Notes on choices (first build)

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
