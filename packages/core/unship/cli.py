"""The ``unship`` command: one entry point for every stage.

Each subcommand hands the rest of the command line to its stage's own parser, so
``unship scan --help`` shows the options of the usage mapper.
"""

import importlib
import sys

COMMANDS = {
    "scan": ("unship.analyze.candidates", "map recorded usage to retirement candidates"),
    "record": ("unship.collect.recordings", "obtain recordings for a CI job"),
    "tombstone": ("unship.retire.tombstone", "tombstone one candidate"),
    "retire": ("unship.pipeline", "retire one item: change, pull request, proof, merge"),
    "merge": ("unship.pipeline", "merge a proven retirement that a human approved"),
    "restore": ("unship.pipeline", "restore tombstoned code through a pull request"),
    "prove": ("unship.prove.replay", "replay recorded traffic against two commits"),
    "resurrect": ("unship.watch.resurrect", "restore tombstoned code that was called"),
    "tools": ("unship.mcp.cli", "run one Unship tool and print its JSON result"),
    "mcp": ("unship.mcp.__main__", "serve the Unship tools over MCP"),
    "audit": ("unship.audit", "check that the audit trail is intact"),
}


def usage() -> str:
    """The top-level help text."""
    width = max(map(len, COMMANDS))
    lines = ["usage: unship <command> [options]", "", "commands:"]
    lines += [f"  {name:<{width}}  {text}" for name, (_, text) in COMMANDS.items()]
    return "\n".join(lines)


def module_commands(module: object) -> tuple[str, ...]:
    """Subcommands that share one module; it gets the subcommand name as its first argument."""
    return getattr(module, "SUBCOMMANDS", ())


def main(argv: list[str] | None = None) -> int:
    """Run one subcommand and return its exit code."""
    args = sys.argv[1:] if argv is None else argv
    if not args or args[0] in ("-h", "--help"):
        print(usage())
        return 0
    command, rest = args[0], args[1:]
    if command not in COMMANDS:
        print(f"unship: unknown command {command!r}\n\n{usage()}", file=sys.stderr)
        return 2
    module = importlib.import_module(COMMANDS[command][0])
    sys.argv = [f"unship {command}", *rest]
    if command in module_commands(module):
        rest = [command, *rest]
    return module.main(rest) or 0


if __name__ == "__main__":
    sys.exit(main())
