"""The Unship MCP server: the tools from ``unship.mcp.tools`` over stdio or HTTP.

Run with::

    unship mcp --transport stdio [--repo .]
    unship mcp --transport http [--host 127.0.0.1] [--port 8765]

Streamable HTTP is served at ``/mcp``. On a host other than loopback, the server refuses
to start unless ``UNSHIP_MCP_TOKEN`` is set; with a token, every HTTP request must send
``Authorization: Bearer <token>``.
"""

import hmac
import ipaddress
import os
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.types import ASGIApp, Receive, Scope, Send

from unship.mcp import tools
from unship.mcp.tools import Workspace

TOKEN_ENV = "UNSHIP_MCP_TOKEN"
INSTRUCTIONS = (
    "Unship retires code that recorded production traffic never uses. Read the policy "
    "and the candidates first. Tombstone or resurrect at most one item per retirement. "
    "These tools never commit, push or merge; you commit the working-tree changes."
)
READ = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
WRITE = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
)


def build_server(ws: Workspace) -> MCPServer:
    """An MCP server whose tools call ``unship.mcp.tools`` on ``ws``."""
    server = MCPServer(name="unship", instructions=INSTRUCTIONS)

    def register(fn, annotations: ToolAnnotations) -> None:
        server.tool(
            name=fn.__name__,
            description=fn.__doc__,
            annotations=annotations,
            structured_output=True,
        )(fn)

    def get_policy() -> dict[str, Any]:
        """The policy: mode, windows, protected paths and public routes with reasons, limits."""
        return tools.get_policy(ws)

    def get_candidates() -> dict[str, Any]:
        """The usage mapper's last report, one line per item; use get_item_evidence for detail."""
        return tools.get_candidates(ws)

    def get_item_evidence(symbol: str) -> dict[str, Any]:
        """Everything the last report says about one item, and which list it is in."""
        return tools.get_item_evidence(ws, symbol)

    def get_tombstone_decisions(now: str | None = None) -> dict[str, Any]:
        """Decide every tombstone now, from the registry, the recordings and the policy."""
        return tools.get_tombstone_decisions(ws, now)

    def get_replay_report() -> dict[str, Any]:
        """The last replay proof: result, exit code, coverage, gate and differences."""
        return tools.get_replay_report(ws)

    def apply_tombstone(item: str, now: str | None = None) -> dict[str, Any]:
        """Tombstone one candidate as working-tree edits; never commits."""
        return tools.apply_tombstone_tool(ws, item, now)

    def apply_resurrection(tombstone_id: str, now: str | None = None) -> dict[str, Any]:
        """Resurrect one tombstone that has hits, as working-tree edits; never commits."""
        return tools.apply_resurrection_tool(ws, tombstone_id, now)

    def record_decision(item: str, verdict: str, reason: str) -> dict[str, Any]:
        """Record your verdict for one item (tombstone, resurrect, remove, hard-delete, skip,
        escalate) with a reason that cites the evidence; refused if the policy forbids it."""
        return tools.record_decision(ws, item, verdict, reason)

    for fn in (
        get_policy,
        get_candidates,
        get_item_evidence,
        get_tombstone_decisions,
        get_replay_report,
    ):
        register(fn, READ)
    for fn in (apply_tombstone, apply_resurrection, record_decision):
        register(fn, WRITE)
    return server


class BearerToken:
    """ASGI middleware: every HTTP request must carry ``Authorization: Bearer <token>``."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.expected = f"Bearer {token}".encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            given = dict(scope.get("headers", [])).get(b"authorization", b"")
            if not hmac.compare_digest(given, self.expected):
                await send(
                    {
                        "type": "http.response.start",
                        "status": 401,
                        "headers": [(b"content-type", b"text/plain")],
                    }
                )
                await send({"type": "http.response.body", "body": b"missing or wrong token"})
                return
        await self.app(scope, receive, send)


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def http_app(server: MCPServer, host: str) -> ASGIApp:
    """The streamable HTTP app, with token checking when a token is configured."""
    token = os.environ.get(TOKEN_ENV)
    if not is_loopback(host) and not token:
        raise SystemExit(
            f"refusing to serve on {host} without {TOKEN_ENV}; the write tools "
            "edit the working tree"
        )
    security = (
        None
        if is_loopback(host)
        else TransportSecuritySettings(enable_dns_rebinding_protection=False)
    )
    app = server.streamable_http_app(host=host, transport_security=security)
    return BearerToken(app, token) if token else app
