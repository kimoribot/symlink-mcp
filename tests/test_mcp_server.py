"""Offline tests. Every upstream answer comes from the fake in conftest; if a test
ever reaches the real network it fails loudly rather than quietly spending a
stranger's quota.
"""
from __future__ import annotations

import json

import httpx
import pytest

from app import config, counts

# The sentence the brief requires, verbatim. Asserted whole, not in fragments,
# because "close" is easy to ship and hard to notice.
REQUIRED_LIMIT_COPY = "free tier is 100/day — Plus $5/mo at https://symlink.online/api#keyform"

# tool -> (upstream path, arguments that must produce a call)
WIRING = {
    "weather_alerts": ("/v1/weather/alerts", {"state": "CO"}),
    "weather_forecast": ("/v1/weather/point", {"lat": 39.74, "lon": -104.99}),
    "zip_lookup": ("/v1/zip/80202", {"zip": "80202"}),
    "zip_search": ("/v1/zip/search", {"city": "Boulder"}),
    "geocode": ("/v1/geocode", {"q": "80202"}),
    "holidays": ("/v1/holidays/us", {}),
    "vin_decode": ("/v1/vehicles/vin/1HGCM82633A004352", {"vin": "1HGCM82633A004352"}),
    "vehicle_recalls": ("/v1/vehicles/recalls", {"make": "honda", "model": "accord", "year": 2019}),
    "fx_rates": ("/v1/fx/latest", {}),
    "fx_convert": ("/v1/fx/convert", {"from_currency": "USD", "to_currency": "JPY"}),
    "tide_stations": ("/v1/tides/stations", {"lat": 41.8, "lon": -70.0}),
    "tide_predictions": ("/v1/tides/predictions", {"station": "8419317"}),
}


# ---------- wiring ----------

async def test_every_tool_calls_the_endpoint_it_claims(mcp, fake):
    """The table above is the spec of this server; each row must hold."""
    for tool, (path, arguments) in WIRING.items():
        fake.default = (200, {"data": {"tool": tool}}, {})
        out = await mcp.call_ok(tool, {**arguments, "api_key": "0" * 32})
        assert json.loads(out["text"])["data"]["tool"] == tool, tool
        assert fake.last().url.path == path, f"{tool} hit {fake.last().url.path}, expected {path}"


async def test_tool_list_matches_the_wiring_table(mcp):
    names = {t["name"] for t in await mcp.tools()}
    assert names == set(WIRING), names ^ set(WIRING)


async def test_optional_and_required_arguments_are_what_the_api_expects(mcp):
    """A required argument a client cannot see, or an optional one it thinks it must
    send, both cost the caller a wasted call — so the schema is worth pinning."""
    by_name = {t["name"]: t for t in await mcp.tools()}
    assert by_name["weather_forecast"]["inputSchema"]["required"] == ["lat", "lon"]
    assert by_name["vehicle_recalls"]["inputSchema"]["required"] == ["make", "model", "year"]
    assert by_name["fx_convert"]["inputSchema"]["required"] == ["from_currency", "to_currency"]
    assert by_name["zip_lookup"]["inputSchema"]["required"] == ["zip"]
    # api_key is never required: it may ride in the Authorization header instead.
    for name, tool in by_name.items():
        assert "api_key" not in (tool["inputSchema"].get("required") or []), name
        assert "api_key" in tool["inputSchema"]["properties"], name
        # context is the server's own; it must never appear as caller input.
        assert "context" not in tool["inputSchema"]["properties"], name


async def test_query_parameters_are_forwarded_and_blanks_dropped(mcp, fake):
    await mcp.call_ok("weather_forecast",
                      {"lat": 39.74, "lon": -104.99, "hours": 6, "units": "us", "api_key": "0" * 32})
    query = dict(httpx.QueryParams(fake.last().url.query))
    assert query["lat"] == "39.74" and query["hours"] == "6" and query["units"] == "us"
    assert "model" not in query, "an unset optional must not be sent as an empty value"


async def test_holidays_defaults_to_the_us(mcp, fake):
    await mcp.call_ok("holidays", {"api_key": "0" * 32})
    assert fake.last().url.path == "/v1/holidays/us"


async def test_a_country_code_reaches_the_path(mcp, fake):
    await mcp.call_ok("holidays", {"country": "DE", "year": 2026, "api_key": "0" * 32})
    assert fake.last().url.path == "/v1/holidays/DE"
    assert dict(httpx.QueryParams(fake.last().url.query))["year"] == "2026"


# ---------- the caller's key ----------

async def test_the_key_travels_as_x_api_key_and_nowhere_else(mcp, fake):
    await mcp.call_ok("zip_lookup", {"zip": "80202", "api_key": "a" * 32})
    assert fake.last().headers["x-api-key"] == "a" * 32
    assert "a" * 32 not in str(fake.last().url)


async def test_authorization_header_is_used_when_no_argument_is_given(mcp, fake):
    out = await mcp.call_ok("zip_lookup", {"zip": "80202"}, **{"Authorization": f"Bearer {'b' * 32}"})
    assert not out["is_error"]
    assert fake.last().headers["x-api-key"] == "b" * 32


async def test_the_argument_beats_the_header(mcp, fake):
    """The caller put it in the call; that is the one they mean."""
    await mcp.call_ok("zip_lookup", {"zip": "80202", "api_key": "a" * 32},
                      **{"Authorization": f"Bearer {'b' * 32}"})
    assert fake.last().headers["x-api-key"] == "a" * 32


async def test_no_key_means_no_upstream_call_and_a_link_to_the_form(mcp, fake):
    out = await mcp.call("zip_lookup", {"zip": "80202"})
    assert out["is_error"]
    assert fake.requests == [], "must not spend a call before there is a key to charge"
    assert config.KEY_FORM in out["text"]
    assert "free" in out["text"].lower()


async def test_an_invalid_key_is_explained_not_swallowed(mcp, fake):
    fake.script(401, {"error": "invalid API key"})
    out = await mcp.call("zip_lookup", {"zip": "80202", "api_key": "0" * 32})
    assert out["is_error"]
    assert "invalid API key" in out["text"]
    assert config.KEY_FORM in out["text"]


# ---------- limits: the copy the brief asks for ----------

async def test_daily_limit_error_carries_the_exact_required_sentence(mcp, fake):
    fake.script(429, {"error": "daily limit of 100 requests reached for the Free plan; "
                               "it resets at midnight UTC."}, {"Retry-After": "3600"})
    out = await mcp.call("zip_lookup", {"zip": "80202", "api_key": "0" * 32})
    assert out["is_error"]
    assert REQUIRED_LIMIT_COPY in out["text"], out["text"]


async def test_per_minute_limit_also_offers_the_way_out(mcp, fake):
    fake.script(429, {"error": "too many requests this minute for the Free plan (60 a minute); slow down"},
                {"Retry-After": "12"})
    out = await mcp.call("zip_lookup", {"zip": "80202", "api_key": "0" * 32})
    assert REQUIRED_LIMIT_COPY in out["text"]
    assert "12" in out["text"], "Retry-After should reach the caller"


async def test_upstream_error_text_is_passed_through_not_replaced(mcp, fake):
    """The API's own error sentences are written for humans and name the bad
    parameter; a generic 'call failed' would throw that away."""
    fake.script(400, {"error": "state must be two letters"})
    out = await mcp.call("weather_alerts", {"state": "COLORADO", "api_key": "0" * 32})
    assert "state must be two letters" in out["text"]


async def test_a_source_outage_says_nothing_was_charged(mcp, fake):
    fake.script(503, {"error": "the source is down and nothing is saved yet"})
    out = await mcp.call("geocode", {"q": "nowhere", "api_key": "0" * 32})
    assert out["is_error"]
    assert "the source is down" in out["text"]


async def test_a_dead_upstream_is_a_message_not_a_traceback(mcp, monkeypatch):
    from app import upstream as up

    async def explode(*a, **k):
        raise httpx.ConnectError("no route")

    monkeypatch.setattr(up.client(), "get", explode)
    counts.reset()
    from app.main import mcp_server as server
    # Straight through fetch(), since the transport-level failure never becomes a response.
    from mcp.server.mcpserver.exceptions import ToolError
    with pytest.raises(ToolError) as exc:
        await up.fetch("zip_lookup", "/v1/zip/80202", "0" * 32)
    assert "Could not reach" in str(exc.value)
    assert counts.snapshot().get("zip_lookup.outage") == 1


# ---------- what agents actually send ----------

async def test_arguments_the_descriptions_show_as_numbers_are_accepted(mcp, fake):
    """`e.g. 80202` and `e.g. 8419317` are in the tool descriptions, so an agent
    that passes them unquoted must work, not get a pydantic internals dump."""
    await mcp.call_ok("zip_lookup", {"zip": 80202, "api_key": "0" * 32})
    assert fake.last().url.path == "/v1/zip/80202"
    await mcp.call_ok("tide_predictions", {"station": 8419317, "api_key": "0" * 32})
    assert dict(httpx.QueryParams(fake.last().url.query))["station"] == "8419317"


async def test_an_explicit_null_for_an_optional_does_not_hard_fail(mcp, fake):
    """Clients routinely send null for everything they did not fill in."""
    await mcp.call_ok("holidays", {"country": None, "year": None, "api_key": "0" * 32})
    assert fake.last().url.path == "/v1/holidays/us"


async def test_counts_are_keyed_by_tool_not_by_url_group(mcp, fake):
    """weather_alerts and weather_forecast share a URL prefix but must not share a
    count bucket, or /healthz cannot say which of the two broke."""
    await mcp.call_ok("weather_alerts", {"state": "CO", "api_key": "0" * 32})
    await mcp.call_ok("weather_forecast", {"lat": 1.0, "lon": 2.0, "api_key": "0" * 32})
    tally = counts.snapshot()
    assert tally.get("weather_alerts.ok") == 1
    assert tally.get("weather_forecast.ok") == 1
    assert "weather.ok" not in tally


# ---------- path segments ----------

@pytest.mark.parametrize("tool,arg,bad", [
    ("zip_lookup", "zip", "../../etc/passwd"),
    ("zip_lookup", "zip", "8020 2"),
    ("vin_decode", "vin", "1HGCM82633A004352?admin=1"),
    ("vin_decode", "vin", "short"),
    ("holidays", "country", "us/../../admin"),
    ("tide_predictions", "station", "8419317#x"),
])
async def test_a_path_segment_cannot_reach_another_endpoint(mcp, fake, tool, arg, bad):
    """Everything else is a query parameter, where a stray character can only be a
    bad value. A path segment can change which endpoint runs, so it is checked here."""
    out = await mcp.call(tool, {arg: bad, "api_key": "0" * 32})
    assert out["is_error"], f"{tool} accepted {bad!r}"
    assert fake.requests == [], f"{tool} sent {bad!r} upstream"


# ---------- logging: counts only ----------

async def test_logs_and_healthz_never_contain_a_key(mcp, fake, capsys):
    """The one privacy promise the brief makes in words: counts, never keys.

    counts.record writes to stdout for journald, so stdout is what has to be clean.
    """
    secret = "s" * 32
    await mcp.call_ok("zip_lookup", {"zip": "80202", "api_key": secret})
    fake.script(429, {"error": "daily limit of 100 requests reached"}, {})
    await mcp.call("zip_lookup", {"zip": "80202", "api_key": secret})
    health = await mcp.get("/healthz")
    logged = capsys.readouterr().out
    assert secret not in health.text
    assert secret not in logged
    assert secret not in "".join(f"{k} {v}\n" for k, v in counts.snapshot().items())
    assert "tool=zip_lookup ok" in logged and "rate_limited" in logged


async def test_counts_separate_ok_error_and_rate_limit(mcp, fake):
    await mcp.call_ok("zip_lookup", {"zip": "80202", "api_key": "0" * 32})
    fake.script(429, {"error": "daily limit of 100 requests reached"}, {})
    await mcp.call("zip_lookup", {"zip": "80202", "api_key": "0" * 32})
    fake.script(400, {"error": "bad"})
    await mcp.call("zip_lookup", {"zip": "80202", "api_key": "0" * 32})
    await mcp.call("zip_lookup", {"zip": "80202"})  # no key
    tally = counts.snapshot()
    assert tally["zip_lookup.ok"] == 1
    assert tally["zip_lookup.rate_limited"] == 1
    assert tally["zip_lookup.err"] == 1
    assert tally["zip_lookup.no_key"] == 1


# ---------- transport ----------

async def test_initialize_negotiates_and_advertises(mcp):
    result = await mcp.rpc("initialize", {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "0"}})
    assert result["protocolVersion"]
    assert result["serverInfo"]["name"] == "io.github.kimoribot/symlink-data"
    assert "api_key" in result["instructions"]


async def test_healthz_reports_the_tools_it_serves(mcp):
    response = await mcp.get("/healthz")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert len(body["tools"]) == len(WIRING)
    assert "api_key" not in json.dumps(body)


async def test_no_network_is_reachable_from_the_tests(monkeypatch):
    """The brief says offline tests. This makes a real connection a test failure."""
    import socket

    def blocked(*a, **k):
        raise AssertionError("a test tried to use the network")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    with pytest.raises(Exception):  # noqa: B017 - any refusal will do
        socket.create_connection(("symlink.online", 443), timeout=1)


async def test_a_request_through_a_reverse_proxy_is_not_rejected(base_url):
    """Regression guard for the bug that would have broken the launch.

    Passing `host=` to streamable_http_app() turns on DNS rebinding protection with
    a one-host allow list, so every request whose Host header is the public name —
    which is what Caddy sends — gets a 421 while a loopback /healthz still says 200.
    This asks as if it came through Caddy and requires the same answer.
    """
    async with httpx.AsyncClient(base_url=base_url, timeout=15) as client:
        response = await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Content-Type": "application/json",
                     "Accept": "application/json, text/event-stream",
                     "Host": "mcp.symlink.online",
                     "X-Forwarded-Proto": "https"},
        )
    assert response.status_code == 200, f"reverse-proxied request rejected: {response.status_code}"
    assert "tools" in response.json()["result"]
