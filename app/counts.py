"""Count-only logging.

The brief is explicit: log counts (tool name, ok/err, rate-limit hits), never
caller keys. That is not just tidiness — a tool argument carrying an API key
passes through this process on every call, and a log line that echoes arguments
would put a stranger's key on disk where anyone with read access to the box
finds it. So nothing here takes a key, an argument dict, or a URL as input.

Lines go to stdout for journald. No file: the store's data dir is the only
writable path in the unit, and a log that grows forever in a container-less
service is an outage waiting to fill the disk.
"""
from __future__ import annotations

import sys
import threading
import time
from collections import Counter

_lock = threading.Lock()
_totals: Counter[str] = Counter()

# What we will report. Anything else is a bug in a caller of this module.
OK = "ok"
ERR = "err"
RATE_LIMITED = "rate_limited"
NO_KEY = "no_key"
OUTAGE = "outage"
# A free key this server caused the store to issue, by proxying /v1/keys/request.
# Deliberately its own event rather than an `ok`: `all.ok` has always meant "a data
# call answered", and folding key requests into it would quietly change what that
# number has meant since launch. It is also the only way to tell an MCP-issued key
# apart from a web-form one — the store logs both the same way, so this counter is
# the whole difference. A refused request (cap hit, bad email, store down) is NOT
# counted here; it lands in err/rate_limited/outage under the same tool name, so
# `all.key_issued` never overstates what went out.
KEY_ISSUED = "key_issued"
# Keyless trial calls, so /healthz can tell them apart from keyed ones — the plan
# counts stranger completions and explicitly does not count keyless MCP calls, and
# `all.ok` has always meant "a data call answered", keyed or not. A trial call that
# was refused (out of calls, over the global cap) or that came back without data is
# a denial; one that served data is an ok. trial.py writes the per-call journal line
# with the hashed address; this is only the tally.
TRIAL_OK = "trial_ok"
TRIAL_DENIED = "trial_denied"
STATUSES = (OK, ERR, RATE_LIMITED, NO_KEY, OUTAGE, KEY_ISSUED, TRIAL_OK, TRIAL_DENIED)


def record(tool: str, status: str) -> None:
    """One call, one line. `tool` is our own tool name, never caller input."""
    if status not in STATUSES:  # a programming error, not a caller error
        status = ERR
    with _lock:
        _totals[f"{tool}.{status}"] += 1
        _totals[f"all.{status}"] += 1
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    sys.stdout.write(f"{stamp} tool={tool} {status}\n")
    sys.stdout.flush()


def snapshot() -> dict[str, int]:
    """Totals since start, for /healthz. Keys are `tool.status`, never a key."""
    with _lock:
        return dict(_totals)


def reset() -> None:
    with _lock:
        _totals.clear()
