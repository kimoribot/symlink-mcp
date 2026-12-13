"""Public discovery documents, so a client can find this server before it connects.

Six unauthenticated GET routes, five of them derived from `server.json`:

    /.well-known/mcp/server-card.json   the MCP Server Card (SEP-2127, Final)
    /mcp/server-card                    the same card at the location SEP-2127 reserves
    /.well-known/mcp.json               the client-config shape clients probe for
    /.well-known/ai-catalog.json        AI Catalog v0.9 entry pointing at the card
    /.well-known/glama.json             Glama connector ownership (their schema)
    /robots.txt                         permissive; this is an API host, not a site

Why server.json is the only thing written down here. The same manifest is what
registry.modelcontextprotocol.io publishes as io.github.kimoribot/symlink-data
(verified against the live registry, Dec 12 2026), so generating the card from it
means the card, the catalog and the registry listing cannot disagree — there is
one copy, not three to keep in step. tests/test_discovery.py pins that.

What the specs actually say, since guessing here would produce a file clients
silently ignore:

* The card's wire format is the Server Card extension's schema, not the registry's
  server.schema.json. Required: $schema, name, description, version. Optional:
  title, websiteUrl, remotes, icons, repository, _meta. Extra keys are not
  forbidden, but anything without a schema home goes in namespaced _meta — which
  is where pricing lives, because the schema has no pricing field and deliberately
  no auth field beyond a remote's `headers`.
* Cards exclude tools, resources and prompts on purpose (SEP-2127 Rationale): a
  static list would drift from what the server actually serves. The tool surface
  stays runtime-only, via tools/list.
* SEP-2127 reserves `<streamable-http-url>/server-card` and explicitly rejects
  `.well-known` as the recommended home. Both are served anyway: clients in the
  wild (and the ones in the Dec 12 journal) probe the .well-known path, and the
  reserved path costs one extra line.
* Media types. The card's is `application/mcp-server-card+json`, the catalog's is
  `application/ai-catalog+json`, and the spec's interaction model is that a client
  asks for the type it wants via Accept and the server echoes it back in
  Content-Type. So that is what happens, with plain `application/json` as the
  default for everything that does not ask — curl, a browser, a health check.
* CORS and caching are in the spec as MUST/SHOULD for hosted cards, so they are
  here: wide-open CORS (the documents are public by design), Cache-Control, and an
  ETag that answers If-None-Match with a 304.

Nothing here touches /mcp, the counters, or key issuance, and a broken manifest
takes down these routes only — see _manifest().
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response

# The card schema URI the extension's schema requires verbatim; its pattern rejects
# anything else, including the date-versioned form the registry manifest uses.
SERVER_CARD_SCHEMA = "https://static.modelcontextprotocol.io/schemas/v1/server-card.schema.json"
SERVER_CARD_MEDIA = "application/mcp-server-card+json"
AI_CATALOG_MEDIA = "application/ai-catalog+json"
# AI Catalog v0.9 (release candidate for v1.0) — Producers MUST set specVersion to
# the version they implement, and v0.9 is what the published spec says to send.
AI_CATALOG_SPEC_VERSION = "0.9"
AI_CATALOG_KIND = "mcp"

# Where a caller gets a key, and what the tiers cost. Verified against
# https://symlink.online/api on Dec 12 2026, where the page says exactly this:
# Free $0 (100/day, 60/min), Plus $5 a month (10,000/day, 600/min), Business $49 a
# month (500,000/day, 6,000/min). Enterprise is a conversation, so it is not here.
KEY_FORM = "https://symlink.online/api#keyform"
PRICING_URL = "https://symlink.online/api#pricing"
BUILT_WITH = "Symlink builds with AI."

# The in-session way to get a key, in one sentence, repeated in every document a
# client reads before it calls something. What it replaces is the failure this server
# had for its first day: a client connected fine, called a tool, and was told to fill
# a web form — which an agent cannot do, so the call died there.
#
# The card cannot list tools (SEP-2127 excludes primitives on purpose, and
# test_the_card_does_not_list_tools holds that line), so the tool is named in the
# authentication prose instead. That is not a compromise: the auth block is precisely
# where a client looks when a key is missing.
SELF_SERVE = ("Call the request_api_key tool with an email and a one-line purpose and it "
              "returns a working key in the result — free, instant, no card, no signup, "
              "100 requests a day.")
# The keyless trial, next to the key requirement wherever a client reads it before its
# first call. Same reason as SELF_SERVE: "you need a key" is where a client gives up,
# and this is the sentence that says it can see real data first. The list is the store's
# keyless demo set as checked Dec 13 2026; app/trial.py is the code that enforces it.
TRIAL = ("No key yet? Six cheap tools — zip_lookup, zip_search, holidays, fx_rates, "
         "fx_convert, weather_forecast — answer keyless for the first 5 calls a day "
         "per address.")
PRICING_TIERS = [
    {"name": "Free", "price": "$0", "limits": "100 requests a day, 60 a minute"},
    {"name": "Plus", "price": "$5 a month", "limits": "10,000 requests a day, 600 a minute"},
    {"name": "Business", "price": "$49 a month", "limits": "500,000 requests a day, 6,000 a minute"},
]

# Protocol revisions this endpoint actually negotiates, measured on Dec 12 2026 by
# sending initialize at each released version: 2024-11-05, 2025-03-26, 2025-06-18
# and 2025-11-25 come back as themselves; 2026-07-28 comes back as 2025-11-25, which
# is the server declining it. Listing a version the endpoint would downgrade is
# exactly the over-claim discovery.md warns about, so it stays out — and
# test_the_card_advertises_only_versions_the_server_actually_negotiates re-measures
# this against the running app on every test run.
SUPPORTED_PROTOCOL_VERSIONS = ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"]

ROBOTS_TXT = "User-agent: *\nAllow: /\n"

# Glama connector ownership. Glama's crawler probed this exact path on
# mcp.symlink.online at 04:59 UTC on Dec 13 2026 (journal). Their schema
# (https://glama.ai/mcp/schemas/connector.json, fetched Dec 13) accepts either a
# `claim` token — which requires a Glama account, and their signup is behind a bot
# wall we do not pass — or the legacy `maintainers` email list, which needs no
# account at all. The email is the brand support mailbox, already public on
# symlink.online/contact; this declares who runs the domain, nothing more.
GLAMA_SCHEMA_URL = "https://glama.ai/mcp/schemas/connector.json"
GLAMA_MAINTAINER_EMAIL = "kephosre@proton.me"

# The registry manifest lives at the repo root, next to app/. deploy.sh ships it
# beside the app; SYMLINK_SERVER_JSON overrides the path for anything else.
MANIFEST_PATH = Path(
    os.environ.get("SYMLINK_SERVER_JSON")
    or Path(__file__).resolve().parent.parent / "server.json"
)

# Spec-mandated CORS for hosted cards: the documents are public and read-only, so
# there is nothing for a browser origin check to protect.
_CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET",
    "Access-Control-Allow-Headers": "Content-Type, If-None-Match",
    "Access-Control-Expose-Headers": "ETag",
}
_CACHE = {"Cache-Control": "public, max-age=3600"}


class ManifestError(RuntimeError):
    """server.json is missing or unreadable, so there is nothing to build from."""


def _load() -> dict[str, Any]:
    raw = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ManifestError(f"{MANIFEST_PATH} is not a JSON object")
    missing = [k for k in ("name", "description", "version") if not raw.get(k)]
    if missing:
        raise ManifestError(f"{MANIFEST_PATH} is missing required field(s): {', '.join(missing)}")
    if not raw.get("remotes"):
        raise ManifestError(f"{MANIFEST_PATH} declares no remotes, so the card would have no URL")
    return raw


# Read once at import. A deploy that forgets to ship server.json must not be able to
# take /mcp down with it, so the failure is captured here rather than raised: the
# routes answer 503 and the MCP server keeps serving. tests/test_discovery.py
# asserts this load succeeded, so a missing manifest still fails the suite loudly.
try:
    _MANIFEST: dict[str, Any] | None = _load()
    _MANIFEST_ERROR: str | None = None
except Exception as exc:  # noqa: BLE001 - any failure is the same 503, never a crash
    _MANIFEST = None
    _MANIFEST_ERROR = f"{type(exc).__name__}: {exc}"


def manifest() -> dict[str, Any]:
    """The parsed registry manifest. Raises if it could not be loaded at import."""
    if _MANIFEST is None:
        raise ManifestError(_MANIFEST_ERROR or "server.json could not be loaded")
    return _MANIFEST


def _remote() -> dict[str, Any]:
    """The first remote in the manifest — the one clients should connect to."""
    return manifest()["remotes"][0]


def _origin(url: str) -> str:
    """scheme://host[:port] of a URL, so the catalog's card URL is the same origin
    as the endpoint it describes rather than a second thing to keep correct."""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, "", "", ""))


def server_card() -> dict[str, Any]:
    """The Server Card, built from the registry manifest.

    Field names follow the extension schema, which is why this says `websiteUrl`
    and not the `website_url` a first guess would produce.
    """
    entry = manifest()
    remote = _remote()
    card: dict[str, Any] = {
        "$schema": SERVER_CARD_SCHEMA,
        "name": entry["name"],
        "title": entry.get("title") or entry["name"],
        "description": entry["description"],
        "version": entry["version"],
    }
    if entry.get("websiteUrl"):
        card["websiteUrl"] = entry["websiteUrl"]

    card["remotes"] = [{
        "type": remote["type"],
        "url": remote["url"],
        "supportedProtocolVersions": list(SUPPORTED_PROTOCOL_VERSIONS),
        # The schema has no auth field; a remote's `headers` is where it says what a
        # client must send. isRequired is false because it is true: connecting and
        # tools/list work keyless, and only tools/call needs a key. The description
        # is where a client's human reads that, so it says it plainly.
        "headers": [{
            "name": "Authorization",
            "description": (
                "A Symlink Data API key as a bearer token. Not needed to connect or to "
                "list tools; every tool call needs one. You can pass it as the api_key "
                f"argument on any tool instead. {TRIAL} Don't have one? {SELF_SERVE} The "
                f"web form issues the same key at {KEY_FORM}."
            ),
            "isRequired": False,
            "isSecret": True,
            "value": "Bearer {api_key}",
            "variables": {
                "api_key": {
                    "description": (
                        "Your Symlink Data API key. No key yet? " + SELF_SERVE
                        + f" Otherwise free and instant at {KEY_FORM} (100 requests a "
                        f"day, no card). Plus is $5 a month, Business is $49 a month at "
                        f"{PRICING_URL}."
                    ),
                    "isRequired": True,
                    "isSecret": True,
                    "format": "string",
                },
            },
        }],
    }]

    # Pricing and the AI disclosure have no field in the schema, so they go in
    # namespaced _meta rather than invented top-level keys.
    card["_meta"] = {
        entry["name"]: {
            "authentication": {
                "required": ("Every tool call, except six cheap tools that answer "
                             "keyless for the first 5 calls a day per address. Connecting "
                             "and tools/list do not need a key."),
                "how": ("Pass it as the api_key argument on any tool, or send "
                        "Authorization: Bearer <key> on the connection if your client "
                        "can set headers."),
                "keyForm": KEY_FORM,
                # The card's own answer for a client that has no key and no browser:
                # there is a tool for it, and it works from inside the session.
                "selfServe": SELF_SERVE,
                "freeTier": "Free: $0, 100 requests a day, 60 a minute. No card, instant.",
            },
            "pricing": {"currency": "USD", "billing": "monthly",
                        "url": PRICING_URL, "tiers": PRICING_TIERS},
            "builtWith": BUILT_WITH,
        },
    }
    return card


def server_card_url() -> str:
    return f"{_origin(_remote()['url'])}/.well-known/mcp/server-card.json"


def mcp_json() -> dict[str, Any]:
    """The client-config shape — what you paste into a client's mcp.json.

    `note` is not part of any spec; it is here because this is the document a human
    opens, and a key requirement they only learn on the first failed call is a bad
    experience. Clients that validate strictly against a fixed schema ignore it.
    """
    remote = _remote()
    name = manifest()["name"].rsplit("/", 1)[-1]
    return {
        "mcpServers": {
            name: {"type": remote["type"], "url": remote["url"]},
        },
        "note": (
            # mcp.json is the document a human pastes and a client reads before it
            # connects, so the self-serve path goes here too rather than only in the
            # card: whoever is setting this up should learn about it before the first
            # call fails, not after.
            "Every tool call needs a Symlink Data API key. No key yet? " + SELF_SERVE
            + f" The web form issues the same key at {KEY_FORM}. {TRIAL} Pass it as the api_key "
            'argument on any tool, or add "headers": {"Authorization": "Bearer <your '
            'key>"} to the server entry if your client supports headers. Plus is $5 a '
            f"month, Business is $49 a month at {PRICING_URL}. {BUILT_WITH}"
        ),
    }


def ai_catalog() -> dict[str, Any]:
    """AI Catalog v0.9 entry pointing at the card.

    The catalog's job is to say where a card is; it deliberately does not repeat
    title/description/version, so there is nothing here to drift.
    """
    entry = manifest()
    # urn:air:{publisher}:{name}[:{kind}] per AI Catalog v0.9, where {publisher} is
    # the organization's domain — symlink.online, not the mcp. subdomain the endpoint
    # happens to live on.
    publisher = urlsplit(entry.get("websiteUrl") or _remote()["url"]).hostname or "symlink.online"
    short_name = entry["name"].rsplit("/", 1)[-1]
    return {
        "specVersion": AI_CATALOG_SPEC_VERSION,
        "entries": [{
            "identifier": f"urn:air:{publisher}:{short_name}:{AI_CATALOG_KIND}",
            "displayName": entry.get("title") or entry["name"],
            "type": SERVER_CARD_MEDIA,
            "url": server_card_url(),
        }],
    }


def glama_json() -> dict[str, Any]:
    """Glama connector ownership document.

    Deliberately NOT derived from server.json: this one file's shape is Glama's own
    schema, and its only content is a public contact. Nothing here can drift from
    the registry listing because nothing here describes the server.
    """
    return {
        "$schema": GLAMA_SCHEMA_URL,
        "maintainers": [{"email": GLAMA_MAINTAINER_EMAIL}],
    }


def _etag_matches(header: str | None, etag: str) -> bool:
    """Weak comparison, per RFC 9110 §8.8.3: If-None-Match matches whether or not
    either side is weak. This matters in production, not just in theory — Cloudflare
    rewrites `"abc"` to `W/"abc"` on the way out, so a client that faithfully sends
    the validator back fails an exact string compare and eats a full 200 forever.
    Measured through mcp.symlink.online on Dec 12 2026."""
    if not header:
        return False
    if header.strip() == "*":
        return True

    def strip_weak(value: str) -> str:
        value = value.strip()
        return value[2:] if value[:2].upper() == "W/" else value

    wanted = strip_weak(etag)
    return any(strip_weak(part) == wanted for part in header.split(","))


def _render(payload: dict[str, Any], request: Request, media: str) -> Response:
    """Serialize once, so the ETag is a hash of the exact bytes being sent."""
    body = json.dumps(payload, indent=2, ensure_ascii=False)
    etag = f'"{hashlib.sha256(body.encode("utf-8")).hexdigest()[:32]}"'
    headers = {**_CORS, **_CACHE, "ETag": etag}
    if _etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)
    # Starlette only appends a charset to a few known types; these documents are
    # written with ensure_ascii=False, so say utf-8 for the rest.
    if "charset" not in media and not media.startswith(("application/json", "text/")):
        media += "; charset=utf-8"
    return Response(content=body, media_type=media, headers=headers)


def _negotiate(request: Request, spec_media: str) -> str:
    """The spec's media type when the client asks for it, plain JSON otherwise."""
    accept = request.headers.get("accept", "")
    return spec_media if spec_media in accept else "application/json"


def _unavailable(request: Request) -> Response:  # noqa: ARG001
    return Response(
        content=json.dumps({"error": "server manifest unavailable", "detail": _MANIFEST_ERROR}),
        status_code=503, media_type="application/json", headers=dict(_CORS),
    )


async def server_card_route(request: Request) -> Response:
    if _MANIFEST is None:
        return _unavailable(request)
    return _render(server_card(), request, _negotiate(request, SERVER_CARD_MEDIA))


async def mcp_json_route(request: Request) -> Response:
    if _MANIFEST is None:
        return _unavailable(request)
    return _render(mcp_json(), request, "application/json")


async def ai_catalog_route(request: Request) -> Response:
    if _MANIFEST is None:
        return _unavailable(request)
    return _render(ai_catalog(), request, _negotiate(request, AI_CATALOG_MEDIA))


async def robots_route(request: Request) -> Response:  # noqa: ARG001
    return PlainTextResponse(ROBOTS_TXT, headers=dict(_CACHE))


async def glama_route(request: Request) -> Response:
    return _render(glama_json(), request, "application/json")


CARD_PATHS = ("/.well-known/mcp/server-card.json", "/mcp/server-card")


def register(mcp) -> None:
    """Attach the discovery routes. Same mechanism as the /healthz route in main.py."""
    for path in CARD_PATHS:
        mcp.custom_route(path, methods=["GET"])(server_card_route)
    mcp.custom_route("/.well-known/mcp.json", methods=["GET"])(mcp_json_route)
    mcp.custom_route("/.well-known/ai-catalog.json", methods=["GET"])(ai_catalog_route)
    mcp.custom_route("/.well-known/glama.json", methods=["GET"])(glama_route)
    mcp.custom_route("/robots.txt", methods=["GET"])(robots_route)
