"""``python -m unship.mcp``: run the Unship MCP server over stdio or streamable HTTP."""

import argparse

import uvicorn

from unship.mcp.cli import workspace_arguments, workspace_from
from unship.mcp.server import build_server, http_app


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Unship MCP server.")
    parser.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    workspace_arguments(parser)
    args = parser.parse_args(argv)
    server = build_server(workspace_from(args))
    if args.transport == "stdio":
        server.run("stdio")
    else:
        uvicorn.run(
            http_app(server, args.host), host=args.host, port=args.port, log_level="warning"
        )


if __name__ == "__main__":
    main()
