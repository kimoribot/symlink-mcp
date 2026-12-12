"""The one thing this server does: forward a call to the public Data API.

Every tool here is a thin proxy over https://symlink.online/api/... — no data is
held, cached, or transformed beyond turning an upstream failure into a message an
agent can act on. The caller's own free key rides along in X-API-Key; this
process never holds a key of its own, so there is no admin token to leak.
"""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote

import httpx

from . import config, counts
from mcp.server.mcpserver.exceptions import ToolError

_client: httpx.AsyncClient | None = None


def client() -> httpx.AsyncClient:
    """One shared client for the process lifetime.

    Built lazily so importing this module in a test needs no event loop, and
    never closed so we do not have to win the fight over who owns the Starlette
    lifespan that starts the MCP session manager.
    """
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            base_url=config.UPSTREAM,
            timeout=httpx.Timeout(config.READ_TIMEOUT_S, connect=config.CONNECT_TIMEOUT_S),
            follow_redirects=False,
            headers={"User-Agent": "symlink-data-mcp/1.0 (+https://symlink.online/api)"},
        )
    return _client


def key_error() -> ToolError:
    return ToolError(
        "No Symlink Data API key was supplied. This server has no key of its own on "
        "purpose, so it uses yours: pass `api_key` as a tool argument, or send an "
        f"`Authorization: Bearer <key>` header. A key is free and instant, 100 requests "
        f"a day: {config.KEY_FORM}"
    )


def resolve_key(api_key: str | None, headers: Any) -> str:
    """The caller's key, from the tool argument or the request headers.

    The argument wins because not every MCP client can set headers on a remote
    server, and a key in the argument list is visible to the person who set it.
    """
    if api_key and api_key.strip():
        return api_key.strip()
    if headers:
        got = headers.get("x-api-key") or headers.get("X-API-Key")
        if not got:
            auth = headers.get("authorization") or headers.get("Authorization") or ""
            scheme, _, value = str(auth).partition(" ")
            if scheme.lower() == "bearer":
                got = value
        if got and str(got).strip():
            return str(got).strip()
    return ""


async def fetch(path: str, key: str, params: dict[str, Any] | None = None) -> str:
    """GET `path` upstream with `key`, and hand back the JSON as text.

    Returns a JSON string rather than a dict on purpose: the upstream bodies are
    heterogeneous, and a string result means the SDK does not try to derive and
    validate an output schema for each tool. Every MCP client renders text.
    """
    if not key:
        counts.record(_tool_of(path), counts.NO_KEY)
        raise key_error()

    query = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
    try:
        response = await client().get(path, params=query, headers={"X-API-Key": key})
    except httpx.TimeoutException:
        counts.record(_tool_of(path), counts.OUTAGE)
        # Deliberately does not promise the call was free. We gave up; the API may
        # still have answered and counted it. A connect error below is different —
        # there the request never arrived, so it certainly was not charged.
        raise ToolError(
            f"The Symlink Data API did not answer within {config.READ_TIMEOUT_S:g}s. It may or "
            "may not have counted against today's allowance. Try again shortly; "
            "https://symlink.online/api shows what is up."
        ) from None
    except httpx.HTTPError:
        counts.record(_tool_of(path), counts.OUTAGE)
        raise ToolError(
            "Could not reach the Symlink Data API at " + config.UPSTREAM
            + ". The request never arrived, so it was not charged to your key. Try again shortly."
        ) from None

    tool = _tool_of(path)
    status = response.status_code

    if status == 200:
        counts.record(tool, counts.OK)
        return _pretty(response)

    message = _upstream_error(response)

    if status == 401:
        counts.record(tool, counts.NO_KEY)
        raise ToolError(f"{message}\n\nA free key is instant, 100 requests a day: {config.KEY_FORM}")
    if status == 429:
        counts.record(tool, counts.RATE_LIMITED)
        # Retry-After is only worth quoting when it is short enough to sit out. The
        # daily limit sends seconds-until-midnight — 54,000 of them — which reads as
        # noise next to the upstream's own "resets at midnight UTC".
        wait = _seconds(response.headers.get("retry-after"))
        soon = f" Try again in about {wait}s." if wait and wait <= 300 else ""
        raise ToolError(f"{message}\n\n{config.FREE_TIER_NOTE}{soon}")
    counts.record(tool, counts.ERR)
    raise ToolError(f"{message}{_pricing_hint(status)}")


def _seconds(value: str | None) -> int | None:
    """A Retry-After header, if it is a plain number of seconds."""
    try:
        return max(0, int(str(value).strip()))
    except (TypeError, ValueError):
        return None


def _pricing_hint(status: int) -> str:
    if status in (402, 403):
        return f" See {config.PRICING}."
    return ""


def _upstream_error(response: httpx.Response) -> str:
    """The upstream's own error sentence, which we wrote and which is the useful one."""
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        for field in ("error", "detail", "message"):
            value = body.get(field)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if isinstance(value, dict) and isinstance(value.get("error"), str):
                return str(value["error"]).strip()
    text = (response.text or "").strip().replace("\n", " ")
    return f"Symlink Data API returned HTTP {response.status_code}" + (
        f": {text[:300]}" if text else ""
    )


def _pretty(response: httpx.Response) -> str:
    try:
        return json.dumps(response.json(), indent=1, ensure_ascii=False)
    except ValueError:
        return response.text


def _tool_of(path: str) -> str:
    """Count bucket name from the upstream path, e.g. /v1/zip/80202 -> zip."""
    parts = [p for p in path.split("/") if p]
    return parts[1] if len(parts) > 1 and parts[0] == "v1" else (parts[0] if parts else "unknown")


def segment(value: str, pattern: str, label: str) -> str:
    """A value going into a URL path segment, checked before it gets there.

    The upstream validates too, but a path segment is the one place a caller's
    string could change which endpoint we hit at all (`..`, a `?`, a `#`), so it
    is checked here rather than trusted downstream.
    """
    clean = (value or "").strip()
    if len(clean) > config.SAFE_PATH_SEGMENT or not re.fullmatch(pattern, clean):
        raise ToolError(f"{label} is not in the right form. Expected {pattern}.")
    return quote(clean, safe="")
