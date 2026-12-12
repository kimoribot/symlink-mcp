"""Offline test harness.

Two decisions here are load-bearing.

The upstream is a fake. Every Data API answer is one this file hands back, and
`test_no_network_is_reachable_from_the_tests` makes a real socket a failure rather
than a silent pass, so the suite cannot quietly start spending a stranger's quota.

The server runs for real. uvicorn serves the actual ASGI app on a loopback port in
its own thread, and the tests speak JSON-RPC to it over a socket. The alternative —
httpx's ASGITransport in process — skips the ASGI lifespan, and the streamable-HTTP
session manager needs its task group started by that lifespan; it also tears down
in a different task than it started in and dies on an anyio cancel scope. Running
the real server means the tests exercise the transport, the Host-header checks and
the startup path that a deploy actually takes.
"""
from __future__ import annotations

import json
import socket
import threading
import time

import httpx
import pytest

# Before app.main is imported: the server thread must never be able to reach the
# real API, and the client is built lazily, so setting it here is enough.
from app import config, upstream  # noqa: E402

FAKE_BASE = "https://upstream.test"


class FakeUpstream:
    """A stand-in for symlink.online that records what was asked."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.scripted: list[tuple[int, dict, dict]] = []
        self.default: tuple[int, dict, dict] = (
            200, {"data": {"ok": True}, "source": "fake", "license": "fake"}, {})

    def script(self, status: int, body: dict, headers: dict | None = None) -> None:
        """Queue one answer, consumed by the next call."""
        self.scripted.append((status, body, headers or {}))

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        status, body, headers = self.scripted.pop(0) if self.scripted else self.default
        return httpx.Response(status, json=body, headers=headers)

    def last(self) -> httpx.Request:
        return self.requests[-1]

    def reset(self) -> None:
        self.requests.clear()
        self.scripted.clear()
        self.default = (200, {"data": {"ok": True}, "source": "fake", "license": "fake"}, {})


STUB = FakeUpstream()
upstream._client = httpx.AsyncClient(
    transport=httpx.MockTransport(STUB.handler),
    base_url=FAKE_BASE,
    timeout=httpx.Timeout(5, connect=1),
)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture(scope="session")
def base_url():
    """Serve the real app on a loopback port for the whole session."""
    import uvicorn

    from app.main import app

    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    if not server.started:
        raise AssertionError("the MCP server did not start for the tests")
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=15)


class RpcClient:
    """Just enough MCP over streamable HTTP to drive the tests."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url
        self._id = 0
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> "RpcClient":
        self._client = httpx.AsyncClient(base_url=self.base_url, timeout=30)
        return self

    async def __aexit__(self, *exc) -> None:
        await self._client.aclose()

    async def rpc(self, method: str, params: dict | None = None, **headers) -> dict:
        self._id += 1
        body = {"jsonrpc": "2.0", "id": self._id, "method": method}
        if params is not None:
            body["params"] = params
        response = await self._client.post(
            "/mcp",
            json=body,
            headers={"Content-Type": "application/json",
                     "Accept": "application/json, text/event-stream", **headers},
        )
        assert response.status_code == 200, \
            f"{method} -> HTTP {response.status_code}: {response.text[:300]}"
        return _decode(response)

    async def tools(self) -> list[dict]:
        return (await self.rpc("tools/list"))["tools"]

    async def call(self, tool: str, arguments: dict | None = None, **headers) -> dict:
        result = await self.rpc("tools/call", {"name": tool, "arguments": arguments or {}}, **headers)
        text = "".join(c.get("text", "") for c in result.get("content", []) if c.get("type") == "text")
        return {"is_error": result.get("isError", False), "text": text, "raw": result}

    async def call_ok(self, tool: str, arguments: dict | None = None, **headers) -> dict:
        out = await self.call(tool, arguments, **headers)
        assert not out["is_error"], f"{tool} unexpectedly failed: {out['text'][:300]}"
        return out

    async def get(self, path: str) -> httpx.Response:
        return await self._client.get(path)


def _decode(response: httpx.Response) -> dict:
    """Accept either a JSON body or an SSE-framed one; the server can send both."""
    if "text/event-stream" in response.headers.get("content-type", ""):
        for line in response.text.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:].strip())
        raise AssertionError(f"no data frame in SSE response: {response.text[:300]}")
    payload = response.json()
    if "error" in payload:
        raise AssertionError(f"JSON-RPC error for {payload}: {str(payload['error'])[:300]}")
    return payload["result"]


@pytest.fixture(autouse=True)
def upstream_is_always_faked():
    """The suite's real network isolation, asserted before every test.

    A per-test socket block only protects its own test, so dropping the injection
    above would let every other test quietly call the live API with whatever key
    it passes — spending a stranger's 100/day quota and passing green. This runs
    for every test and cannot be forgotten.
    """
    transport = getattr(upstream._client, "_transport", None)
    assert isinstance(transport, httpx.MockTransport), (
        "the upstream client is not the fake; a test would reach the real symlink.online"
    )
    yield


@pytest.fixture
def fake() -> FakeUpstream:
    from app import counts

    STUB.reset()
    counts.reset()
    return STUB


@pytest.fixture
async def mcp(base_url):
    async with RpcClient(base_url) as client:
        yield client
