"""The one thing this server does: forward a call to the public Data API.

Every tool here is a thin proxy over https://symlink.online/api/... — no data is
held, cached, or transformed beyond turning an upstream failure into a message an
agent can act on. The caller's own free key rides along in X-API-Key; this
process never holds a key of its own, so there is no admin token to leak.

The one exception is `request_key`, which proxies the store's own free-key endpoint
so a client can get a key from inside an MCP session. It is still a proxy: the store
decides every limit and does every bit of issuing, and the key it returns passes
through this process without being stored or logged.
"""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote

import httpx

from . import config, counts, trial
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
    """The answer for a caller with no key. The copy is config.KEY_PROMPT, which
    app/trial.py ends a trial with too."""
    return ToolError(config.KEY_PROMPT)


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


async def fetch(tool: str, path: str, key: str, ip: str,
                params: dict[str, Any] | None = None) -> str:
    """GET `path` upstream and hand back the JSON as text — keyed, or on the trial.

    With a key this is the plain proxy call it has always been; the trial changes
    nothing for a caller who has one. Without a key the caller is on the keyless
    trial (app/trial.py): the store's own demo tier, five calls a day per address
    under a shared daily cap, and every reply — data or refusal — names the way to
    get a key. A tool outside the trial set gets the key prompt and no upstream
    call at all, because there is nothing cheap to show and nothing to charge.

    Returns a JSON string rather than a dict on purpose: the upstream bodies are
    heterogeneous, and a string result means the SDK does not try to derive and
    validate an output schema for each tool. Every MCP client renders text.
    """
    if key:
        return await _forward(tool, path, params, {"X-API-Key": key})

    if not trial.eligible(tool):
        counts.record(tool, counts.NO_KEY)
        raise key_error()

    refused = trial.begin(tool, ip)
    if refused:
        counts.record(tool, counts.TRIAL_DENIED)
        raise ToolError(trial.denial(tool, ip, refused))

    try:
        body = await _forward(tool, path, params, trial.DEMO_HEADERS)
    except ToolError as exc:
        # Nothing was served, so the call is given back — the store gives its own
        # demo request back on exactly these failures, so the two budgets stay in
        # step. The caller still gets the key prompt, with the same note in it.
        trial.refund(tool, ip)
        counts.record(tool, counts.TRIAL_DENIED)
        raise ToolError(trial.rejection(tool, ip, str(exc))) from None
    counts.record(tool, counts.TRIAL_OK)
    trial.succeeded(tool, ip)
    return trial.decorate(body, trial.note(tool, ip))


async def _forward(tool: str, path: str, params: dict[str, Any] | None,
                   headers: dict[str, str]) -> str:
    """One GET upstream: its answer as text, or a ToolError an agent can act on."""
    query = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
    try:
        response = await client().get(path, params=query, headers=headers)
    except httpx.TimeoutException:
        counts.record(tool, counts.OUTAGE)
        # Deliberately does not promise the call was free. We gave up; the API may
        # still have answered and counted it. A connect error below is different —
        # there the request never arrived, so it certainly was not charged.
        raise ToolError(
            f"The Symlink Data API did not answer within {config.READ_TIMEOUT_S:g}s. It may or "
            "may not have counted against today's allowance. Try again shortly; "
            "https://symlink.online/api shows what is up."
        ) from None
    except httpx.HTTPError:
        counts.record(tool, counts.OUTAGE)
        raise ToolError(
            "Could not reach the Symlink Data API at " + config.UPSTREAM
            + ". The request never arrived, so it was not charged to your key. Try again shortly."
        ) from None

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


# ---------- the free-key endpoint ----------

# The store limits key requests per source address (5 an hour as measured Dec 12
# 2026). A browser hits that limit as itself; every request this server makes leaves
# from one address, so every MCP client shares that single budget. That is the store's
# limit doing its job, not something to route around — no second limiter is added
# here, and the answer for a caller who is shut out is the web form, where the cap
# falls back to their own connection. Say it plainly instead of hiding it.
KEY_SHARING_NOTE = (
    "Key requests made through this MCP server all leave from one shared address, so "
    "the store's per-address limit is shared by everyone using it. Try again shortly, "
    f"or ask for your own key at the web form — {config.KEY_FORM} — which is free and "
    "instant and rate-limited by your own connection instead."
)


async def request_key(tool: str, email: str, purpose: str) -> str:
    """Ask the store for a free key and hand the caller the key it returns.

    A POST to the store's own endpoint, not a key minted here. That is the point: the
    store's rules stay the store's — at most two active free keys per email, a
    per-address request limit, a global cap on keys issued per UTC day, and its log
    of every request — so this server cannot be talked into issuing more than the
    store would have, and does not become a second place keys come from with a second
    set of limits to keep honest.

    The key arrives in the tool result and nowhere else. It is the caller's key, the
    store shows it once, and nothing here keeps a copy or logs it.
    """
    try:
        response = await client().post(
            config.KEY_REQUEST_PATH, json={"email": email, "purpose": purpose})
    except httpx.TimeoutException:
        counts.record(tool, counts.OUTAGE)
        # Does not promise nothing was issued. The store may have created the key and
        # lost the response on the way back, and that key would still count against the
        # email's limit. The connect error below is different — there the request never
        # arrived, so nothing was created.
        raise ToolError(
            f"The Symlink Data API did not answer the key request within "
            f"{config.READ_TIMEOUT_S:g}s, so no key reached you. If one was created it "
            "still counts against that email's limit, and asking again will say so. Try "
            f"again shortly, or use the web form: {config.KEY_FORM}"
        ) from None
    except httpx.HTTPError:
        counts.record(tool, counts.OUTAGE)
        raise ToolError(
            "Could not reach the Symlink Data API at " + config.UPSTREAM
            + ". The request never arrived, so no key was created. Try again shortly, or "
            f"use the web form: {config.KEY_FORM}"
        ) from None

    status = response.status_code

    if status == 200:
        payload = _json_object(response)
        if not isinstance(payload, dict) or not str(payload.get("key") or "").strip():
            # A 200 with no key in it is not a success, whatever the status line said.
            # Counted as an error, and the body is not echoed: if the store ever put a
            # key somewhere unexpected, this is exactly the path that must not print it.
            counts.record(tool, counts.ERR)
            raise ToolError(
                "The key request came back without a key in it, so nothing was given to "
                f"you. Try again shortly, or use the web form: {config.KEY_FORM}")
        counts.record(tool, counts.KEY_ISSUED)
        return _key_issued(payload)

    message = _upstream_error(response)
    detail = _refusal_detail(response)

    if status == 429:
        counts.record(tool, counts.RATE_LIMITED)
        wait = _seconds(response.headers.get("retry-after"))
        soon = f" Try again in about {wait}s." if wait and wait <= 3600 else ""
        if detail:
            # Two different 429s come back from that endpoint, and they need different
            # answers. A structured detail means the store-wide cap on keys issued per
            # UTC day: the web form spends that same pool, so saying so here saves a
            # caller a trip that cannot help them. A bare error is the per-address
            # limit, which is the one this proxy makes shared.
            cap = _limit_sentence(detail, "The store caps total keys issued per UTC day at ",
                                  "keys, for everyone — the web form spends the same pool.")
            raise ToolError(f"{message}{cap}{_help_sentence(detail)}{soon}")
        raise ToolError(f"{message}{soon}\n\n{KEY_SHARING_NOTE}")

    if status == 409:
        # The email already holds its two free keys. This server cannot help further:
        # it never stores a key, so it has no copy of an earlier one to show again.
        counts.record(tool, counts.ERR)
        cap = _limit_sentence(detail, "Each email can hold at most ", "active free keys.")
        raise ToolError(
            f"{message}{cap}{_help_sentence(detail)}\n\n"
            f"`{config.KEY_TOOL}` cannot show you a key it gave earlier — keys are shown "
            "once and this server keeps no copy. If you already have one, use it."
        )

    counts.record(tool, counts.ERR)
    raise ToolError(f"{message}{_help_sentence(detail)}")


def _json_object(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None


def _refusal_detail(response: httpx.Response) -> dict[str, Any]:
    """The store's structured refusal body, or {} if it is not that shape.

    /v1/keys/request answers a refusal as `{"detail": {"error": ..., "limit": ...,
    "help": ...}}`. `_upstream_error` takes the headline only, which would throw the
    two fields that actually tell a caller what to do — the limit number and the
    `help` sentence — away.
    """
    body = _json_object(response)
    detail = body.get("detail") if isinstance(body, dict) else None
    return detail if isinstance(detail, dict) else {}


def _limit_sentence(detail: dict[str, Any], lead: str, tail: str) -> str:
    """The store's own limit number, in a sentence. Empty when it did not send one,
    so nothing here hardcodes a cap that the store is free to change."""
    limit = detail.get("limit")
    if isinstance(limit, bool) or not isinstance(limit, int):
        return ""
    return f"\n{lead}{limit} {tail}"


def _help_sentence(detail: dict[str, Any]) -> str:
    help_text = detail.get("help")
    return f"\n{help_text.strip()}" if isinstance(help_text, str) and help_text.strip() else ""


def _key_issued(payload: dict[str, Any]) -> str:
    """The store's answer, plus the one thing it cannot know: what to do next.

    Its fields (`key`, `daily_limit`, `note`) pass through untouched — the daily limit
    and the shown-once warning are the store's copy, not ours to rewrite. `next_step`
    is added here because the store has never seen an MCP session and does not know
    the caller was mid-call when they stopped to ask for a key.
    """
    body = dict(payload)
    body.setdefault(
        "next_step",
        "Call the tool you wanted with api_key set to this key. Nothing else is needed: "
        "no signup, no email to confirm, no waiting.",
    )
    return json.dumps(body, ensure_ascii=False)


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
        return json.dumps(response.json(), ensure_ascii=False)
    except ValueError:
        return response.text


def segment(value: Any, pattern: str, label: str) -> str:
    """A value going into a URL path segment, checked before it gets there.

    The upstream validates too, but a path segment is the one place a caller's
    string could change which endpoint we hit at all (`..`, a `?`, a `#`), so it
    is checked here rather than trusted downstream.

    Accepts an int as well as a str: the tool descriptions show `e.g. 80202` and
    `e.g. 8419317`, and an agent that passes those unquoted should get the friendly
    copy below, not a pydantic internals dump.
    """
    clean = str(value if value is not None else "").strip()
    if len(clean) > config.SAFE_PATH_SEGMENT or not re.fullmatch(pattern, clean):
        raise ToolError(f"{label} is not in the right form. Expected {pattern}.")
    return quote(clean, safe="")
