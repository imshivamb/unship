"""Readable replay results: per-response changes and the markdown report for the pull request."""

import difflib
from typing import Any

MAX_CHANGES = 8
MAX_EXAMPLES_PER_ROUTE = 3


def body_changes(base: tuple[str, Any], head: tuple[str, Any]) -> list[str]:
    """Human-readable differences between two normalized bodies, base -> head."""
    base_kind, base_value = base
    head_kind, head_value = head
    if base_kind == head_kind == "json":
        changes: list[str] = []
        _json_changes(base_value, head_value, "$", changes)
        return changes[:MAX_CHANGES] + (
            [f"... {len(changes) - MAX_CHANGES} more"] if len(changes) > MAX_CHANGES else []
        )
    if base_kind == head_kind == "text":
        lines = list(
            difflib.unified_diff(
                base_value.splitlines(), head_value.splitlines(), "base", "head", lineterm="", n=1
            )
        )
        return lines[: MAX_CHANGES * 2]
    if base_value == head_value:
        return []
    return [f"body: {base_kind} -> {head_kind}"]


def _json_changes(a: Any, b: Any, path: str, out: list[str]) -> None:
    if isinstance(a, dict) and isinstance(b, dict):
        for key in sorted(set(a) | set(b)):
            if key not in b:
                out.append(f"{path}.{key}: removed (was {_short(a[key])})")
            elif key not in a:
                out.append(f"{path}.{key}: added ({_short(b[key])})")
            else:
                _json_changes(a[key], b[key], f"{path}.{key}", out)
    elif isinstance(a, list) and isinstance(b, list) and _ids(a) and _ids(b):
        _list_of_records_changes(a, b, path, out)
    elif isinstance(a, list) and isinstance(b, list):
        for i in range(max(len(a), len(b))):
            if i >= len(b):
                out.append(f"{path}[{i}]: removed (was {_short(a[i])})")
            elif i >= len(a):
                out.append(f"{path}[{i}]: added ({_short(b[i])})")
            else:
                _json_changes(a[i], b[i], f"{path}[{i}]", out)
    elif a != b:
        out.append(f"{path}: {_short(a)} -> {_short(b)}")


def _ids(items: list[Any]) -> list[Any] | None:
    """The ``id`` of every item, if the list holds records that all have one."""
    if items and all(isinstance(i, dict) and "id" in i for i in items):
        return [i["id"] for i in items]
    return None


def _list_of_records_changes(a: list[dict], b: list[dict], path: str, out: list[str]) -> None:
    """Report order and membership by id, then content changes per id."""
    a_ids, b_ids = _ids(a), _ids(b)
    if a_ids != b_ids:
        label = (
            "same items, new order"
            if sorted(map(str, a_ids)) == sorted(map(str, b_ids))
            else "items changed"
        )
        out.append(f"{path}: {label}: ids {_short(a_ids, 80)} -> {_short(b_ids, 80)}")
    b_by_id = {item["id"]: item for item in b}
    for item in a:
        if item["id"] in b_by_id:
            _json_changes(item, b_by_id[item["id"]], f"{path}[id={item['id']}]", out)


def _short(value: Any, limit: int = 60) -> str:
    if isinstance(value, dict):
        text = f"{{{len(value)} keys}}"
    elif isinstance(value, list) and all(isinstance(v, int | str) for v in value):
        text = repr(value)  # short id lists are the useful part of an order change
    elif isinstance(value, list):
        text = f"[{len(value)} items]"
    else:
        text = repr(value)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def headline(report: dict[str, Any]) -> str:
    """One line that always carries the coverage, never a bare difference count."""
    result = report.get("result")
    if result == "replay_error":
        return "**Replay error**: the replay could not run, so it proves nothing."
    if "coverage" not in report:
        return f"**Gate failed**: {report.get('error', '').splitlines()[0]}"
    cov = report["coverage"]
    skipped = sum(cov["skipped"].values())
    reasons = ", ".join(f"{n} {r}" for r, n in cov["skipped"].items())
    diffs = len(report["diffs"])
    return (
        f"**{diffs} behavior difference{'s' if diffs != 1 else ''}** across {cov['replayed']} "
        f"replayed requests, covering {cov['live_routes_hit']}/{cov['live_routes']} live routes; "
        f"{skipped} skipped" + (f" ({reasons})" if reasons else "") + "."
    )


def render_markdown(report: dict[str, Any]) -> str:
    """The replay report for the pull request."""
    base, head = report.get("base", {}), report.get("head", {})
    verdict = {"pass": "PASS", "gate_failed": "GATE FAILED", "replay_error": "REPLAY ERROR"}
    lines = [
        f"# Replay proof: {verdict.get(report.get('result'), '?')}",
        "",
        headline(report),
        "",
        f"- Base: `{base.get('ref')}` {base.get('sha', '')[:12]}",
        f"- Head: `{head.get('ref')}` {head.get('sha', '')[:12]}",
        f"- Environment: {report.get('env')}; exit code {report.get('exit_code')}",
    ]
    if "error" in report:
        lines += ["", "## Error", "", "```", report["error"][:3000], "```"]
    if "coverage" in report:
        cov, gate = report["coverage"], report["gate"]
        lines += [
            "",
            "## Coverage",
            "",
            "| Recorded | Replayed | Skipped | Live routes hit |",
            "| --- | --- | --- | --- |",
            f"| {cov['recorded']} | {cov['replayed']} | {sum(cov['skipped'].values())} | "
            f"{cov['live_routes_hit']}/{cov['live_routes']} |",
            "",
        ]
        for reason, count in cov["skipped"].items():
            lines.append(f"- Skipped, {reason}: {count}")
        for route in cov["missed_routes"]:
            lines.append(f"- Live route not replayed: `{route}`")
        lines += [
            f"- Gate: at most {gate['replay_max_diffs']} differences and at least "
            f"{gate['replay_min_live_route_coverage']:.0%} live route coverage "
            f"(from the base commit's policy): {'passed' if gate['passed'] else 'failed'}",
            "",
            "## Differences",
            "",
        ]
        lines += _diff_sections(report["diffs"]) or ["None."]
    if report.get("fidelity_mismatches"):
        lines += ["", "## Baseline did not match the recording", ""]
        lines += [
            f"- {m['order']} `{m['method']} {m['path']}`: recorded "
            f"{m['recorded_status']}, base {m['base_status']}"
            for m in report["fidelity_mismatches"]
        ]
    return "\n".join(lines) + "\n"


def _diff_sections(diffs: list[dict[str, Any]]) -> list[str]:
    by_route: dict[str, list[dict[str, Any]]] = {}
    for diff in diffs:
        by_route.setdefault(f"{diff['method']} {diff['route']}", []).append(diff)
    lines = []
    for route in sorted(by_route):
        entries = by_route[route]
        lines += [f"### `{route}`: {len(entries)} request{'s' if len(entries) != 1 else ''}", ""]
        for diff in entries[:MAX_EXAMPLES_PER_ROUTE]:
            before, after = diff["status"]
            lines.append(f"- Request {diff['order']} `{diff['path']}`: status {before} -> {after}")
            lines += [f"  - `{change}`" for change in diff["changes"]]
        if len(entries) > MAX_EXAMPLES_PER_ROUTE:
            lines.append(f"- ... {len(entries) - MAX_EXAMPLES_PER_ROUTE} more on this route")
        lines.append("")
    return lines
