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

# Outbound timeouts. A cold /v1/weather/point fans out to a model provider, so
# the read timeout is generous; the connect timeout is not, because a failure to
# connect means something is wrong and waiting longer does not help.
CONNECT_TIMEOUT_S = float(os.environ.get("SYMLINK_CONNECT_TIMEOUT", "10"))
READ_TIMEOUT_S = float(os.environ.get("SYMLINK_READ_TIMEOUT", "30"))

# Only these characters may reach a URL path segment. See tools.py.
SAFE_PATH_SEGMENT = 64
