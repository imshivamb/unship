"""The Unship tools: thin wrappers over the existing modules, with no new logic.

Every tool returns ``{"ok": bool, "summary": str, "data": dict}``. A refusal is a normal
result with ``ok: false`` and the reason in the summary.

Safety rules:
- No tool commits, pushes, merges or calls a code host API. The only git call is the
  read-only ``git rev-parse HEAD`` for the staleness guard.
- Read tools have no side effects.
- Write tools edit the working tree only, and refuse: protected or escalated items,
  items that are removed directly, policy mode ``report-only``, and a candidates report
  computed on a commit other than the current HEAD.
"""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from unship.analyze.candidates import evaluate_tombstones, format_duration, head_commit
from unship.analyze.evidence import load_events
from unship.analyze.static_graph import analyze
from unship.policy import Policy, PolicyError, load_policy
from unship.prove.report import headline
from unship.retire.tombstone import (
    DIRECT_KINDS,
    PHASE_RULE,
    TombstoneError,
    apply_tombstone,
    load_registry,
    render,
)
from unship.watch.resurrect import ResurrectError, explanation, hit_evidence, resurrect

Result = dict[str, Any]


@dataclass(frozen=True)
class Workspace:
    """Where the tools find the repo and the artifacts CI produced."""

    repo: Path
    candidates: Path
    recordings: Path
    replay_report: Path
    policy: Path

    @classmethod
    def at(cls, repo: Path, **overrides: Path | None) -> "Workspace":
        repo = repo.resolve()
        defaults = {
            "candidates": repo / "var/unship/candidates.json",
            "recordings": repo / "recordings",
            "replay_report": repo / "var/unship/replay/replay-report.json",
            "policy": repo / ".unship/policy.yml",
        }
        return cls(repo=repo, **{k: overrides.get(k) or v for k, v in defaults.items()})


def _ok(summary: str, data: dict[str, Any]) -> Result:
    return {"ok": True, "summary": summary, "data": data}


def _refuse(summary: str, data: dict[str, Any] | None = None) -> Result:
    return {"ok": False, "summary": summary, "data": data or {}}


def _load_json(path: Path) -> dict[str, Any] | None:
    return json.loads(path.read_text()) if path.exists() else None


# -- read tools ----------------------------------------------------------------------------------


def get_policy(ws: Workspace) -> Result:
    """The policy: mode, windows, protected paths and public routes with reasons, limits."""
    try:
        policy = load_policy(ws.policy)
    except PolicyError as error:
        return _refuse(f"The policy file is not valid: {error}")
    data = {
        "mode": policy.mode,
        "windows": {
            name: format_duration(getattr(policy.windows, name))
            for name in ("observation", "recency", "grace")
        },
        "min_requests": policy.min_requests,
        "protected_paths": [{"glob": p.glob, "reason": p.reason} for p in policy.protected_paths],
        "public_routes": [
            {"route": f"{r.method} {r.path}", "reason": r.reason} for r in policy.public_routes
        ],
        "tombstone_mode": policy.tombstone_mode,
        "max_items_per_retirement": policy.max_items_per_retirement,
        "merge_criteria": dict(policy.merge_criteria.__dict__),
    }
    return _ok(
        f"Mode {policy.mode}; observation {data['windows']['observation']}, grace "
        f"{data['windows']['grace']}; {len(policy.protected_paths)} protected paths, "
        f"{len(policy.public_routes)} public routes; tombstone mode {policy.tombstone_mode}.",
        data,
    )


def get_candidates(ws: Workspace) -> Result:
    """The usage mapper's last report, one line per item; use get_item_evidence for detail."""
    report = _load_json(ws.candidates)
    if report is None:
        return _refuse(f"No candidates report at {_rel(ws, ws.candidates)}; run the usage mapper.")
    data = {
        "status": report["status"],
        "problems": report.get("problems", []),
        "commit": report.get("commit"),
        "generated_at": report["generated_at"],
        "window": report["window"],
        "windows": report["windows"],
        "candidates": [
            {
                "kind": c["kind"],
                "symbol": c["symbol"],
                "phase": c["phase"],
                "confidence": c["confidence"],
                "warnings": c["warnings"],
            }
            for c in report["candidates"]
        ],
        "escalated": [{"symbol": e["symbol"], "reason": e["reason"]} for e in report["escalated"]],
        "skipped": len(report["skipped"]),
        "tombstones": [
            {"id": t["id"], "item": t["item"], "decision": t["decision"]}
            for t in report.get("tombstones", [])
        ],
    }
    return _ok(
        f"Status {report['status']} at commit {str(report.get('commit'))[:12]}: "
        f"{len(report['candidates'])} candidates, {len(report['escalated'])} escalated, "
        f"{len(report['skipped'])} skipped, {len(data['tombstones'])} tombstones.",
        data,
    )


def get_item_evidence(ws: Workspace, symbol: str) -> Result:
    """Everything the last report says about one item, and which list it is in."""
    report = _load_json(ws.candidates)
    if report is None:
        return _refuse(f"No candidates report at {_rel(ws, ws.candidates)}; run the usage mapper.")
    found = _locate(report, symbol)
    if found is None:
        return _refuse(
            f"{symbol} is not in the last report; it is live or unknown.", {"symbol": symbol}
        )
    where, entry = found
    reason = entry.get("reason") or entry.get("decision") or entry.get("phase")
    return _ok(
        f"{symbol} is in {where} ({reason}).", {"symbol": symbol, "list": where, "entry": entry}
    )


def get_tombstone_decisions(ws: Workspace, now: str | None = None) -> Result:
    """Decide every tombstone now, from the registry, the recordings and the policy."""
    policy = load_policy(ws.policy)
    registry = load_registry(ws.repo, policy.project)
    events = load_events(ws.recordings) if ws.recordings.exists() else []
    moment = datetime.fromisoformat(now) if now else datetime.now(UTC)
    decisions = evaluate_tombstones(registry, events, policy.windows.grace, moment)
    counts: dict[str, int] = {}
    for d in decisions:
        counts[d["decision"]] = counts.get(d["decision"], 0) + 1
    shown = ", ".join(f"{n} {k}" for k, n in sorted(counts.items())) or "no tombstones"
    return _ok(
        f"{len(decisions)} tombstones: {shown}.",
        {"now": moment.isoformat(timespec="seconds"), "decisions": decisions},
    )


def get_replay_report(ws: Workspace) -> Result:
    """The last replay proof: result, exit code, coverage, gate and differences."""
    report = _load_json(ws.replay_report)
    if report is None:
        return _refuse(f"No replay report at {_rel(ws, ws.replay_report)}; run the replay prover.")
    data = {
        key: report.get(key)
        for key in ("result", "exit_code", "base", "head", "coverage", "gate", "error")
    }
    data["diff_count"] = len(report.get("diffs", []))
    data["diffs"] = report.get("diffs", [])[:20]
    data["headline"] = headline(report).replace("**", "")
    return _ok(
        f"Replay {report.get('result')} (exit {report.get('exit_code')}): {data['headline']}", data
    )


# -- write tools (working tree only) -------------------------------------------------------------


def apply_tombstone_tool(ws: Workspace, item: str, now: str | None = None) -> Result:
    """Tombstone one candidate as working-tree edits; never commits."""
    guard = _write_guard(ws)
    if isinstance(guard, dict):
        return guard
    policy, report = guard
    refusal = _refuse_item(report, item)
    if refusal:
        return refusal
    moment = datetime.fromisoformat(now) if now else datetime.now(UTC)
    try:
        summary = apply_tombstone(
            ws.repo,
            report,
            item,
            policy.tombstone_mode,
            moment,
            policy.windows.grace.total_seconds() / 86400,
            policy.project,
        )
    except TombstoneError as error:
        return _refuse(f"Refused: {error}", {"item": item})
    files = _changed_files(ws, policy, summary["symbols"])
    return _ok(
        f"Tombstoned {item} as {summary['id']} ({summary['mode']} mode) in the working tree: "
        f"{', '.join(files)}. Nothing is committed.",
        {"tombstone": summary, "changed_files": files, "mr_section": render(summary)},
    )


def apply_resurrection_tool(ws: Workspace, tombstone_id: str, now: str | None = None) -> Result:
    """Resurrect one tombstone that has hits, as working-tree edits; never commits."""
    guard = _write_guard(ws)
    if isinstance(guard, dict):
        return guard
    policy, _ = guard
    entry = load_registry(ws.repo, policy.project).get(tombstone_id)
    if entry is None:
        return _refuse(f"Refused: there is no tombstone {tombstone_id}.", {"id": tombstone_id})
    model = analyze(ws.repo, policy.project)
    for symbol in entry["symbols"]:
        reason = policy.protected_path_reason(model.functions[symbol].file)
        if reason:
            return _refuse(
                f"Refused: {symbol} is in a protected path ({reason}).", {"id": tombstone_id}
            )
    events = load_events(ws.recordings) if ws.recordings.exists() else []
    evidence = hit_evidence(events, tombstone_id)
    moment = datetime.fromisoformat(now) if now else datetime.now(UTC)
    try:
        summary = resurrect(ws.repo, tombstone_id, evidence, moment, policy.project)
    except ResurrectError as error:
        return _refuse(f"Refused: {error}", {"id": tombstone_id, "evidence": evidence})
    files = _changed_files(ws, policy, summary["symbols"])
    return _ok(
        f"Resurrected {summary['item']} after {evidence['hits']} hits; marked keep in the "
        f"working tree: {', '.join(files)}. Nothing is committed.",
        {"resurrection": summary, "changed_files": files, "issue_text": explanation(summary)},
    )


def _write_guard(ws: Workspace) -> Result | tuple[Policy, dict[str, Any]]:
    try:
        policy = load_policy(ws.policy)
    except PolicyError as error:
        return _refuse(f"Refused: the policy file is not valid: {error}")
    if policy.mode == "report-only":
        return _refuse("Refused: the policy mode is report-only, so Unship changes nothing.")
    report = _load_json(ws.candidates)
    if report is None:
        return _refuse(f"Refused: no candidates report at {_rel(ws, ws.candidates)}.")
    head = head_commit(ws.repo)
    if report.get("commit") is None or report.get("commit") != head:
        return _refuse(
            f"Refused: the candidates report was computed on commit "
            f"{str(report.get('commit'))[:12]}, but HEAD is {str(head)[:12]}. Run the usage "
            "mapper again on the current commit.",
            {"report_commit": report.get("commit"), "head": head},
        )
    return policy, report


def _refuse_item(report: dict[str, Any], item: str) -> Result | None:
    found = _locate(report, item)
    if found is None:
        return _refuse(f"Refused: {item} is not in the last report.", {"item": item})
    where, entry = found
    if where == "skipped":
        return _refuse(
            f"Refused: {item} is protected ({entry['reason']}: {entry['detail']}).",
            {"item": item, "reason": entry["reason"], "detail": entry["detail"]},
        )
    if where == "escalated":
        return _refuse(
            f"Refused: {item} is escalated to a human ({entry['detail']}).",
            {"item": item, "reason": entry["reason"], "detail": entry["detail"]},
        )
    if where == "candidates" and entry["kind"] in DIRECT_KINDS:
        return _refuse(
            f"Refused: {item} is a {entry['kind']}. {PHASE_RULE}",
            {"item": item, "kind": entry["kind"]},
        )
    if where != "candidates" or entry.get("symbol") != item:
        return _refuse(
            f"Refused: {item} is not a top-level candidate ({where}).",
            {"item": item, "list": where},
        )
    return None


def _locate(report: dict[str, Any], symbol: str) -> tuple[str, dict[str, Any]] | None:
    for entry in report.get("candidates", []):
        if entry["symbol"] == symbol or symbol in entry.get("includes", []):
            return "candidates", entry
    for name in ("escalated", "skipped"):
        for entry in report.get(name, []):
            module_star = entry["symbol"].endswith(":*") and symbol.startswith(entry["symbol"][:-1])
            if entry["symbol"] == symbol or module_star:
                return name, entry
    for entry in report.get("tombstones", []):
        if entry["item"] == symbol or entry["id"] == symbol:
            return "tombstones", entry
    return None


def _changed_files(ws: Workspace, policy: Policy, symbols: list[str]) -> list[str]:
    model = analyze(ws.repo, policy.project)
    files = {model.functions[s].file for s in symbols if s in model.functions}
    return sorted(files | {policy.project.tombstone_registry})


def _rel(ws: Workspace, path: Path) -> str:
    try:
        return str(path.relative_to(ws.repo))
    except ValueError:
        return str(path)


DECISION_FILE = "var/unship/decision.json"
VERDICTS = ("tombstone", "resurrect", "remove", "hard-delete", "skip", "escalate")
CHANGE_VERDICTS = ("tombstone", "resurrect", "remove", "hard-delete")


def record_decision(ws: Workspace, item: str, verdict: str, reason: str) -> Result:
    """Record the agent's verdict for one item, after checking it against report and policy."""
    if verdict not in VERDICTS:
        return _refuse(f"Refused: verdict must be one of {', '.join(VERDICTS)}.")
    if not reason.strip():
        return _refuse("Refused: a decision needs a reason that cites the evidence.")
    report = _load_json(ws.candidates)
    if report is None:
        return _refuse(f"Refused: no candidates report at {_rel(ws, ws.candidates)}.")
    if verdict in CHANGE_VERDICTS:
        guard = _write_guard(ws)
        if isinstance(guard, dict):
            return guard
        refusal = _refuse_decision(ws, report, item, verdict)
        if refusal:
            return refusal
    decision = {
        "item": item,
        "verdict": verdict,
        "reason": reason.strip(),
        "commit": report.get("commit"),
        "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    path = ws.repo / DECISION_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(decision, indent=2, sort_keys=True) + "\n")
    return _ok(f"Recorded: {verdict} {item}.", {"decision": decision, "file": DECISION_FILE})


def _refuse_decision(ws: Workspace, report: dict, item: str, verdict: str) -> Result | None:
    if verdict == "tombstone":
        return _refuse_item(report, item)
    if verdict == "resurrect":
        decisions = get_tombstone_decisions(ws)["data"]["decisions"]
        if not any(
            d["decision"] == "resurrect" and item in (d["id"], d["item"]) for d in decisions
        ):
            return _refuse(f"Refused: {item} is not a tombstone with hits.", {"item": item})
        return None
    phase = "remove" if verdict == "remove" else "hard-delete"
    found = _locate(report, item)
    if found is None or found[0] != "candidates" or found[1].get("symbol") != item:
        return _refuse(f"Refused: {item} is not a top-level candidate.", {"item": item})
    if found[1]["phase"] != phase:
        return _refuse(
            f"Refused: {item} is in phase {found[1]['phase']}, not {phase}.",
            {"item": item, "phase": found[1]["phase"]},
        )
    return None


TOOLS = {
    "get_policy": get_policy,
    "get_candidates": get_candidates,
    "get_item_evidence": get_item_evidence,
    "get_tombstone_decisions": get_tombstone_decisions,
    "get_replay_report": get_replay_report,
    "apply_tombstone": apply_tombstone_tool,
    "apply_resurrection": apply_resurrection_tool,
    "record_decision": record_decision,
}
READ_ONLY = {
    "get_policy",
    "get_candidates",
    "get_item_evidence",
    "get_tombstone_decisions",
    "get_replay_report",
}
