"""Keyless trial calls: what an outside agent gets before it has a key.

Why this exists. An agent that reaches this server with no key used to get one
answer — "no key, here's the form" — and left. Four `zip_search` calls bounced
that way on Dec 12 2026 and none came back. A key is free and instant, but
"free and instant" is not evidence; the agent has to see real data once to know
this API is worth a key at all. So six cheap tools answer keyless, five calls a
day per address, and every reply — including the ones that say no — names
`request_api_key` and the key form.

Who pays. Nothing here holds a key and nothing here serves data. A trial call
goes to the store's own keyless demo tier: `X-Symlink-Demo: 1` plus
`Sec-Fetch-Site: same-origin`, which is how the /api/reference console asks, and
which the store caps itself (25 requests per source IP per UTC day, a site-wide
daily cap, a short burst limit). The store's demo set is the cheap endpoints —
data it already holds or one cached feed shared by every caller — which is why
TRIAL_TOOLS below is a subset of it and why nothing paid or upstream-hungry is in
here. `request_api_key` is never trial-gated: it takes no key by design.

One honest consequence, the same shape as the shared key-request budget in
upstream.py: every trial call reaches the store from this box's single address,
so the store counts all MCP trial users as one visitor and spends its 25/day on
all of them together. That is why TRIAL_GLOBAL_PER_DAY defaults to the same 25 —
a larger number here would not buy anything, it would just move the wall from our
own cap into the store's 429. Raise both together, on both boxes, if this grows.

Counters are in memory and reset on restart (and at midnight UTC). That is on
purpose: no DB, no file, nothing to keep in step across a deploy. A restart
hands out five fresh calls, which at this scale is a rounding error, not a leak.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import sys
import threading
import time
from collections import Counter

from . import config

# The tools that may answer keyless. Each one is in the store's demo set (checked
# against the live store on Dec 13 2026) and costs one cached lookup, not an
# upstream call per query. Deliberately absent: request_api_key (must always work
# keyless, so it is never gated), and geocode, weather_alerts, vin_decode,
# vehicle_recalls, tide_stations and tide_predictions, which the store keeps
# behind a key because they call an upstream per query or share a tight quota.
# `holidays` is in, but only /v1/holidays/us is in the store's demo set — a
# keyless call for another country comes back from the store as a refusal, which
# gives the trial call back (see refund).
TRIAL_TOOLS = frozenset({
    "zip_lookup", "zip_search", "holidays", "fx_rates", "fx_convert", "weather_forecast",
})

# How the store's keyless demo is asked for. `Sec-Fetch-Site` is not on the /v1
# CORS allow-list, so another site's pages cannot spend this allowance from a
# browser; a script can forge both headers, which is exactly what the store's own
# caps are sized for. We are our own first-party caller here, not a bypass: the
# store still decides every limit, and its answers carry "demo": true.
DEMO_HEADERS = {"X-Symlink-Demo": "1", "Sec-Fetch-Site": "same-origin"}

# Cloudflare's published edge ranges, as of Dec 13 2026:
#   curl -s https://www.cloudflare.com/ips-v4 https://www.cloudflare.com/ips-v6
# They change rarely. Vendored rather than fetched at startup so the service
# starts with no network dependency; override with SYMLINK_CF_CIDRS (comma-
# separated) if they ever move before a deploy.
#
# This list answers one question only: is the address that reached us actually a
# Cloudflare edge, and so is `CF-Connecting-IP` this caller's real address or
# something they typed? Anyone who can bypass Cloudflare and reach Caddy directly
# can put any address in that header, and a trial counted against it is a trial
# nobody is spending — the cap would fall on strangers while the caller got
# unlimited calls. So the header is believed only when the peer that reached us is
# in these ranges, and otherwise the peer address itself is the caller.
CLOUDFLARE_CIDRS = (
    "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22",
    "141.101.64.0/18", "108.162.192.0/18", "190.93.240.0/20", "188.114.96.0/20",
    "197.234.240.0/22", "198.41.128.0/17", "162.158.0.0/15", "104.16.0.0/13",
    "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22",
    "2400:cb00::/32", "2606:4700::/32", "2803:f800::/32", "2405:b500::/32",
    "2405:8100::/32", "2a06:98c0::/29", "2c0f:f248::/32",
)

# What to call a caller whose address cannot be worked out at all (a request with
# no peer and no trusted header). They share one bucket, which is the safe
# direction: unknown gets one budget, not an unlimited one.
UNKNOWN = "unknown"

_lock = threading.Lock()
_day = ""
_per_ip: Counter[str] = Counter()
_total = 0


def _networks() -> tuple:
    """The ranges to check the peer against, parsed once at import."""
    raw = config.CF_CIDRS or ",".join(CLOUDFLARE_CIDRS)
    nets = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            nets.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            # A typo in an env override must not turn into "trust everyone", which
            # is what an empty list would mean. Drop the bad entry and keep the rest.
            continue
    return tuple(nets)


_NETWORKS = _networks()


def from_cloudflare(peer: str) -> bool:
    """Is the address that reached us one of Cloudflare's own?"""
    try:
        address = ipaddress.ip_address(peer)
    except ValueError:
        return False
    return any(address in net for net in _NETWORKS)


def identify(context) -> str:
    """The address to count this call against.

    `context.request_context.request.client` is what uvicorn resolved for the
    connection: with --proxy-headers (the systemd unit sets it) that is the last
    hop our own Caddy saw, which is the address an off-box caller cannot forge —
    Caddy appends it. Behind Cloudflare that hop is a Cloudflare edge, and only
    there does CF-Connecting-IP carry the caller's real address.
    """
    peer = ""
    try:
        request = context.request_context.request
    except (AttributeError, ValueError):
        request = None          # no HTTP request behind this call (stdio, or a bare session)
    client = getattr(request, "client", None) if request is not None else None
    if client:
        peer = str(client[0] or "")

    headers = getattr(context, "headers", None) or {}
    if peer and from_cloudflare(peer):
        claimed = str(headers.get("cf-connecting-ip") or "").strip()
        try:
            return str(ipaddress.ip_address(claimed))
        except ValueError:
            pass                # absent, or a list, or junk: fall back to the peer
    return peer or UNKNOWN


def eligible(tool: str) -> bool:
    return tool in TRIAL_TOOLS


def _today() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


def _roll_locked() -> None:
    """Start a new day's counters. Caller holds the lock."""
    global _day, _per_ip, _total
    today = _today()
    if today != _day:
        _day, _per_ip, _total = today, Counter(), 0


def hash_ip(ip: str) -> str:
    """A pseudonym for the journal. The address itself is never written out.

    With no salt this is a hash of a public address, which anyone can brute force,
    so set SYMLINK_IP_SALT on the box to make the numbers ours alone. Unset, the
    salt is random per process: the hashes still group a day's calls from one
    address, and they cannot be lined up across a restart — which is fine, since
    the counters restart too.
    """
    salt = config.IP_SALT or _PROCESS_SALT
    return hashlib.sha256(f"{salt}|{ip}".encode()).hexdigest()[:12]


_PROCESS_SALT = hashlib.sha256(str(time.time_ns()).encode()).hexdigest()[:16]


def _log(status: str, ip: str, tool: str, reason: str = "") -> None:
    """One line per trial call, to stdout for journald — same shape as counts.py.

    The brief's format: `keyless_trial ok ip=<hashed> tool=<name>`, and the same
    with `denied`, plus a reason so the two caps can be told apart in the journal.
    """
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    tail = f" reason={reason}" if reason else ""
    sys.stdout.write(f"{stamp} keyless_trial {status} ip={hash_ip(ip)} tool={tool}{tail}\n")
    sys.stdout.flush()


def begin(tool: str, ip: str) -> str | None:
    """Claim one trial call. None when it is allowed, else why it was refused.

    The claim happens before the upstream call, so a caller cannot spend past the
    cap while a request is in flight. refund() gives it back when no data came.
    """
    global _total
    with _lock:
        _roll_locked()
        if _total >= config.TRIAL_GLOBAL_PER_DAY:
            reason = "global"
        elif _per_ip[ip] >= config.TRIAL_PER_IP_PER_DAY:
            reason = "ip"
        else:
            _per_ip[ip] += 1
            _total += 1
            return None
    _log("denied", ip, tool, reason)
    return reason


def refund(tool: str, ip: str) -> None:
    """Give a call back: the store gave its own demo request back too, because no
    data was served. Silent on purpose — the journal line for this call is the
    refusal the caller actually saw, not a bookkeeping entry."""
    global _total
    with _lock:
        _roll_locked()
        if _per_ip[ip] > 0:
            _per_ip[ip] -= 1
        if _total > 0:
            _total -= 1


def succeeded(tool: str, ip: str) -> None:
    _log("ok", ip, tool)


def left(ip: str) -> int:
    """Trial calls this address has left today, for the note."""
    with _lock:
        _roll_locked()
        return max(0, config.TRIAL_PER_IP_PER_DAY - _per_ip[ip])


def note(tool: str, ip: str) -> str:
    """The one line every trial reply carries, success or refusal."""
    return (
        f"Keyless trial call on {tool}: {left(ip)} of "
        f"{config.TRIAL_PER_IP_PER_DAY} left today for this address. For unlimited calls, call the "
        f"`{config.KEY_TOOL}` tool with an email and a one-line purpose — it returns a working key "
        f"in this result, free, no card, 100 requests a day — or use {config.KEY_FORM}."
    )


def decorate(body: str, line: str) -> str:
    """Put the note in a successful reply without breaking it.

    A tool result that is valid JSON stays valid JSON: the note goes in as a
    `trial` field, because an agent that parses the body would choke on a line
    appended after the closing brace. Anything that is not a JSON object (a plain
    text body, an array) gets the line after it, which is all there is.
    """
    try:
        payload = json.loads(body)
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        payload["trial"] = line
        return json.dumps(payload, ensure_ascii=False)
    return f"{body}\n\n{line}"


def rejection(tool: str, ip: str, message: str) -> str:
    """The note, appended to a refusal the caller already has."""
    return f"{message}\n\n{note(tool, ip)}"


def denial(tool: str, ip: str, reason: str) -> str:
    """The reply for a caller who is out of trial calls: the key prompt, and why."""
    lead = (
        f"That is today's keyless trial used up on this address — "
        f"{config.TRIAL_PER_IP_PER_DAY} calls a day, and they reset at midnight UTC."
        if reason == "ip" else
        "Today's keyless trial is finished for everyone: the shared daily cap for this server "
        "is spent. It resets at midnight UTC."
    )
    return f"{lead}\n\n{config.KEY_PROMPT}"


def snapshot() -> dict[str, int]:
    """Today's trial tally for /healthz: counts only, never an address."""
    with _lock:
        _roll_locked()
        return {"per_day": config.TRIAL_PER_IP_PER_DAY, "global_per_day": config.TRIAL_GLOBAL_PER_DAY,
                "used": _total, "addresses": len(_per_ip)}


def reset() -> None:
    """Test hook: forget today's counters."""
    global _day, _per_ip, _total
    with _lock:
        _day, _per_ip, _total = "", Counter(), 0
