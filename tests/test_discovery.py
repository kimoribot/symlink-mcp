"""The public discovery documents: server card, mcp.json, ai-catalog, robots.txt.

These routes are read by clients that have not connected and by people deciding
whether to, so the tests are mostly about not lying:

* the card is generated from server.json, the same manifest the official registry
  publishes, so a field cannot say one thing here and another there;
* the card validates against the official Server Card schema, vendored from
  modelcontextprotocol/ext-server-card at tests/fixtures/server-card.schema.json
  (fetched Dec 12 2026 — the tests stay offline, so re-vendor when the extension
  version-bumps);
* the protocol versions it advertises are the ones this server is measured to
  negotiate, re-measured here against the running app rather than trusted from a
  constant.
"""
from __future__ import annotations

import json
import pathlib
import re

import httpx
import jsonschema
import pytest

from app import counts, discovery

FIXTURES = pathlib.Path(__file__).parent / "fixtures"
SERVER_JSON = pathlib.Path(__file__).resolve().parent.parent / "server.json"

CARD_PATHS = list(discovery.CARD_PATHS)
RELEASED_PROTOCOL_VERSIONS = ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25", "2026-07-28"]


@pytest.fixture
async def disc(base_url):
    """A client for the local test server that refuses to carry a test to the internet.

    These documents are full of absolute https://mcp.symlink.online URLs, and it is
    easy to fetch one of them by accident — which would make a test pass or fail on
    the state of a production box. Paths only, so the suite stays offline and keeps
    testing this code rather than the deploy.
    """
    async def refuse_non_local(request: httpx.Request) -> None:
        assert request.url.host in ("127.0.0.1", "localhost"), \
            f"a discovery test tried to leave the machine: {request.url}"

    async with httpx.AsyncClient(base_url=base_url, timeout=30,
                                 event_hooks={"request": [refuse_non_local]}) as client:
        yield client


async def body(client: httpx.AsyncClient, path: str) -> dict:
    response = await client.get(path)
    assert response.status_code == 200, f"{path} -> {response.status_code}"
    return response.json()


# ---------- the routes answer ----------

async def test_every_discovery_route_answers_200_with_the_right_type(disc):
    for path in CARD_PATHS + ["/.well-known/mcp.json", "/.well-known/ai-catalog.json",
                              "/.well-known/glama.json"]:
        response = await disc.get(path)
        assert response.status_code == 200, path
        assert response.headers["content-type"].startswith("application/json"), \
            f"{path}: {response.headers['content-type']}"
        assert isinstance(response.json(), dict), path
    response = await disc.get("/robots.txt")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")


# A key is 32 hex characters. "Bearer" in prose is not a leak — these documents have
# to say "send it as a bearer token" and "Bearer {api_key}" — so what counts as a leak
# is a bearer followed by a long value that is not a `<placeholder>` or `{variable}`.
KEY_SHAPE = re.compile(r"\b[0-9a-f]{32}\b")
BEARER_WITH_A_VALUE = re.compile(r"bearer\s+(?![<{])[\w\-]{16,}", re.I)


async def test_no_route_needs_a_key_and_none_leaks_one(disc):
    """Public by design: no Authorization header is asked for, and nothing secret
    comes back. The one privacy promise the whole service makes is counts, not keys."""
    for path in CARD_PATHS + ["/.well-known/mcp.json", "/.well-known/ai-catalog.json",
                              "/.well-known/glama.json", "/robots.txt"]:
        response = await disc.get(path)
        assert response.status_code == 200, f"{path} demanded something: {response.status_code}"
        assert "www-authenticate" not in response.headers
        assert not KEY_SHAPE.search(response.text), f"{path} contains something shaped like a key"
        assert not BEARER_WITH_A_VALUE.search(response.text), \
            f"{path} spells out a bearer value instead of a placeholder"


async def test_both_card_paths_return_the_same_bytes(disc):
    """SEP-2127 reserves <streamable-http-url>/server-card; the clients in the Dec 12
    journal probed .well-known. Same document, so neither can go stale."""
    a, b = await disc.get(CARD_PATHS[0]), await disc.get(CARD_PATHS[1])
    assert a.status_code == b.status_code == 200
    assert a.content == b.content
    assert a.headers["etag"] == b.headers["etag"]


async def test_the_card_negotiates_its_media_type_and_caches(disc):
    """discovery.md: a client asks for application/mcp-server-card+json via Accept and
    the server echoes it in Content-Type; hosted cards MUST have CORS and SHOULD have
    Cache-Control plus an ETag that answers If-None-Match."""
    plain = await disc.get(CARD_PATHS[0])
    assert plain.headers["content-type"].startswith("application/json")
    assert plain.headers["access-control-allow-origin"] == "*"
    assert plain.headers["cache-control"] == "public, max-age=3600"
    etag = plain.headers["etag"]
    assert etag.startswith('"') and etag.endswith('"')

    spec = await disc.get(CARD_PATHS[0], headers={"Accept": discovery.SERVER_CARD_MEDIA})
    assert spec.status_code == 200
    assert spec.headers["content-type"].startswith(discovery.SERVER_CARD_MEDIA)
    assert spec.json() == plain.json()

    again = await disc.get(CARD_PATHS[0], headers={"If-None-Match": etag})
    assert again.status_code == 304
    assert again.content == b""

    catalog = await disc.get("/.well-known/ai-catalog.json",
                             headers={"Accept": discovery.AI_CATALOG_MEDIA})
    assert catalog.headers["content-type"].startswith(discovery.AI_CATALOG_MEDIA)


async def test_a_weak_etag_from_a_cdn_still_answers_304(disc):
    """RFC 9110 lets If-None-Match match weakly, and production needs it: Cloudflare
    rewrites `"abc"` to `W/"abc"` on the way out (measured on mcp.symlink.online,
    Dec 12 2026), so a client faithfully sending back the validator it was given hit
    a full 200 every time against an exact string compare."""
    strong = (await disc.get(CARD_PATHS[0])).headers["etag"]
    for sent in (strong, f"W/{strong}", f'W/{strong}, "something-else"', "*"):
        response = await disc.get(CARD_PATHS[0], headers={"If-None-Match": sent})
        assert response.status_code == 304, f"If-None-Match: {sent} -> {response.status_code}"
    for sent in ('"stale"', "W/\"stale\"", ""):
        response = await disc.get(CARD_PATHS[0], headers={"If-None-Match": sent})
        assert response.status_code == 200, f"{sent!r} should not match"


async def test_discovery_routes_touch_no_counters(disc):
    """The brief says the tally is not to be disturbed: reading a card is not a call."""
    counts.reset()
    for path in CARD_PATHS + ["/.well-known/mcp.json", "/.well-known/ai-catalog.json",
                              "/.well-known/glama.json", "/robots.txt"]:
        await disc.get(path)
    assert counts.snapshot() == {}, counts.snapshot()


# ---------- the drift test the brief asks for ----------

async def test_the_card_matches_the_registry_manifest(disc):
    """server.json is the single source. The registry publishes that same file as
    io.github.kimoribot/symlink-data, so if this holds, the card, the registry listing
    and this server cannot disagree — there is one copy of each value."""
    manifest = json.loads(SERVER_JSON.read_text(encoding="utf-8"))
    card = await body(disc, CARD_PATHS[0])

    assert card["name"] == manifest["name"]
    assert card["description"] == manifest["description"]
    assert card["version"] == manifest["version"]
    assert card["title"] == manifest["title"]
    assert card["websiteUrl"] == manifest["websiteUrl"]
    assert card["$schema"] == discovery.SERVER_CARD_SCHEMA

    remote, manifest_remote = card["remotes"][0], manifest["remotes"][0]
    assert remote["url"] == manifest_remote["url"]
    assert remote["type"] == manifest_remote["type"]

    # And the other documents, from the same file.
    config = (await body(disc, "/.well-known/mcp.json"))["mcpServers"]
    assert list(config) == [manifest["name"].rsplit("/", 1)[-1]]
    assert config[manifest["name"].rsplit("/", 1)[-1]] == {
        "type": manifest_remote["type"], "url": manifest_remote["url"]}

    catalog = await body(disc, "/.well-known/ai-catalog.json")
    assert catalog["entries"][0]["url"] == discovery.server_card_url()
    assert catalog["entries"][0]["url"].startswith(
        discovery._origin(manifest_remote["url"]))


async def test_the_manifest_ships_with_the_app():
    """The card is generated at request time, so the deployed tree needs server.json.
    deploy.sh rsyncs app/ and deploy/ only — if that ever stops including the manifest
    the routes would answer 503 in production while every test here still passed."""
    assert discovery.manifest() == json.loads(SERVER_JSON.read_text(encoding="utf-8"))
    deploy = (pathlib.Path(__file__).resolve().parent.parent / "deploy" / "deploy.sh")
    assert "server.json" in deploy.read_text(encoding="utf-8"), \
        "deploy.sh must rsync server.json or the discovery routes 503 in production"


def test_the_server_reports_the_manifest_identity():
    """One identity, one source. The registry listing, the card, initialize and
    /healthz all report name+version; when main.py kept its own constants, a bump
    that edited only server.json left /mcp advertising the old number (Dec 12 2026,
    1.0.1 on the registry vs 1.0.0 from initialize). main derives its pair from the
    manifest now; this test fails if a hardcoded constant ever comes back."""
    from app import main
    m = discovery.manifest()
    assert main.NAME == m["name"]
    assert main.VERSION == m["version"]


# ---------- schema conformance ----------

async def test_the_card_validates_against_the_official_schema(disc):
    schema = json.loads((FIXTURES / "server-card.schema.json").read_text(encoding="utf-8"))
    card = await body(disc, CARD_PATHS[0])
    jsonschema.validate(card, schema)  # raises on any violation
    required = schema["$defs"]["ServerCard"]["required"]
    assert set(required) <= set(card), f"card is missing {set(required) - set(card)}"


async def test_the_card_advertises_only_versions_the_server_actually_negotiates(disc, base_url):
    """Not a constant: measured. Send initialize at every released protocol version and
    keep the ones the server answers with itself. 2026-07-28 comes back as 2025-11-25,
    which is a decline, and a card that claimed it would be the over-claim the spec
    warns about — clients are told to trust the live connection over the card."""
    negotiated = []
    for version in RELEASED_PROTOCOL_VERSIONS:
        response = await disc.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                  "params": {"protocolVersion": version, "capabilities": {},
                             "clientInfo": {"name": "pytest", "version": "0"}}},
            headers={"Content-Type": "application/json",
                     "Accept": "application/json, text/event-stream",
                     "Host": "mcp.symlink.online"},
        )
        assert response.status_code == 200, version
        payload = response.json()["result"]
        if payload.get("protocolVersion") == version:
            negotiated.append(version)

    card = await body(disc, CARD_PATHS[0])
    advertised = card["remotes"][0]["supportedProtocolVersions"]
    assert advertised == negotiated, \
        f"card says {advertised}, the endpoint actually negotiates {negotiated}"
    assert negotiated, "the server negotiated no protocol version at all"


async def test_the_card_does_not_list_tools():
    """SEP-2127 excludes primitives on purpose: a static tool list drifts from what a
    server actually serves, and clients are told not to trust one for anything."""
    card = discovery.server_card()
    assert not {"tools", "resources", "prompts", "capabilities"} & set(card), card.keys()


# ---------- what a client or a human reads ----------

async def test_the_card_names_the_exact_endpoint_and_the_key_form(disc):
    card = await body(disc, CARD_PATHS[0])
    text = json.dumps(card)
    assert "https://mcp.symlink.online/mcp" in text
    assert "https://symlink.online/api#keyform" in text
    remote = card["remotes"][0]
    assert remote["url"] == "https://mcp.symlink.online/mcp"
    assert remote["type"] == "streamable-http"
    # The auth story has to be machine-readable, not only prose: a client that prompts
    # for a header needs to know its name, that it is a secret, and how it is shaped.
    header = remote["headers"][0]
    assert header["name"] == "Authorization"
    assert header["isSecret"] is True
    assert header["value"] == "Bearer {api_key}"
    assert header["variables"]["api_key"]["isRequired"] is True


async def test_the_pricing_strings_are_the_real_prices(disc):
    """$5 and $49 are what https://symlink.online/api charges (checked Dec 12 2026).
    A card that under- or over-states a price is worse than one that says nothing."""
    text = json.dumps(await body(disc, CARD_PATHS[0]))
    assert '"$5 a month"' in text and '"$49 a month"' in text
    assert "https://symlink.online/api#pricing" in text
    note = (await body(disc, "/.well-known/mcp.json"))["note"]
    assert "$5 a month" in note and "$49 a month" in note


async def test_the_copy_says_who_built_this():
    """Honest copy, per the brief: Symlink builds with AI, and nothing here may imply
    a human hand. So the disclosure is present, and the words that would fake a person
    are not."""
    blob = json.dumps({
        "card": discovery.server_card(),
        "mcp": discovery.mcp_json(),
        "catalog": discovery.ai_catalog(),
    })
    assert discovery.BUILT_WITH in blob
    for claim in ("handcrafted", "hand-crafted", "hand-made", "handmade",
                  "written by hand", "our team wrote", "personally"):
        assert claim not in blob.lower(), claim


async def test_the_discovery_documents_name_the_self_serve_path(disc):
    """A client that has not connected yet reads these before it tries anything, so
    this is where it learns a key is needed AND that it can get one without a browser.
    The card may not list tools (SEP-2127), so the tool is named in the auth prose —
    which is exactly where a client looks when it is missing a key."""
    card = await body(disc, CARD_PATHS[0])
    remote = card["remotes"][0]
    auth = card["_meta"][card["name"]]["authentication"]
    places = {
        "header description": remote["headers"][0]["description"],
        "api_key variable": remote["headers"][0]["variables"]["api_key"]["description"],
        "authentication.selfServe": auth["selfServe"],
        "mcp.json note": (await body(disc, "/.well-known/mcp.json"))["note"],
    }
    for where, text in places.items():
        assert "request_api_key" in text, f"{where} does not name the tool: {text}"
        assert "100 requests a day" in text, f"{where} drops the free tier: {text}"
    # And the price copy is still the real price next to it, not dropped for space.
    assert "$5 a month" in places["api_key variable"]
    assert auth["keyForm"] == discovery.KEY_FORM


async def test_mcp_json_is_the_shape_clients_probe_for(disc):
    payload = await body(disc, "/.well-known/mcp.json")
    assert payload["mcpServers"]["symlink-data"] == {
        "type": "streamable-http",
        "url": "https://mcp.symlink.online/mcp",
    }
    assert "key" in payload["note"].lower()


async def test_the_ai_catalog_entry_points_at_a_card_that_exists(disc):
    """An entry that 404s is worse than no catalog: it advertises a server that looks
    broken. The URL it gives must be one this app actually serves."""
    catalog = await body(disc, "/.well-known/ai-catalog.json")
    assert catalog["specVersion"] == discovery.AI_CATALOG_SPEC_VERSION
    entry = catalog["entries"][0]
    assert entry["type"] == discovery.SERVER_CARD_MEDIA
    assert entry["identifier"].startswith("urn:air:symlink.online:")
    # Fetched as a path against the local server — the absolute URL is the public
    # host, and a test must not depend on what production is answering today.
    assert entry["url"].startswith("https://mcp.symlink.online"), entry["url"]
    path = "/" + entry["url"].split("://", 1)[1].split("/", 1)[1]
    assert path in CARD_PATHS, f"catalog points at {path}, which this app does not serve"
    served = await disc.get(path)
    assert served.status_code == 200
    assert served.json() == (await body(disc, CARD_PATHS[0]))


async def test_robots_txt_is_permissive(disc):
    response = await disc.get("/robots.txt")
    assert response.status_code == 200
    assert response.text == "User-agent: *\nAllow: /\n"


async def test_glama_json_satisfies_their_schema(disc):
    """Pinned against the schema Glama actually serves at
    https://glama.ai/mcp/schemas/connector.json (fetched Dec 13 2026): type object,
    anyOf claim/maintainers, maintainers items require an email-format string.
    Their crawler probed this path on Dec 13; if the schema ever changes shape,
    this test is where we notice."""
    response = await disc.get("/.well-known/glama.json")
    assert response.status_code == 200
    doc = response.json()
    assert doc["$schema"] == "https://glama.ai/mcp/schemas/connector.json"
    maintainers = doc["maintainers"]
    assert isinstance(maintainers, list) and maintainers
    for m in maintainers:
        assert set(m) == {"email"}
        local, _, domain = m["email"].partition("@")
        assert local and "." in domain and " " not in m["email"]
    # No claim token: we have no Glama account (signup is behind a bot wall), and
    # the legacy maintainers form is what the schema accepts without one.
    assert "claim" not in doc


# ---------- failure shape ----------

async def test_a_missing_manifest_503s_the_card_without_touching_mcp(disc, monkeypatch):
    """The blast radius rule: a discovery file must never be able to take the MCP
    server down. If server.json is absent on the box, these routes say so and /mcp
    keeps answering."""
    monkeypatch.setattr(discovery, "_MANIFEST", None)
    monkeypatch.setattr(discovery, "_MANIFEST_ERROR", "FileNotFoundError: server.json")

    for path in CARD_PATHS + ["/.well-known/mcp.json", "/.well-known/ai-catalog.json"]:
        response = await disc.get(path)
        assert response.status_code == 503, f"{path} -> {response.status_code}"
        assert "manifest" in response.json()["error"]

    # /mcp does not read the manifest at all, so it must be untouched by its absence.
    response = await disc.post(
        "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"Content-Type": "application/json",
                 "Accept": "application/json, text/event-stream",
                 "Host": "mcp.symlink.online"})
    assert response.status_code == 200
    # Pinned to deploy.sh's own number rather than a second literal, so the count the
    # deploy refuses to finish without and the count this test demands are one fact.
    deploy = (pathlib.Path(__file__).resolve().parent.parent / "deploy" / "deploy.sh")
    expected = int(re.search(r"^EXPECTED_TOOLS=(\d+)", deploy.read_text(encoding="utf-8"),
                             re.M).group(1))
    assert len(response.json()["result"]["tools"]) == expected
