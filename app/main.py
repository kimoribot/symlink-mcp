"""The ASGI app: an MCP server over streamable HTTP at /mcp, plus /healthz.

Run with:
    uvicorn app.main:app --host 127.0.0.1 --port 8063

Two choices here are worth knowing about before you change them.

Stateless. Every request is its own session, so there is no session id to lose
when the service restarts and no per-connection state to grow without bound. That
is the right shape for what this is: a stateless proxy where the caller's key
arrives on each call. A client that does the full initialize handshake works
exactly as well as one that posts a bare tools/list.

JSON responses rather than an SSE stream. The spec lets the server pick, and a
plain JSON body is what curl, a health check and the reference client all read
without parsing an event stream. Nothing here streams partial results, so SSE
would only add framing to get rid of.
"""
from __future__ import annotations

import os

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse

from . import config, counts, discovery, tools, trial

# Name and version come from server.json, the one manifest the registry listing,
# the server card and this server are all built from — a version bump that edits
# only server.json used to leave /mcp and /healthz advertising the old number.
# If the manifest is broken the server still serves (same rule as the discovery
# routes: they 503, /mcp lives), falling back to the last-known-good pair.
# tests/test_discovery.py pins this pair against server.json so they cannot drift.
try:
    _MANIFEST = discovery.manifest()
    NAME = _MANIFEST["name"]
    VERSION = _MANIFEST["version"]
except discovery.ManifestError:
    NAME = "io.github.kimoribot/symlink-data"
    VERSION = "1.0.0"

DESCRIPTION = (
    "Twelve data tools over the Symlink Data API — US weather alerts and hourly point "
    "forecasts, ZIP code lookup and search, address geocoding, public holidays by "
    "country, VIN decoding, NHTSA vehicle recalls, ECB exchange rates with "
    "conversion, and NOAA tide stations and predictions. Every response carries its "
    "source and licence. Bring your own key, or ask for one in-session: the "
    "request_api_key tool returns a working free key immediately — no card, no "
    "signup, 100 requests a day. Symlink builds with AI."
)

# Leads with how to get a key, because that is the first thing every client of this
# server needs and the one thing that used to end a session at a web form no agent
# can fill. Instructions are what a client reads before it calls anything.
INSTRUCTIONS = (
    "Every data tool needs a Symlink Data API key, because this server deliberately "
    "holds none of its own — except that six cheap tools (zip_lookup, zip_search, "
    "holidays, fx_rates, fx_convert, weather_forecast) answer keyless for the first "
    "five calls a day from your address, so you can see real data before you get a "
    "key. No key yet? Call `request_api_key` with an email and a "
    "one-line purpose and it returns a working key in the result — free, instant, no "
    "card, no signup, 100 requests a day resetting at midnight UTC. Then pass the key "
    "as the `api_key` argument on any tool, or send `Authorization: Bearer <key>` on "
    "the connection if your client can set headers. The web form at "
    "https://symlink.online/api#keyform issues the same key if you would rather use "
    "that. Past the free tier, Plus is $5 a month and Business is $49 a month at "
    "https://symlink.online/api#pricing. Some endpoints chain: geocode an address to "
    "get a lat and lon, then call weather_forecast; call tide_stations for a station id, "
    "then tide_predictions."
)

# DNS rebinding protection guards a service that trusts whoever reaches it on
# loopback. This one binds loopback only (Caddy is the only thing that can reach
# it) and holds no cookie, no credential and no session, so a rebound name buys an
# attacker nothing they could not get by calling symlink.online from their own
# terminal.
#
# It is off on purpose, and it must be said out loud: passing `host=` to
# streamable_http_app() turns this protection ON with a one-host allow list, which
# answers 421 to anything else — including the real request, whose Host header is
# mcp.symlink.online once Caddy is in front. A loopback /healthz check would pass
# while every tool call failed. So the settings are passed explicitly here and
# `host=` is not used at all.
#
# Set SYMLINK_ALLOWED_HOSTS to a comma-separated list to turn it back on with an
# explicit allow list (e.g. "mcp.symlink.online,127.0.0.1:*").
_hosts = [h.strip() for h in os.environ.get("SYMLINK_ALLOWED_HOSTS", "").split(",") if h.strip()]
# Origins are origins, not hosts: scheme is part of the match, so a bare host is not
# a valid entry and prefixing https:// onto a loopback entry would never match the
# http:// origin a local inspector actually sends. https for the public names,
# http only for loopback, and a `:*` port wildcard is kept as the middleware expects.
def _origin(host: str) -> str:
    bare = host.split(":")[0]
    scheme = "http" if bare in ("127.0.0.1", "localhost", "::1") else "https"
    return f"{scheme}://{host}"

SECURITY = (
    TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=_hosts,
        allowed_origins=[_origin(h) for h in _hosts],
    )
    if _hosts
    else TransportSecuritySettings(enable_dns_rebinding_protection=False)
)

STATELESS = os.environ.get("SYMLINK_STATELESS", "1") != "0"
JSON_RESPONSE = os.environ.get("SYMLINK_JSON_RESPONSE", "1") != "0"


def build() -> MCPServer:
    mcp = MCPServer(
        name=NAME,
        title="Symlink Data API",
        description=DESCRIPTION,
        instructions=INSTRUCTIONS,
        version=VERSION,
        website_url="https://symlink.online/api",
    )
    tools.register(mcp)
    # The public discovery documents (server card, mcp.json, ai-catalog, robots.txt).
    # Read-only, unauthenticated, and derived from server.json — see discovery.py.
    discovery.register(mcp)

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(request):  # noqa: ARG001 — Starlette always passes the request
        """Liveness plus the count-only tally. Never a key, an argument, or a caller."""
        listed = await mcp.list_tools()
        return JSONResponse({
            "ok": True,
            "service": "symlink-data-mcp",
            "version": VERSION,
            "upstream": config.UPSTREAM,
            "tools": [t.name for t in listed],
            "counts": counts.snapshot(),
            # Today's keyless trial: the caps and how much of them is spent. Counts
            # only — the addresses themselves are never held past the in-memory
            # counter and never written out (see app/trial.py).
            "trial": trial.snapshot(),
        })

    return mcp


mcp_server = build()

app = mcp_server.streamable_http_app(
    streamable_http_path="/mcp",
    stateless_http=STATELESS,
    json_response=JSON_RESPONSE,
    transport_security=SECURITY,
)
