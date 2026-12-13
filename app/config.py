"""Settings for the Symlink Data API MCP server.

Everything has a working default so the service starts with no environment at
all; the systemd unit sets only what differs.
"""
from __future__ import annotations

import os

# The public Data API. This is the only upstream the server ever talks to.
UPSTREAM = os.environ.get("SYMLINK_UPSTREAM", "https://symlink.online").rstrip("/")

# Where a caller gets a key. Every "you need a key" and "you hit the limit"
# message points here, because the form issues one instantly and free.
KEY_FORM = "https://symlink.online/api#keyform"
PRICING = "https://symlink.online/api#pricing"

# The store's own free-key endpoint, which the `request_api_key` tool proxies so a
# client can get a key from inside the MCP session instead of being bounced to a web
# form it cannot fill. Same origin as UPSTREAM, same store, same caps — the per-email
# limit, the per-address limit and the global daily issuance cap all stay the store's
# to decide; nothing is reimplemented here. See app/upstream.py `request_key`.
KEY_REQUEST_PATH = os.environ.get("SYMLINK_KEY_REQUEST_PATH", "/v1/keys/request")

# The tool that asks for a key, named once so the counter key and the copy in every
# "you need a key" message cannot disagree about what to call it.
KEY_TOOL = "request_api_key"

# The exact upsell the brief asks for on a limit error. Kept as one constant so
# the test can assert on the whole phrase rather than a fragment.
FREE_TIER_NOTE = "free tier is 100/day — Plus $5/mo at " + KEY_FORM

# The key prompt, in one place: what a caller without a key is told, and the same
# sentences the keyless trial ends with (app/trial.py). Lives here rather than in
# upstream.py because trial.py needs it and upstream.py imports trial.py.
KEY_PROMPT = (
    "No Symlink Data API key was supplied. This server has no key of its own on "
    "purpose, so it uses yours: pass `api_key` as a tool argument, or send an "
    f"`Authorization: Bearer <key>` header. No key yet? Call the `{KEY_TOOL}` "
    "tool with an email and a one-line purpose and it returns a working key in the "
    f"result, right now — free, no card, 100 requests a day. (A key also works from "
    f"the web form: {KEY_FORM})"
)

# The keyless trial (app/trial.py): calls per address per UTC day, and a cap for
# the server as a whole. The global number is not a knob to turn up on its own —
# the store counts every trial call from this server as one visitor and allows
# that visitor 25 a day, so 25 here is what the store's demo budget actually
# gives us. See the "Who pays" note in trial.py.
TRIAL_PER_IP_PER_DAY = int(os.environ.get("SYMLINK_TRIAL_PER_IP", "5"))
TRIAL_GLOBAL_PER_DAY = int(os.environ.get("SYMLINK_TRIAL_GLOBAL_DAILY", "25"))

# Override for the vendored Cloudflare ranges in trial.py (comma-separated CIDRs).
# Empty means use the vendored list; a bad entry in an override is dropped, never
# trusted.
CF_CIDRS = os.environ.get("SYMLINK_CF_CIDRS", "").strip()

# Salt for the address hashes in the journal. Unset, the salt is random per
# process, so the numbers cannot be lined up across a restart (or by anyone else).
IP_SALT = os.environ.get("SYMLINK_IP_SALT", "")

# Outbound timeouts. A cold /v1/weather/point fans out to a model provider, so
# the read timeout is generous; the connect timeout is not, because a failure to
# connect means something is wrong and waiting longer does not help.
CONNECT_TIMEOUT_S = float(os.environ.get("SYMLINK_CONNECT_TIMEOUT", "10"))
READ_TIMEOUT_S = float(os.environ.get("SYMLINK_READ_TIMEOUT", "30"))

# Only these characters may reach a URL path segment. See tools.py.
SAFE_PATH_SEGMENT = 64
