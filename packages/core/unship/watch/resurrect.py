"""Resurrect tombstoned code that was called: remove the tombstone, mark it keep, explain.

Run with::

    unship resurrect --recordings recordings --all-hit \\
        [--out var/unship/resurrect.md]

A resurrected item is marked ``unship: keep`` and is never proposed again.
"""

import argparse
import ast
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from unship import audit
from unship.analyze.evidence import load_events
from unship.analyze.static_graph import analyze
from unship.policy import Project, load_policy
from unship.retire.remove import tidy_header
from unship.retire.tombstone import load_registry, write_registry


class ResurrectError(Exception):
    """The tombstone cannot be resurrected."""


def hit_evidence(events: list[dict[str, Any]], ident: str) -> dict[str, Any]:
    """What the recordings say about calls to one tombstone."""
    requests = {(e["instance"], e["seq"]): e for e in events if e["type"] == "unship.request"}
    hits = sorted(
        (e for e in events if e["type"] == "unship.tombstone_hit" and e["id"] == ident),
        key=lambda e: e["ts"],
    )
    callers = set()
    for hit in hits:
        request = requests.get((hit["instance"], hit.get("seq")))
        if request and request.get("principal"):
            callers.add(request["principal"][:8])
    return {
        "hits": len(hits),
        "first": hits[0]["ts"] if hits else None,
        "last": hits[-1]["ts"] if hits else None,
        "routes": sorted({f"{h['method']} {h['route']}" for h in hits if h.get("route")}),
        "callers": sorted(callers),  # principal hash prefixes only
        "instances": len({h["instance"] for h in hits}),
    }


def resurrect(
    repo: Path, ident: str, evidence: dict[str, Any], now: datetime, project: Project
) -> dict[str, Any]:
    """Remove the tombstone for ``ident``, add the keep marker, drop the registry entry."""
    registry = load_registry(repo, project)
    entry = registry.pop(ident, None)
    if entry is None:
        raise ResurrectError(f"no tombstone with id {ident!r}")
    if not evidence["hits"]:
        raise ResurrectError(f"{ident} has no recorded hits; nothing to resurrect")
    model = analyze(repo, project)
    since = entry["since"][:10]
    count = "1 hit" if evidence["hits"] == 1 else f"{evidence['hits']} hits"
    marker = f"# unship: keep (resurrected {now.date()}: {count} after tombstoning on {since})"
    for symbol in entry["symbols"]:
        path = repo / model.functions[symbol].file
        _restore(path, symbol.split(":")[1], ident, marker, project.tombstone_import)
    write_registry(repo, project, registry)
    return {
        "id": ident,
        **entry,
        "evidence": evidence,
        "resurrected": now.isoformat(timespec="seconds"),
        "marker": marker,
    }


def _restore(path: Path, qualname: str, ident: str, marker: str, import_line: str) -> None:
    lines = path.read_text().splitlines(keepends=True)
    decorator = f'@tombstoned("{ident}")'
    lines = [line for line in lines if line.strip() != decorator]
    tree = ast.parse("".join(lines))
    node = _find(tree, qualname)
    first = min([d.lineno for d in node.decorator_list] + [node.lineno])
    indent = lines[node.lineno - 1][: node.col_offset]
    lines.insert(first - 1, f"{indent}{marker}\n")
    text = "".join(lines)
    if "@tombstoned(" not in text:
        text = text.replace(import_line + "\n", "")
    path.write_text(text)
    tidy_header(path)


def _find(tree: ast.Module, qualname: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    body, parts = tree.body, qualname.split(".")
    for depth, name in enumerate(parts):
        match = next((n for n in body if getattr(n, "name", None) == name), None)
        if match is None:
            break
        if depth == len(parts) - 1:
            return match
        body = match.body
    raise ResurrectError(f"cannot find def {qualname}")


def reported_hit(data: dict[str, Any]) -> dict[str, Any]:
    """The evidence of a hit that the running app reported itself, without a recording."""
    return {
        "hits": max(1, int(data.get("hits", 1))),
        "first": data.get("first"),
        "last": data.get("last"),
        "routes": data.get("routes", []),
        "callers": [],
        "instances": 1,
    }


def explanation(summary: dict[str, Any]) -> str:
    """Text for the retirement issue, in Simplified Technical English."""
    ev = summary["evidence"]
    times = "once" if ev["hits"] == 1 else f"{ev['hits']} times"
    details = []
    if ev["first"]:
        details.append(f"The first call was at {ev['first']}.")
    if ev["callers"]:
        details.append(f"Different callers: {len(ev['callers'])}.")
    if ev["routes"]:
        details.append(f"The calls came through {', '.join(ev['routes'])}.")
    return "\n".join(
        [
            f"## Resurrected: `{summary['item']}`",
            "",
            f"Unship tombstoned `{summary['item']}` on {summary['since']} in {summary['mode']} "
            "mode.",
            f"The running application then called it {times}.",
            *details,
            "Unship removed the tombstone. The code works as before.",
            "Unship added this marker, so the code is never proposed again:",
            "",
            f"    {summary['marker']}",
            "",
            "Why the observation window missed it: the code had no calls in that window, so it "
            "looked unused. The tombstone phase exists to catch this case.",
            "",
        ]
    )


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description="Resurrect tombstoned code that was called.")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--id", help="tombstone id")
    target.add_argument("--all-hit", action="store_true", help="every tombstone with hits")
    parser.add_argument("--recordings", type=Path, default=Path("recordings"))
    parser.add_argument("--repo", type=Path, default=Path("."))
    parser.add_argument(
        "--policy", type=Path, default=None, help="default: <repo>/.unship/policy.yml"
    )
    parser.add_argument("--now", type=datetime.fromisoformat, default=None)
    parser.add_argument("--out", type=Path, default=None, help="write the issue text here")
    args = parser.parse_args(argv)
    project = load_policy(args.policy or args.repo / ".unship/policy.yml").project
    events = load_events(args.recordings)
    now = args.now or datetime.now(UTC)
    ids = (
        [args.id]
        if args.id
        else sorted(i for i in load_registry(args.repo, project) if hit_evidence(events, i)["hits"])
    )
    texts = []
    for ident in ids:
        try:
            summary = resurrect(args.repo, ident, hit_evidence(events, ident), now, project)
            texts.append(explanation(summary))
            data = {"id": ident, "hits": summary["evidence"]["hits"]}
            audit.append(args.repo, "resurrect", summary["item"], audit.default_actor(), None, data)
        except ResurrectError as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
    text = "\n".join(texts) or "No tombstone has hits.\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
