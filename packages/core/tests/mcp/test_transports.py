"""Real MCP client round trips over stdio and streamable HTTP, and CLI parity."""

import asyncio
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

import httpx2
import pytest
from mcp.client.client import Client
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters
from mcp.client.streamable_http import streamable_http_client

from repo_helpers import SHELF, free_port

# Asserts the seeded demo state in demo/seeded_cruft.md (see pyproject markers).
pytestmark = pytest.mark.ground_truth

READ_TOOLS = {
    "get_policy",
    "get_candidates",
    "get_item_evidence",
    "get_tombstone_decisions",
    "get_replay_report",
}
# Calls whose results do not depend on the time they run, for parity checks.
CALLS = [
    ("get_policy", {}),
    ("get_candidates", {}),
    ("get_item_evidence", {"symbol": "GET /stats/digest-preview"}),
    ("get_item_evidence", {"symbol": "app.routes.export:neutralize_formula"}),
    ("get_tombstone_decisions", {"now": "2026-10-06T12:00:00+00:00"}),
    ("get_replay_report", {}),
    ("apply_tombstone", {"item": "GET /admin/billing/invoices"}),  # refused: no side effect
]


def workspace_args(ws) -> list[str]:
    return ["--repo", str(ws.repo), "--recordings", str(ws.recordings)]


def cli(ws, tool: str, arguments: dict[str, str]) -> dict:
    flags = [x for key, value in arguments.items() for x in (f"--{key.replace('_', '-')}", value)]
    done = subprocess.run(
        [sys.executable, "-m", "unship.mcp.cli", *workspace_args(ws), tool, *flags],
        cwd=SHELF,
        capture_output=True,
        text=True,
    )
    return json.loads(done.stdout)


def stdio_params(ws) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        cwd=str(SHELF),
        args=["-m", "unship.mcp", "--transport", "stdio", *workspace_args(ws)],
    )


def test_stdio_round_trip_and_cli_parity(workspace) -> None:
    async def run() -> tuple[list, list[dict]]:
        async with Client(stdio_params(workspace)) as client:
            listed = (await client.list_tools()).tools
            results = [
                (await client.call_tool(name, args)).structured_content for name, args in CALLS
            ]
        return listed, results

    listed, results = asyncio.run(run())
    annotations = {tool.name: tool.annotations.read_only_hint for tool in listed}
    assert annotations == {
        **dict.fromkeys(READ_TOOLS, True),
        "apply_tombstone": False,
        "apply_resurrection": False,
        "record_decision": False,
    }
    for (name, args), result in zip(CALLS, results, strict=True):
        assert result == cli(workspace, name, args), name
    assert results[-1]["summary"].startswith("Refused: GET /admin/billing/invoices is protected")


def test_stdio_write_tool_changes_only_the_working_tree(writable) -> None:
    async def run() -> dict:
        async with Client(stdio_params(writable)) as client:
            result = await client.call_tool(
                "apply_tombstone", {"item": "GET /stats/year-in-review"}
            )
            return result.structured_content

    result = asyncio.run(run())
    assert result["ok"], result["summary"]
    assert "@tombstoned" in (writable.repo / "app/routes/stats.py").read_text()


class HttpServer:
    def __init__(self, ws, token: str | None, host: str = "127.0.0.1") -> None:
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}/mcp"
        env = {k: v for k, v in os.environ.items() if k != "UNSHIP_MCP_TOKEN"}
        if token:
            env["UNSHIP_MCP_TOKEN"] = token
        self.process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "unship.mcp",
                "--transport",
                "http",
                "--host",
                host,
                "--port",
                str(self.port),
                *workspace_args(ws),
            ],
            cwd=SHELF,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )

    def wait(self) -> "HttpServer":
        for _ in range(200):
            if self.process.poll() is not None:
                raise RuntimeError(self.process.stderr.read().decode())
            try:
                urllib.request.urlopen(self.url, timeout=1)
            except urllib.error.HTTPError:
                return self  # answering (401/405/406 are fine: the server is up)
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("MCP HTTP server did not start")

    def stop(self) -> None:
        self.process.terminate()
        self.process.wait(timeout=10)


async def http_calls(url: str, token: str | None, calls) -> list[dict]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with (
        httpx2.AsyncClient(headers=headers) as http,
        streamable_http_client(url, http_client=http) as streams,
        ClientSession(streams[0], streams[1]) as session,
    ):
        await session.initialize()
        return [(await session.call_tool(n, a)).structured_content for n, a in calls]


def test_http_round_trip_with_token_and_cli_parity(workspace) -> None:
    server = HttpServer(workspace, token="s3cret").wait()
    try:
        results = asyncio.run(http_calls(server.url, "s3cret", CALLS))
        unauthorized = urllib.request.Request(server.url, data=b"{}", method="POST")
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(unauthorized, timeout=5)
        assert error.value.code == 401
    finally:
        server.stop()
    for (name, args), result in zip(CALLS, results, strict=True):
        assert result == cli(workspace, name, args), name


def test_http_on_loopback_needs_no_token(workspace) -> None:
    server = HttpServer(workspace, token=None).wait()
    try:
        (policy,) = asyncio.run(http_calls(server.url, None, [("get_policy", {})]))
    finally:
        server.stop()
    assert policy["ok"] and policy["data"]["tombstone_mode"] == "observe"


def test_http_refuses_a_public_host_without_a_token(workspace) -> None:
    server = HttpServer(workspace, token=None, host="0.0.0.0")
    assert server.process.wait(timeout=20) != 0
    assert "refusing to serve on 0.0.0.0 without UNSHIP_MCP_TOKEN" in (
        server.process.stderr.read().decode()
    )
