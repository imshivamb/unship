"""Apply a tombstone to a usage-map candidate as a normal code change.

Run with::

    unship tombstone --evidence var/unship/evidence.json \\
        --item "GET /stats/year-in-review" [--out var/unship/tombstone.md]

Endpoints and helper functions are tombstoned first. Dependencies, the stale flag and the
Dockerfile are removed directly, because replay and the head-startup check prove those
changes. The edits land in the working tree; the agent or CI commits them.
"""

import argparse
import ast
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from unship import audit
from unship.analyze.static_graph import analyze
from unship.evidence import items_with
from unship.policy import Project, load_policy

DIRECT_KINDS = ("dependency", "flag", "image")
PHASE_RULE = (
    "Endpoints and helper functions are tombstoned first; dependencies, the stale flag and "
    "the Dockerfile are removed directly, because replay and the head-startup check prove "
    "those changes."
)


class TombstoneError(Exception):
    """The item cannot be tombstoned."""


def tombstone_id(symbol: str) -> str:
    """A readable id that stays the same for the same item."""
    return "ts-" + re.sub(r"[^a-z0-9]+", "-", symbol.lower()).strip("-")


def load_registry(repo: Path, project: Project) -> dict[str, dict[str, Any]]:
    """The tombstone registry: tombstone id -> entry."""
    path = repo / project.tombstone_registry
    return json.loads(path.read_text()) if path.exists() else {}


def write_registry(repo: Path, project: Project, registry: dict[str, dict[str, Any]]) -> None:
    """Write the registry with stable key order."""
    path = repo / project.tombstone_registry
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(registry, indent=2, sort_keys=True) + "\n")


def apply_tombstone(
    repo: Path,
    document: dict[str, Any],
    item: str,
    mode: str,
    now: datetime,
    grace_days: float,
    project: Project,
) -> dict[str, Any]:
    """Decorate the item's code with ``@tombstoned`` and add its registry entry."""
    candidate = next((c for c in items_with(document, "candidate") if c["symbol"] == item), None)
    if candidate is None:
        raise TombstoneError(f"{item!r} is not a current candidate")
    if candidate["kind"] in DIRECT_KINDS:
        raise TombstoneError(f"{item!r} is a {candidate['kind']}: {PHASE_RULE}")
    if candidate.get("phase") == "hard-delete":
        raise TombstoneError(f"{item!r} has passed its grace period; delete it instead")
    registry = load_registry(repo, project)
    if any(entry["item"] == item for entry in registry.values()):
        raise TombstoneError(f"{item!r} is already tombstoned")

    model = analyze(repo, project)
    if candidate["kind"] == "endpoint":
        targets = [candidate["evidence"]["handler"]]
    elif item.endswith(":*"):
        module = item[:-2]
        targets = sorted(f.symbol for f in model.functions_in(module) if "." not in f.qualname)
    else:
        targets = [item]
    ident = tombstone_id(item)
    for symbol in targets:
        _decorate(
            repo / model.functions[symbol].file,
            symbol.split(":")[1],
            ident,
            project.tombstone_import,
            {Path(source).name for source in project.source},
        )
    registry[ident] = {
        "item": item,
        "kind": candidate["kind"],
        "symbols": targets,
        "mode": mode,
        "since": now.isoformat(timespec="seconds"),
        "reason": "no requests and no calls in the observation window "
        f"{document['window']['start']} to {document['window']['end']}",
    }
    write_registry(repo, project, registry)
    grace_ends = now.timestamp() + grace_days * 86400
    return {
        "id": ident,
        **registry[ident],
        "grace_ends": datetime.fromtimestamp(grace_ends, UTC).isoformat(timespec="seconds"),
    }


def _decorate(
    path: Path, qualname: str, ident: str, import_line: str, first_party: set[str]
) -> None:
    lines = path.read_text().splitlines(keepends=True)
    node = _find_def(ast.parse("".join(lines)), qualname)
    indent = lines[node.lineno - 1][: node.col_offset]
    lines.insert(node.lineno - 1, f'{indent}@tombstoned("{ident}")\n')
    text = "".join(lines)
    if import_line not in text:
        text = _add_import(text, import_line, first_party)
    path.write_text(text)


def _find_def(tree: ast.Module, qualname: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    parts = qualname.split(".")
    body = tree.body
    for depth, name in enumerate(parts):
        for node in body:
            is_last = depth == len(parts) - 1
            kinds = (ast.FunctionDef, ast.AsyncFunctionDef) if is_last else (ast.ClassDef,)
            if isinstance(node, kinds) and node.name == name:
                if is_last:
                    return node
                body = node.body
                break
        else:
            break
    raise TombstoneError(f"cannot find def {qualname}")


def _add_import(text: str, import_line: str, first_party: set[str]) -> str:
    """Insert ``import_line`` where an isort-style sorter would put it: in sorted order in
    its section (standard library, third party or first party), or as a new section."""
    target = ast.parse(import_line).body[0]
    if not isinstance(target, ast.ImportFrom) or not target.module:
        raise TombstoneError(f"the tombstone import must be 'from X import Y': {import_line!r}")
    tree = ast.parse(text)
    imports = [n for n in tree.body if isinstance(n, ast.Import | ast.ImportFrom)]
    section = _section(target, first_party)
    same = [n for n in imports if _section(n, first_party) == section]
    froms = [n for n in same if isinstance(n, ast.ImportFrom)]
    later_sections = [n for n in imports if _section(n, first_party) > section]
    lines = text.splitlines(keepends=True)
    after = next((n for n in froms if (n.module or "") > target.module), None)
    if after is not None:
        lines.insert(after.lineno - 1, import_line + "\n")
    elif same:
        lines.insert((froms or same)[-1].end_lineno, import_line + "\n")
    elif later_sections:  # a new section just above the next one
        lines.insert(later_sections[0].lineno - 1, import_line + "\n\n")
    elif imports:  # a new section after the last one
        lines.insert(imports[-1].end_lineno, "\n" + import_line + "\n")
    else:
        lines.insert(0, import_line + "\n")
    return "".join(lines)


def _section(node: ast.Import | ast.ImportFrom, first_party: set[str]) -> int:
    """0 standard library, 1 third party, 2 first party."""
    if isinstance(node, ast.ImportFrom) and node.level:
        return 2
    name = (node.module or "") if isinstance(node, ast.ImportFrom) else node.names[0].name
    top = name.split(".")[0]
    if top in first_party:
        return 2
    return 0 if top in sys.stdlib_module_names else 1


def render(summary: dict[str, Any]) -> str:
    """The pull request section that explains the tombstone."""
    return "\n".join(
        [
            f"## Tombstone: `{summary['item']}`",
            "",
            f"- Id: `{summary['id']}`",
            f"- Mode: {summary['mode']}"
            + (
                " (keeps serving; every call is logged)"
                if summary["mode"] == "observe"
                else " (answers 410 Gone; every call is logged)"
            ),
            f"- Code: {', '.join(f'`{s}`' for s in summary['symbols'])}",
            f"- Evidence: {summary['reason']}",
            f"- Tombstoned at {summary['since']}; grace period ends {summary['grace_ends']}.",
            "- After the grace period with zero hits, the usage mapper proposes the hard delete.",
            f"- Any hit resurrects the code: `unship resurrect --id {summary['id']}`.",
            f"- Rule: {PHASE_RULE}",
            "",
        ]
    )


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description="Tombstone one usage-map candidate.")
    parser.add_argument("--evidence", type=Path, default=Path("var/unship/evidence.json"))
    parser.add_argument("--item", required=True, help="candidate symbol, e.g. 'GET /path'")
    parser.add_argument(
        "--policy", type=Path, default=None, help="default: <repo>/.unship/policy.yml"
    )
    parser.add_argument("--repo", type=Path, default=Path("."))
    parser.add_argument(
        "--mode",
        choices=["observe", "block"],
        default=None,
        help="override the policy's tombstones.mode",
    )
    parser.add_argument("--now", type=datetime.fromisoformat, default=None)
    parser.add_argument(
        "--out", type=Path, default=None, help="write the pull request section here"
    )
    args = parser.parse_args(argv)
    policy = load_policy(args.policy or args.repo / ".unship/policy.yml")
    try:
        summary = apply_tombstone(
            args.repo,
            json.loads(args.evidence.read_text()),
            args.item,
            args.mode or policy.tombstone_mode,
            args.now or datetime.now(UTC),
            policy.windows.grace.total_seconds() / 86400,
            policy.project,
        )
    except TombstoneError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    audit.append(
        args.repo,
        "tombstone",
        args.item,
        audit.default_actor(),
        audit.evidence_hash(args.evidence),
        {"id": summary["id"], "mode": summary["mode"]},
    )
    text = render(summary)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
