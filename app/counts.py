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
STATUSES = (OK, ERR, RATE_LIMITED, NO_KEY, OUTAGE)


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
