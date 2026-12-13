"""The keyless trial: five calls a day per address on six cheap tools, then the key
prompt (app/trial.py).

Still offline. A trial call is one GET with two headers on it, and the fake in
conftest records both, so what is under test here is the gate, the identity rule and
the copy — not the store's demo tier, which is the store's to test.

The peer in these tests is loopback, which is not Cloudflare. That is the interesting
case: it is what a caller who bypasses Cloudflare and reaches Caddy directly looks
like, and it is where a `CF-Connecting-IP` is a claim rather than an identity. The
Cloudflare side is simulated with an `X-Forwarded-For` inside Cloudflare's published
ranges, which is what uvicorn (running here with its proxy headers on and loopback
trusted, as the systemd unit runs it) resolves to the peer a Cloudflare edge left
behind.
"""
from __future__ import annotations

import json
import types

import pytest

from app import config, trial

# Inside 104.16.0.0/13, one of Cloudflare's published edge ranges.
CF_EDGE = "104.16.0.1"
# TEST-NET-3: a peer that is not Cloudflare, so a header naming it proves nothing.
NOT_CF = "203.0.113.9"


@pytest.fixture(autouse=True)
def empty_trial_counters():
    """The counters are process-wide and the server runs in this process, so each
    test starts with a day nobody has used."""
    trial.reset()
    yield
    trial.reset()


# ---------- the gate ----------

async def test_a_keyless_trial_call_returns_real_data_and_names_the_key_path(mcp, fake):
    out = await mcp.call_ok("zip_lookup", {"zip": "80202"})
    body = json.loads(out["text"])
    assert body["data"]["ok"] is True, "the trial must answer with the real upstream body"
    # The note goes inside the JSON, because an agent that parses the body would
    # choke on a line after the closing brace — and it has to name both ways out.
    assert config.KEY_TOOL in body["trial"] and config.KEY_FORM in body["trial"]
    # It went upstream as the store's demo, not as someone's key: this server holds none.
    sent = fake.last()
    assert sent.headers["x-symlink-demo"] == "1"
    assert "x-api-key" not in sent.headers


async def test_call_six_from_one_address_gets_the_key_prompt(mcp, fake):
    for _ in range(config.TRIAL_PER_IP_PER_DAY):
        await mcp.call_ok("zip_search", {"city": "Boulder"})
    spent = len(fake.requests)
    out = await mcp.call("zip_search", {"city": "Boulder"})
    assert out["is_error"]
    assert "keyless trial" in out["text"].lower()
    assert config.KEY_TOOL in out["text"] and config.KEY_FORM in out["text"]
    assert len(fake.requests) == spent, "a refused call must not reach upstream"


async def test_the_global_cap_stops_every_address_not_just_one(monkeypatch, mcp, fake):
    monkeypatch.setattr(config, "TRIAL_GLOBAL_PER_DAY", 2)
    await mcp.call_ok("fx_rates", {})
    await mcp.call_ok("fx_rates", {})
    out = await mcp.call("fx_rates", {})
    assert out["is_error"] and "shared daily cap" in out["text"]
    assert config.KEY_TOOL in out["text"] and config.KEY_FORM in out["text"]


async def test_a_trial_call_that_brought_no_data_is_given_back(monkeypatch, mcp, fake):
    """A refusal is not a sample of the product, and the store gives its own demo
    request back on the same failures, so the two budgets stay in step."""
    monkeypatch.setattr(config, "TRIAL_PER_IP_PER_DAY", 2)
    await mcp.call_ok("zip_lookup", {"zip": "80202"})
    fake.script(404, {"error": "no ZIP by that name"})
    out = await mcp.call("zip_lookup", {"zip": "80202"})
    assert out["is_error"]
    assert config.KEY_TOOL in out["text"] and config.KEY_FORM in out["text"], \
        "a rejection is a trial reply too, so it carries the note"
    await mcp.call_ok("zip_lookup", {"zip": "80202"})   # the second of two, still there
    assert (await mcp.call("zip_lookup", {"zip": "80202"}))["is_error"], \
        "a call that served data was counted"


async def test_a_tool_outside_the_trial_still_hits_the_key_wall(mcp, fake):
    """Tide predictions call NOAA per query, so they are not on the trial: no
    upstream call, and not one trial call spent."""
    for _ in range(config.TRIAL_PER_IP_PER_DAY + 2):
        out = await mcp.call("tide_predictions", {"station": "8419317"})
        assert out["is_error"] and config.KEY_FORM in out["text"]
    assert fake.requests == []
    assert trial.snapshot()["used"] == 0


async def test_request_api_key_is_never_gated(mcp, fake):
    """Asking for a key is the one thing that must always work keyless."""
    fake.default = (200, {"key": "k" * 32, "daily_limit": 100, "note": "free key"}, {})
    for _ in range(config.TRIAL_PER_IP_PER_DAY + 3):
        out = await mcp.call_ok(config.KEY_TOOL,
                                {"email": "dev@example.com", "purpose": "tide tables"})
        assert json.loads(out["text"])["key"] == "k" * 32
    assert trial.snapshot()["used"] == 0


async def test_a_keyed_call_is_untouched_by_the_trial(mcp, fake):
    """Unlimited by this feature: five, six, seven calls with a key all go through,
    as the caller's own key, and none of them is a trial call."""
    for _ in range(config.TRIAL_PER_IP_PER_DAY + 2):
        await mcp.call_ok("zip_lookup", {"zip": "80202", "api_key": "0" * 32})
    assert fake.last().headers["x-api-key"] == "0" * 32
    assert "x-symlink-demo" not in fake.last().headers
    assert trial.snapshot()["used"] == 0


# ---------- who the caller is ----------

async def test_a_spoofed_cf_connecting_ip_from_a_non_cloudflare_peer_is_not_trusted(mcp, fake):
    """Six calls, each claiming to be a different client.

    If `CF-Connecting-IP` were believed from a peer that is not Cloudflare, every one
    of these would be a first call from a new address and all six would be answered.
    The peer here is loopback, so the header is a claim: all six share one bucket and
    the sixth is refused. This is the bypass that matters — the origin's port is
    reachable, and anyone who skips Cloudflare can put any address in that header.
    """
    allowed = []
    for i in range(config.TRIAL_PER_IP_PER_DAY + 1):
        claim = f"8.8.4.{i}"
        out = await mcp.call("zip_lookup", {"zip": "80202"}, **{"CF-Connecting-IP": claim})
        allowed.append(not out["is_error"])
    assert allowed[:config.TRIAL_PER_IP_PER_DAY] == [True] * config.TRIAL_PER_IP_PER_DAY
    assert allowed[-1] is False, "a header named a new caller and got another call anyway"


async def test_cf_connecting_ip_is_trusted_when_the_peer_is_cloudflare(mcp, fake):
    """The other half: behind Cloudflare the header is the only way to tell callers
    apart, and the edge that set it is provable, so it is believed there."""
    edge = {"X-Forwarded-For": CF_EDGE}
    for _ in range(config.TRIAL_PER_IP_PER_DAY):
        await mcp.call_ok("zip_lookup", {"zip": "80202"},
                          **edge, **{"CF-Connecting-IP": "8.8.8.8"})
    out = await mcp.call("zip_lookup", {"zip": "80202"}, **edge, **{"CF-Connecting-IP": "8.8.8.8"})
    assert out["is_error"], "the address behind the edge did not spend its own five"
    fresh = await mcp.call("zip_lookup", {"zip": "80202"}, **edge, **{"CF-Connecting-IP": "9.9.9.9"})
    assert not fresh["is_error"], "a different caller behind the same edge is not the same person"


class _Ctx:
    """Just enough Context for identify(): a request with a peer, and headers."""

    def __init__(self, headers=None, peer=None):
        self.headers = headers or {}
        request = types.SimpleNamespace(client=(peer, 0)) if peer else None
        self.request_context = types.SimpleNamespace(request=request)


def test_identify_believes_cf_connecting_ip_only_from_a_cloudflare_peer():
    assert trial.identify(_Ctx({"cf-connecting-ip": "203.0.113.7"}, CF_EDGE)) == "203.0.113.7"
    assert trial.identify(_Ctx({"cf-connecting-ip": "203.0.113.7"}, NOT_CF)) == NOT_CF
    assert trial.identify(_Ctx({}, CF_EDGE)) == CF_EDGE          # no header: the peer is it
    assert trial.identify(_Ctx({"cf-connecting-ip": "junk"}, CF_EDGE)) == CF_EDGE
    # A proxy chain in the header is not one address, so it is not trusted either.
    assert trial.identify(_Ctx({"cf-connecting-ip": "8.8.8.8, 1.1.1.1"}, CF_EDGE)) == CF_EDGE
    assert trial.identify(_Ctx()) == trial.UNKNOWN               # no peer at all


def test_from_cloudflare_reads_the_published_ranges():
    for peer in ("104.16.0.1", "172.64.0.5", "173.245.48.1", "2606:4700:4700::1111"):
        assert trial.from_cloudflare(peer), peer
    for peer in (NOT_CF, "127.0.0.1", "8.8.8.8", "", "not-an-ip", "104.28.0.1"):
        assert not trial.from_cloudflare(peer), peer


def test_the_trial_set_is_the_cheap_public_tools_and_nothing_else():
    """This set is a policy, not an implementation detail: it is what the store's
    keyless demo answers without an upstream call per query. Anything new here costs
    money or a third-party quota and needs checking against the store first."""
    assert trial.TRIAL_TOOLS == {
        "zip_lookup", "zip_search", "holidays", "fx_rates", "fx_convert", "weather_forecast",
    }
    assert config.KEY_TOOL not in trial.TRIAL_TOOLS


async def test_every_trial_tool_is_a_tool_this_server_serves(mcp):
    names = {t["name"] for t in await mcp.tools()}
    assert trial.TRIAL_TOOLS <= names, names ^ trial.TRIAL_TOOLS


# ---------- what gets written down ----------

async def test_the_journal_line_counts_the_trial_and_never_writes_the_address(mcp, fake, capsys):
    for _ in range(config.TRIAL_PER_IP_PER_DAY):
        await mcp.call_ok("zip_lookup", {"zip": "80202"})
    await mcp.call("zip_lookup", {"zip": "80202"})
    logged = capsys.readouterr().out
    assert "keyless_trial ok ip=" in logged
    assert "keyless_trial denied ip=" in logged and "reason=ip" in logged
    assert "tool=zip_lookup" in logged
    assert "127.0.0.1" not in logged, "the journal must carry a hash, not the address"


async def test_healthz_shows_the_trial_and_names_nobody(mcp):
    response = await mcp.get("/healthz")
    body = response.json()
    assert body["trial"]["per_day"] == config.TRIAL_PER_IP_PER_DAY
    assert body["trial"]["global_per_day"] == config.TRIAL_GLOBAL_PER_DAY
    assert body["trial"]["used"] == 0
    assert all(isinstance(v, int) for v in body["trial"].values())
    assert "127.0.0.1" not in response.text


def test_the_counters_roll_over_at_midnight_utc(monkeypatch):
    """A day is a UTC day, and the counters are in memory: yesterday's caller gets
    their five back at midnight without a restart."""
    monkeypatch.setattr(trial, "_today", lambda: "2026-12-13")
    for _ in range(config.TRIAL_PER_IP_PER_DAY):
        assert trial.begin("zip_lookup", "1.2.3.4") is None
    assert trial.begin("zip_lookup", "1.2.3.4") == "ip"
    monkeypatch.setattr(trial, "_today", lambda: "2026-12-14")
    assert trial.begin("zip_lookup", "1.2.3.4") is None
