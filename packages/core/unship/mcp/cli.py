"""The same seven tools as a command line, printing the same JSON as the MCP server.

Fallback for MCP clients on an older protocol version. Run with::

    unship tools [--repo .] get_candidates
    unship tools get_item_evidence --symbol "GET /stats/digest-preview"
    unship tools apply_tombstone --item "GET /stats/year-in-review"
"""

import argparse
import json
import sys
from pathlib import Path

from unship.mcp.tools import TOOLS, Workspace

ARGUMENTS = {
    "get_item_evidence": ["symbol"],
    "get_tombstone_decisions": ["now"],
    "apply_tombstone": ["item", "now"],
    "apply_resurrection": ["tombstone_id", "now"],
    "record_decision": ["item", "verdict", "reason"],
}
REQUIRED = {"symbol", "item", "tombstone_id", "verdict", "reason"}


def dumps(result: dict) -> str:
    """The canonical JSON text of a tool result."""
    return json.dumps(result, indent=2, sort_keys=True)


def workspace_arguments(parser: argparse.ArgumentParser) -> None:
    """Options shared with the MCP server: where the repo and the CI artifacts are."""
    parser.add_argument("--repo", type=Path, default=Path("."))
    parser.add_argument("--candidates", type=Path, default=None)
    parser.add_argument("--recordings", type=Path, default=None)
    parser.add_argument("--replay-report", type=Path, default=None)
    parser.add_argument("--policy", type=Path, default=None)


def workspace_from(args: argparse.Namespace) -> Workspace:
    return Workspace.at(
        args.repo,
        candidates=args.candidates,
        recordings=args.recordings,
        replay_report=args.replay_report,
        policy=args.policy,
    )


def main(argv: list[str] | None = None) -> int:
    """Run one tool; exit 0 when ``ok`` is true, 1 for a refusal."""
    parser = argparse.ArgumentParser(description="Unship tools (same JSON as the MCP server).")
    workspace_arguments(parser)
    tools = parser.add_subparsers(dest="tool", required=True)
    for name in TOOLS:
        sub = tools.add_parser(name, help=(TOOLS[name].__doc__ or "").splitlines()[0])
        for arg in ARGUMENTS.get(name, []):
            sub.add_argument(f"--{arg.replace('_', '-')}", dest=arg, required=arg in REQUIRED)
    args = parser.parse_args(argv)
    kwargs = {
        a: getattr(args, a) for a in ARGUMENTS.get(args.tool, []) if getattr(args, a) is not None
    }
    result = TOOLS[args.tool](workspace_from(args), **kwargs)
    print(dumps(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
