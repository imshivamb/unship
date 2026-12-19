"""Usage mapper: recorded traffic + call counts + static references + policy -> candidates.

Run with::

    unship scan --recordings recordings --out var/unship \\
        [--now 2026-10-06T12:00:00+00:00] [--observation 20m] [--recency 0m] \\
        [--open-refs refs.json]

Every item ends up in exactly one place: ``candidates`` (safe to propose, with evidence and
a confidence), ``escalated`` (needs a human) or ``skipped`` (protected, with the reason).
Outputs are sorted so reports diff cleanly between runs.

Classification of a function that never ran in the window:
- protected path, keep marker, or reachable from a root outside HTTP -> skipped;
- referenced from live code only inside a flag branch config never selects -> candidate
  (it belongs to the flag's retirement);
- referenced from any other live code -> escalated: it is probably an error path or a
  fallback that the window did not exercise;
- in a module that uses dynamic dispatch -> escalated;
- otherwise -> candidate.

Tombstones (the registry at ``project.tombstones.registry``) are judged on their own
evidence, even when the window has too little traffic: any hit means resurrect; no hits
through a gap-free grace period means a hard-delete candidate; a telemetry gap keeps the
tombstone waiting, and a gap that lasts more than twice the grace period after it ends is
escalated to a human. Tombstoned code is never proposed again as a fresh candidate.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from unship import plugins
from unship.analyze.evidence import Evidence, Gap, build_evidence
from unship.analyze.git_history import introduced_by, line_changed_at
from unship.analyze.static_graph import PythonAnalyzer
from unship.evidence import FILE_NAME, build_document
from unship.model import Ref, StaticModel, mentioned_in_config
from unship.policy import Policy, load_policy, parse_duration
from unship.report import ReportError
from unship.retire.tombstone import PHASE_RULE

if TYPE_CHECKING:
    from unship.plugins import Analyzer

DIRECT_PHASE = {"dependency": "remove", "flag": "remove", "image": "remove"}

KIND_ORDER = {"endpoint": 0, "function": 1, "flag": 2, "dependency": 3, "image": 4}
BUILD_TOOLS = ("build-essential", "gcc", "g++", "make", "git", "curl", "vim", "libpq-dev")


@dataclass
class Item:
    kind: str
    symbol: str
    file: str
    line: int
    includes: list[str] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    functions: list[str] = field(default_factory=list)  # function symbols the item removes
    mentions: list[str] = field(default_factory=list)  # words that tie it to open issues/PRs


def format_duration(delta: timedelta) -> str:
    seconds = int(delta.total_seconds())
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds and seconds % size == 0:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


def map_usage(
    repo: Path,
    events: list[dict[str, Any]],
    policy: Policy,
    now: datetime,
    open_refs: list[dict[str, str]] = (),
    analyzer: "Analyzer | None" = None,
) -> dict[str, Any]:
    """Classify everything the analyzer finds in ``repo`` and return the candidates
    document. The default analyzer is the Python one."""
    window_start = now - policy.windows.observation
    evidence = build_evidence(events, window_start, now)
    result: dict[str, Any] = {
        "generated_at": now.isoformat(timespec="seconds"),
        "commit": head_commit(repo),
        "mode": policy.mode,
        "windows": {
            name: format_duration(getattr(policy.windows, name))
            for name in ("observation", "recency", "grace")
        },
        "window": {
            "start": window_start.isoformat(timespec="seconds"),
            "end": now.isoformat(timespec="seconds"),
        },
        "evidence": _evidence_summary(evidence, policy),
        "candidates": [],
        "escalated": [],
        "skipped": [],
    }
    problems = []
    if evidence.gaps:
        problems.append("telemetry gap in the observation window")
    if evidence.total_requests < policy.min_requests:
        problems.append(
            f"too little traffic: {evidence.total_requests} requests, "
            f"policy needs {policy.min_requests}"
        )
    result["status"] = "insufficient_evidence" if problems else "ok"
    result["problems"] = problems
    project = policy.project
    registry_path = repo / project.tombstone_registry
    registry = json.loads(registry_path.read_text()) if registry_path.exists() else {}
    tombstones = evaluate_tombstones(registry, events, policy.windows.grace, now)
    result["tombstones"] = tombstones
    if not problems:
        tombstoned = {s for entry in registry.values() for s in entry["symbols"]}
        model = (analyzer or PythonAnalyzer()).analyze(repo, project)
        _Classifier(repo, model, evidence, policy, now, list(open_refs), tombstoned).run(result)
        result["alive"] = _alive(model, evidence)
    result["candidates"] = sorted(
        result["candidates"]
        + [
            _hard_delete(t, project.tombstone_registry)
            for t in tombstones
            if t["decision"] == "hard-delete"
        ],
        key=lambda c: (KIND_ORDER[c["kind"]], c["symbol"]),
    )
    symbols = {t["item"]: t["symbols"] for t in tombstones}
    for candidate in result["candidates"]:
        candidate["origin"] = introduced_by(repo, *_birthplace(candidate, symbols))
    result["escalated"] = _sorted(
        result["escalated"]
        + [
            {
                "kind": t["kind"],
                "symbol": t["item"],
                "file": project.tombstone_registry,
                "line": 1,
                "reason": "tombstone-telemetry-gap",
                "detail": t["detail"],
            }
            for t in tombstones
            if t["decision"] == "escalate"
        ]
    )
    return result


def _birthplace(
    candidate: dict[str, Any], tombstoned: dict[str, list[str]]
) -> tuple[str | None, str]:
    """The text, and the file, whose first appearance in git is the candidate's birth."""
    kind, symbol, file = candidate["kind"], candidate["symbol"], candidate["file"]
    if kind == "image":
        return None, file
    if kind not in ("endpoint", "function"):
        return symbol, file
    code = tombstoned.get(symbol, [candidate["evidence"].get("handler", symbol)])[0]
    module, name = code.split(":")
    if symbol in tombstoned:  # the candidate points at the registry, not at the code
        file = f":(glob)**/{module.replace('.', '/')}.py"
    return (None if name == "*" else f"def {name.split('.')[-1]}("), file


def _alive(model: StaticModel, evidence: Evidence) -> list[dict[str, Any]]:
    """Routes with requests and functions with calls in the window: the usage that keeps
    code alive, so a lookup can say why a symbol must stay."""
    out = []
    for route in model.routes:
        count = evidence.requests.get((route.method, route.path), 0)
        if count:
            symbol = f"{route.method} {route.path}"
            detail = f"{count} requests in the observation window"
            out.append(_alive_entry("endpoint", symbol, route.file, route.line, detail, count, 0))
    for symbol, fn in model.functions.items():
        calls = evidence.calls.get(symbol, 0)
        if calls:
            detail = f"{calls} calls in the observation window"
            out.append(_alive_entry("function", symbol, fn.file, fn.line, detail, 0, calls))
    return out


def _alive_entry(kind, symbol, file, line, detail, requests, calls) -> dict[str, Any]:
    evidence = {"requests": requests} if kind == "endpoint" else {"calls": calls}
    return {
        "kind": kind,
        "symbol": symbol,
        "file": file,
        "line": line,
        "detail": detail,
        "evidence": evidence,
    }


def head_commit(repo: Path) -> str | None:
    """The commit the analysis ran on, so later steps can refuse a stale report."""
    result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else None


def evaluate_tombstones(
    registry: dict[str, dict[str, Any]],
    events: list[dict[str, Any]],
    grace: timedelta,
    now: datetime,
) -> list[dict[str, Any]]:
    """Decide each tombstone: resurrect, hard-delete, waiting or escalate."""
    out = []
    for ident in sorted(registry):
        entry = registry[ident]
        since = datetime.fromisoformat(entry["since"])
        watched_from = _watched_from(events, since, now)
        grace_ends = watched_from + grace
        hits = sorted(
            e["ts"]
            for e in events
            if e["type"] == "unship.tombstone_hit"
            and e["id"] == ident
            and datetime.fromisoformat(e["ts"]) >= since
        )
        gaps: list[Gap] = []
        if hits:
            decision = "resurrect"
            detail = f"{len(hits)} hits since {entry['since']}; first at {hits[0]}"
        elif now < grace_ends:
            decision = "waiting"
            detail = f"grace period ends {grace_ends.isoformat(timespec='seconds')}"
        else:
            gaps = build_evidence(events, watched_from, now).gaps
            if not gaps:
                decision = "hard-delete"
                detail = (
                    f"no hits from {entry['since']} to {now.isoformat(timespec='seconds')}"
                    ", with full recorder coverage"
                )
            else:
                shown = "; ".join(
                    f"{g.start.isoformat(timespec='seconds')} to "
                    f"{g.end.isoformat(timespec='seconds')} ({g.reason})"
                    for g in gaps
                )
                too_long = now - grace_ends > 2 * grace
                decision = "escalate" if too_long else "waiting"
                detail = (
                    "telemetry gap during grace"
                    + (
                        f" for more than twice the grace period ({format_duration(2 * grace)})"
                        if too_long
                        else ""
                    )
                    + f": {shown}"
                )
        out.append(
            {
                "id": ident,
                "item": entry["item"],
                "kind": entry["kind"],
                "symbols": entry["symbols"],
                "mode": entry["mode"],
                "since": entry["since"],
                "grace_ends": grace_ends.isoformat(timespec="seconds"),
                "hits": len(hits),
                "first_hit": hits[0] if hits else None,
                "decision": decision,
                "detail": detail,
                "gaps": [
                    {
                        "start": g.start.isoformat(timespec="seconds"),
                        "end": g.end.isoformat(timespec="seconds"),
                        "reason": g.reason,
                    }
                    for g in gaps
                ],
            }
        )
    return out


def _watched_from(events: list[dict[str, Any]], since: datetime, now: datetime) -> datetime:
    """When the grace period starts: the tombstone's date, or the first recorded run after it
    when nothing was running then (the tombstoned code was not deployed yet)."""
    runs = build_evidence(events, since, now).runs
    if any(r.started_at <= since <= r.ended_at for r in runs):
        return since
    return min((r.started_at for r in runs if since <= r.started_at <= now), default=since)


def _hard_delete(tombstone: dict[str, Any], registry: str) -> dict[str, Any]:
    return {
        "kind": tombstone["kind"],
        "symbol": tombstone["item"],
        "file": registry,
        "line": 1,
        "phase": "hard-delete",
        "confidence": "high",
        "caveats": [],
        "includes": [],
        "test_refs": [],
        "evidence": {
            "tombstone": tombstone["id"],
            "since": tombstone["since"],
            "grace_ends": tombstone["grace_ends"],
            "hits": 0,
            "detail": tombstone["detail"],
        },
        "warnings": [],
    }


def _evidence_summary(evidence: Evidence, policy: Policy) -> dict[str, Any]:
    return {
        "requests": evidence.total_requests,
        "min_requests": policy.min_requests,
        "routes_with_traffic": len(evidence.requests),
        "runs": [
            {
                "instance": r.instance,
                "started_at": r.started_at.isoformat(timespec="seconds"),
                "ended_at": r.ended_at.isoformat(timespec="seconds"),
                "clean_stop": r.clean,
                "still_running": r.still_running,
            }
            for r in evidence.runs
        ],
        "gaps": [
            {
                "start": g.start.isoformat(timespec="seconds"),
                "end": g.end.isoformat(timespec="seconds"),
                "reason": g.reason,
            }
            for g in evidence.gaps
        ],
    }


class _Classifier:
    def __init__(
        self,
        repo: Path,
        model: StaticModel,
        evidence: Evidence,
        policy: Policy,
        now: datetime,
        open_refs: list[dict[str, str]],
        tombstoned: set[str] = frozenset(),
    ) -> None:
        self.repo = repo
        self.tombstoned = tombstoned
        self.model = model
        self.evidence = evidence
        self.policy = policy
        self.now = now
        self.open_refs = open_refs
        self.calls = evidence.calls
        self.test_symbols, self.test_routes = model.test_symbols, model.test_routes
        self.flags_file = policy.project.flags_file
        flags_path = repo / self.flags_file if self.flags_file else None
        self.flags = (
            json.loads(flags_path.read_text()) if flags_path and flags_path.exists() else {}
        )
        self.handlers = {r.handler: r for r in model.routes}
        self.refs_to = self._expanded_refs()
        self.roots = self._static_roots()
        self.skipped: list[dict[str, Any]] = []
        self.escalated: list[dict[str, Any]] = []

    # -- references -------------------------------------------------------------------------

    def _expanded_refs(self) -> dict[str, list[Ref]]:
        """Target -> references, with class references expanded to the class's methods."""
        refs: dict[str, list[Ref]] = {}
        for ref in self.model.refs:
            targets = [ref.target, *self.model.classes.get(ref.target, [])]
            for target in targets:
                if target != ref.source:
                    refs.setdefault(target, []).append(ref)
        return refs

    def _static_roots(self) -> dict[str, str]:
        """Functions reachable outside HTTP traffic -> how they are reached."""
        why: dict[str, str] = {}
        queue: list[str] = []

        def add(symbol: str, reason: str) -> None:
            for target in [symbol, *self.model.classes.get(symbol, [])]:
                if target in self.model.functions and target not in why:
                    why[target] = reason
                    queue.append(target)

        for ref in self.model.refs:
            if ref.source.startswith("<module>:"):
                module = ref.source.split(":", 1)[1]
                if ref.main_block:
                    entry = self.model.entry_modules.get(module, "`__main__` block")
                    add(ref.target, f"entry point {module} ({entry})")
                else:
                    add(ref.target, f"module-level code of {module}")
        for symbol, reason in self.model.entry_functions.items():
            add(symbol, f"entry point ({reason})")
        while queue:
            source = queue.pop(0)
            for ref in self.model.refs:
                if ref.source == source:
                    add(ref.target, f"{why[source]} -> {source}")
        return why

    # -- classification -----------------------------------------------------------------------

    def run(self, result: dict[str, Any]) -> None:
        live = {s for s in self.model.functions if self.calls.get(s, 0) > 0}
        protected: set[str] = set()
        candidate_routes = self._routes(protected)
        dead, flag_refs = self._functions(live, protected)
        items = self._group(candidate_routes, dead, flag_refs)
        items += self._flags(flag_refs, live)
        items += self._dependencies(items, live | protected | set(self.roots))
        items += self._image()
        # Tombstoned code is judged in the tombstone section, never proposed again here.
        items = [i for i in items if not set(i.functions) & self.tombstoned]
        candidates = self._future_use_and_recency(items)
        result["candidates"] = sorted(
            (self._candidate(item) for item in candidates),
            key=lambda c: (KIND_ORDER[c["kind"]], c["symbol"]),
        )
        result["escalated"] = _sorted(self.escalated)
        result["skipped"] = _sorted(self._collapse_skipped())

    def _collapse_skipped(self) -> list[dict[str, Any]]:
        """One ``module:*`` entry when every function in a module is skipped the same way."""
        by_module: dict[str, list[dict[str, Any]]] = {}
        for entry in self.skipped:
            if entry["kind"] == "function":
                by_module.setdefault(self.model.functions[entry["symbol"]].module, []).append(entry)
        out = [e for e in self.skipped if e["kind"] != "function"]
        for module, entries in by_module.items():
            reasons = {(e["reason"], e["detail"]) for e in entries}
            whole = len(entries) == len(self.model.functions_in(module))
            if whole and len(reasons) == 1 and len(entries) > 1:
                reason, detail = reasons.pop()
                out.append(
                    {
                        "kind": "function",
                        "symbol": f"{module}:*",
                        "file": entries[0]["file"],
                        "line": 1,
                        "reason": reason,
                        "detail": detail,
                    }
                )
            else:
                out += entries
        return out

    def _skip(self, kind: str, symbol: str, file: str, line: int, reason: str, detail: str):
        self.skipped.append(
            {
                "kind": kind,
                "symbol": symbol,
                "file": file,
                "line": line,
                "reason": reason,
                "detail": detail,
            }
        )

    def _routes(self, protected: set[str]) -> list[Item]:
        candidates = []
        for route in self.model.routes:
            key = (route.method, route.path)
            symbol = f"{route.method} {route.path}"
            if self.evidence.requests.get(key, 0):
                continue
            handler = self.model.functions[route.handler]
            if reason := self.policy.public_route_reason(*key):
                self._skip("endpoint", symbol, route.file, route.line, "protected-public", reason)
            elif reason := self.policy.protected_path_reason(route.file):
                self._skip("endpoint", symbol, route.file, route.line, "protected-policy", reason)
            elif handler.keep_marker:
                self._skip(
                    "endpoint",
                    symbol,
                    route.file,
                    route.line,
                    "protected-keep-marker",
                    "`unship: keep` on the handler",
                )
            else:
                candidates.append(
                    Item(
                        "endpoint",
                        symbol,
                        route.file,
                        route.line,
                        functions=[route.handler],
                        mentions=[route.path, handler.qualname],
                    )
                )
                continue
            protected.add(route.handler)
        return candidates

    def _functions(self, live: set[str], protected: set[str]):
        """Classify every never-run function that is not a route handler."""
        pending = {s for s in self.model.functions if s not in live and s not in self.handlers}
        for symbol in sorted(pending):
            fn = self.model.functions[symbol]
            if reason := self.policy.protected_path_reason(fn.file):
                self._skip("function", symbol, fn.file, fn.line, "protected-policy", reason)
            elif fn.keep_marker:
                self._skip(
                    "function",
                    symbol,
                    fn.file,
                    fn.line,
                    "protected-keep-marker",
                    "`unship: keep` marker",
                )
            elif symbol in self.roots:
                self._skip(
                    "function",
                    symbol,
                    fn.file,
                    fn.line,
                    "protected-static-ref",
                    f"reached from {self.roots[symbol]}",
                )
            else:
                continue
            protected.add(symbol)
        pending -= protected

        # Never-run functions referenced from live code are escalated, unless the only live
        # references sit in flag branches config never selects. Escalated code counts as
        # live for what it references, so repeat until nothing changes.
        live_sources = (
            live
            | protected
            | set(self.roots)
            | {
                r.handler
                for r in self.model.routes
                if self.evidence.requests.get((r.method, r.path), 0) or r.handler in protected
            }
        )
        flag_refs: dict[str, list[Ref]] = {}
        changed = True
        while changed:
            changed = False
            for symbol in sorted(pending):
                refs = self.refs_to.get(symbol, [])
                live_refs = [r for r in refs if _is_live(r.source, live_sources)]
                off = [r for r in live_refs if r.flag and r.flag[1] != self._flag_value(r.flag)]
                other = [r for r in live_refs if r not in off]
                fn = self.model.functions[symbol]
                if other:
                    detail = "; ".join(sorted({f"{r.source} ({r.file}:{r.line})" for r in other}))
                    self._escalate(
                        fn,
                        "never-ran-live-referenced",
                        f"never ran in the window but live code references it: "
                        f"{detail}. Likely an error path or fallback.",
                    )
                elif fn.module in self.model.dynamic_modules:
                    lines = ", ".join(map(str, self.model.dynamic_modules[fn.module]))
                    self._escalate(
                        fn, "dynamic-dispatch", f"module uses dynamic dispatch (lines {lines})"
                    )
                else:
                    if off:
                        flag_refs[symbol] = off
                    continue
                pending.discard(symbol)
                live_sources.add(symbol)
                changed = True
        return pending, flag_refs

    def _escalate(self, fn, reason: str, detail: str) -> None:
        self.escalated.append(
            {
                "kind": "function",
                "symbol": fn.symbol,
                "file": fn.file,
                "line": fn.line,
                "reason": reason,
                "detail": detail,
            }
        )

    def _flag_value(self, flag: tuple[str, bool]) -> bool:
        name = flag[0]
        if name in self.flags:
            return bool(self.flags[name])
        defaults = [c.default for c in self.model.flag_checks if c.name == name]
        return defaults[0] if defaults else False

    # -- grouping -----------------------------------------------------------------------------

    def _group(self, routes: list[Item], dead: set[str], flag_refs) -> list[Item]:
        """Attach dead helpers to the endpoint that alone uses them; the rest stand alone."""
        assigned: set[str] = set()
        for item in routes:
            group = set(item.functions)
            grew = True
            while grew:
                grew = False
                for symbol in sorted(dead - assigned - group):
                    sources = {r.source for r in self.refs_to.get(symbol, [])}
                    if symbol not in flag_refs and sources and sources <= group:
                        group.add(symbol)
                        grew = True
            helpers = sorted(group - set(item.functions))
            item.functions += helpers
            assigned |= set(helpers)
        standalone = sorted(dead - assigned - set(flag_refs))
        self.dead_functions = dead | {f for item in routes for f in item.functions}
        items = list(routes)
        for module, members in self._collapse(standalone).items():
            if module.endswith(":*"):
                fn = self.model.functions[members[0]]
                items.append(
                    Item(
                        "function",
                        module,
                        fn.file,
                        1,
                        functions=members,
                        mentions=[module.split(":")[0].rsplit(".", 1)[-1]],
                    )
                )
            else:
                fn = self.model.functions[module]
                items.append(
                    Item(
                        "function",
                        module,
                        fn.file,
                        fn.line,
                        functions=[module],
                        mentions=[fn.qualname.rsplit(".", 1)[-1]],
                    )
                )
        for item in routes:
            item.includes = sorted(self._collapse(item.functions[1:]))
        return items

    def _collapse(self, symbols: list[str]) -> dict[str, list[str]]:
        """Group symbols as ``module:*`` when the whole module is dead and nothing live uses
        its module-level names; other symbols map to themselves."""
        out: dict[str, list[str]] = {}
        by_module: dict[str, list[str]] = {}
        for symbol in symbols:
            by_module.setdefault(self.model.functions[symbol].module, []).append(symbol)
        for module, members in by_module.items():
            everything = {f.symbol for f in self.model.functions_in(module)}
            if everything <= self.dead_functions and not self._module_names_used_live(module):
                out[f"{module}:*"] = sorted(members)
            else:
                for symbol in members:
                    out[symbol] = [symbol]
        return out

    def _module_names_used_live(self, module: str) -> bool:
        names = self.model.module_globals.get(module, set()) | {
            c.split(":")[1] for c in self.model.classes if c.startswith(f"{module}:")
        }
        for name in names:
            for ref in self.refs_to.get(f"{module}:{name}", []):
                if ref.source not in self.dead_functions and ref.source != f"<module>:{module}":
                    return True
        return False

    # -- flags, dependencies, image -------------------------------------------------------------

    def _flags(self, flag_refs, live: set[str]) -> list[Item]:
        items = []
        names = sorted(set(self.flags) | {c.name for c in self.model.flag_checks})
        for name in names:
            checks = [c for c in self.model.flag_checks if c.name == name]
            value = self._flag_value((name, True))
            branch = sorted(
                s for s, refs in flag_refs.items() if any(r.flag[0] == name for r in refs)
            )
            config_line = _json_key_line(self.repo / self.flags_file, name)
            if not checks:
                items.append(
                    Item(
                        "flag",
                        name,
                        self.flags_file,
                        config_line,
                        evidence={"config": value, "read_by": []},
                        warnings=["no code reads this flag; only the config entry is left"],
                        mentions=[name],
                    )
                )
                continue
            if name not in self.flags or not all(c.source in live for c in checks):
                continue  # not rolled out by config, or the code that reads it never ran
            item = Item(
                "flag",
                name,
                self.flags_file,
                config_line,
                functions=branch,
                includes=sorted(self._collapse(branch)),
                mentions=[name],
            )
            item.evidence = {
                "config": value,
                "read_by": sorted(f"{c.source} ({c.file}:{c.line})" for c in checks),
                "unselected_branch_never_ran": branch,
            }
            for check in checks:
                if check.default != value:
                    item.warnings.append(
                        f"code default is {check.default} but config sets {value}: deleting "
                        f"only the config entry flips {check.source} to the other branch. "
                        "Remove the check and the unselected branch together."
                    )
            item.warnings = sorted(set(item.warnings))
            items.append(item)
        return items

    def _dependencies(self, items: list[Item], live_sources: set[str]) -> list[Item]:
        dead_modules = {
            inc.split(":")[0]
            for item in items
            for inc in [item.symbol, *item.includes]
            if inc.endswith(":*")
        }
        out = []
        for dep in self.model.dependencies:
            name, key, imports = dep.declared_as, dep.name, list(dep.imports)
            uses = [u for u in self.model.external_uses if u.package in imports]
            live_uses = [
                u
                for u in uses
                if (
                    u.source.startswith("<module>:")
                    and u.source.split(":", 1)[1] not in dead_modules
                )
                or u.source in live_sources
            ]
            config = sorted(
                {f for word in [name, *imports] for f in mentioned_in_config(self.model, word)}
            )
            line = dep.line
            if live_uses:
                continue
            if config:
                self._skip(
                    "dependency",
                    key,
                    dep.file,
                    line,
                    "protected-static-ref",
                    f"named in {', '.join(config)}",
                )
                continue
            used_by = sorted({u.source for u in uses})
            out.append(
                Item(
                    "dependency",
                    key,
                    dep.file,
                    line,
                    mentions=[name],
                    evidence={
                        "imports": imports,
                        "used_only_by": used_by,
                        "required_by_in_lock": list(dep.required_by),
                    },
                )
            )
        return out

    def _image(self) -> list[Item]:
        path = self.repo / "Dockerfile"
        if not path.exists():
            return []
        text = path.read_text()
        findings = []
        bases = re.findall(r"^FROM\s+(\S+)", text, re.MULTILINE)
        if bases and not re.search(r"slim|alpine|distroless", bases[-1]):
            findings.append(f"full base image {bases[-1]}")
        if len(bases) == 1:
            findings.append("single-stage build: build tools ship in the runtime image")
        tools = sorted(t for t in BUILD_TOOLS if re.search(rf"(?<![\w-]){re.escape(t)}\b", text))
        if tools and "apt-get" in text:
            findings.append(f"build and debug tools left installed: {', '.join(tools)}")
        if "uv export" in text and "--no-dev" not in text:
            findings.append("dev dependencies installed (uv export without --no-dev)")
        if re.search(r"^COPY\s+\.\s+\.", text, re.MULTILINE):
            findings.append("COPY . . copies the whole repo, including tests")
        if not findings:
            return []
        return [Item("image", "Dockerfile", "Dockerfile", 1, evidence={"findings": findings})]

    # -- future use, recency, confidence -------------------------------------------------------

    def _future_use_and_recency(self, items: list[Item]) -> list[Item]:
        kept = []
        recency = self.policy.windows.recency
        for item in items:
            mention = self._open_ref_mentioning(item)
            if mention:
                self._skip(
                    item.kind,
                    item.symbol,
                    item.file,
                    item.line,
                    "protected-future-use",
                    f"mentioned in open {mention}",
                )
                continue
            changed = self._last_changed(item)
            item.evidence["last_changed"] = (
                changed.isoformat(timespec="seconds")
                if changed
                else ("uncommitted" if recency else None)
            )
            dated = item.kind != "image"  # image findings are about the build, not usage
            if dated and recency and (changed is None or self.now - changed < recency):
                self._skip(
                    item.kind,
                    item.symbol,
                    item.file,
                    item.line,
                    "protected-recent",
                    f"changed within the recency window ({format_duration(recency)})",
                )
                continue
            kept.append(item)
        return kept

    def _open_ref_mentioning(self, item: Item) -> str | None:
        for ref in sorted(self.open_refs, key=lambda r: str(r.get("ref", ""))):
            text = f"{ref.get('title', '')}\n{ref.get('body', '')}"
            for word in item.mentions:
                if re.search(rf"(?<![\w/]){re.escape(word)}(?![\w])", text):
                    return f"{ref.get('ref', '?')} (mentions {word})"
        return None

    def _last_changed(self, item: Item) -> datetime | None:
        if not self.policy.windows.recency or item.kind == "image":
            return None
        if item.kind in ("endpoint", "function"):
            points = [
                (self.model.functions[s].file, self.model.functions[s].line) for s in item.functions
            ]
        else:
            points = [(item.file, item.line)]
        times = [line_changed_at(self.repo, f, n) for f, n in points]
        if any(t is None for t in times):
            return None
        return max(times)

    def _candidate(self, item: Item) -> dict[str, Any]:
        evidence = dict(item.evidence)
        if item.kind == "endpoint":
            method, path = item.symbol.split(" ", 1)
            evidence["requests"] = 0
            evidence["handler"] = item.functions[0]
            tests = set(self.test_routes.get((method, path), set()))
        else:
            tests = set()
        if item.functions:
            evidence["calls"] = 0
            for symbol in item.functions:
                tests |= self.test_symbols.get(symbol, set())
            tables = set().union(*(self.model.functions[s].tables for s in item.functions))
            evidence["tables"] = sorted(tables)
            others = set().union(
                *(f.tables for s, f in self.model.functions.items() if s not in self.dead_functions)
            )
            for table in sorted(tables - others):
                item.warnings.append(
                    f"table {table} is used only by this code; data cleanup needs a human"
                )
        warnings = sorted(set(item.warnings))
        caveats = []
        if self.evidence.total_requests < 2 * self.policy.min_requests:
            caveats.append("traffic is under twice the minimum")
        changed = item.evidence.get("last_changed")
        recency = self.policy.windows.recency
        recent = (
            recency
            and changed not in (None, "uncommitted")
            and self.now - datetime.fromisoformat(changed) < 2 * recency
        )
        if recent:
            caveats.append("changed within twice the recency window")
        if any("flips" in w for w in warnings):
            caveats.append("removal must follow the flag warning exactly")
        return {
            "kind": item.kind,
            "symbol": item.symbol,
            "file": item.file,
            "line": item.line,
            "phase": DIRECT_PHASE.get(item.kind, "tombstone"),
            "confidence": "medium" if caveats else "high",
            "caveats": sorted(caveats),
            "includes": item.includes,
            "test_refs": sorted(tests),
            "evidence": {k: evidence[k] for k in sorted(evidence)},
            "warnings": warnings,
        }


def _is_live(source: str, live_sources: set[str]) -> bool:
    return source.startswith("<module>:") or source in live_sources


def _sorted(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(entries, key=lambda e: (KIND_ORDER[e["kind"]], e["symbol"], e["reason"]))


def _json_key_line(path: Path, key: str) -> int:
    if path.exists():
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if f'"{key}"' in line:
                return number
    return 1


# -- outputs ------------------------------------------------------------------------------------


def write_outputs(
    result: dict[str, Any], out: Path, document: dict[str, Any] | None = None
) -> tuple[Path, Path]:
    """Write the evidence document (``evidence.json``) and ``usage-report.md`` into ``out``."""
    out.mkdir(parents=True, exist_ok=True)
    data = out / FILE_NAME
    document = document or build_document(result)
    data.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n")
    report = out / "usage-report.md"
    report.write_text(render_report(result))
    return data, report


def render_report(result: dict[str, Any]) -> str:
    """The markdown report for the retirement issue."""
    ev = result["evidence"]
    windows = result["windows"]
    lines = [
        "# Unship usage report",
        "",
        f"- Status: **{result['status']}**",
        f"- Mode: {result['mode']}",
        f"- Observation window: {result['window']['start']} to {result['window']['end']} "
        f"({windows['observation']}); recency {windows['recency']}; grace {windows['grace']}",
        f"- Recorded production traffic in the window: {ev['requests']} requests "
        f"(minimum {ev['min_requests']}), {ev['routes_with_traffic']} routes, "
        f"{len(ev['runs'])} recorder runs, {len(ev['gaps'])} gaps",
        "",
    ]
    for gap in ev["gaps"]:
        lines.append(f"- Gap: {gap['start']} to {gap['end']}: {gap['reason']}")
    if ev["gaps"]:
        lines.append("")
    for problem in result.get("problems", []):
        lines.append(f"> No candidates: {problem}.")
    if result.get("problems"):
        lines.append("")
    lines += ["## Candidates", "", f"Phases: {PHASE_RULE}", ""]
    if result["candidates"]:
        lines += [
            "| Kind | Item | Phase | Confidence | Evidence | Includes | Tests to remove "
            "| Warnings |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for c in result["candidates"]:
            lines.append(
                "| "
                + " | ".join(
                    [
                        c["kind"],
                        f"`{c['symbol']}`",
                        c["phase"],
                        c["confidence"] + (f" ({'; '.join(c['caveats'])})" if c["caveats"] else ""),
                        _evidence_text(c),
                        _code_list(c["includes"]),
                        _code_list(c["test_refs"]),
                        "; ".join(c["warnings"]) or "",
                    ]
                )
                + " |"
            )
    else:
        lines.append("None.")
    lines += ["", "## Tombstones", ""]
    if result.get("tombstones"):
        lines += [
            "| Item | Mode | Since | Grace ends | Hits | Decision | Detail |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        lines += [
            f"| `{t['item']}` | {t['mode']} | {t['since']} | {t['grace_ends']} | {t['hits']} "
            f"| {t['decision']} | {t['detail']} |"
            for t in result["tombstones"]
        ]
    else:
        lines.append("None.")
    for title, key in (("Escalated to a human", "escalated"), ("Skipped", "skipped")):
        lines += ["", f"## {title}", ""]
        if result[key]:
            lines += ["| Kind | Item | Reason | Detail |", "| --- | --- | --- | --- |"]
            lines += [
                f"| {e['kind']} | `{e['symbol']}` | {e['reason']} | {e['detail']} |"
                for e in result[key]
            ]
        else:
            lines.append("None.")
    return "\n".join(lines) + "\n"


def _evidence_text(candidate: dict[str, Any]) -> str:
    ev = candidate["evidence"]
    parts = []
    if "requests" in ev:
        parts.append(f"{ev['requests']} requests")
    if "calls" in ev:
        parts.append(f"{ev['calls']} calls")
    if "config" in ev:
        parts.append(f"config {ev['config']}, read by {', '.join(ev['read_by']) or 'nothing'}")
    if "used_only_by" in ev:
        parts.append("used only by " + (", ".join(ev["used_only_by"]) or "nothing"))
    if "findings" in ev:
        parts.append("; ".join(ev["findings"]))
    if "tombstone" in ev:
        parts.append(f"tombstone {ev['tombstone']}: {ev['detail']}")
    if ev.get("last_changed"):
        parts.append(f"last changed {ev['last_changed']}")
    return "; ".join(parts)


def _code_list(values: list[str]) -> str:
    return ", ".join(f"`{v}`" for v in values)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description="Map recorded usage to retirement candidates.")
    parser.add_argument("--recordings", default="recordings", help="usage source for the collector")
    parser.add_argument("--collector", default="recorder", help="Collector plugin name")
    parser.add_argument("--analyzer", default="python", help="Analyzer plugin name")
    parser.add_argument(
        "--report",
        action="append",
        help="Reporter plugin name; repeat for several (default: terminal)",
    )
    parser.add_argument(
        "--repo-name",
        default=os.environ.get("GITHUB_REPOSITORY"),
        help="owner/name on the code host (default: $GITHUB_REPOSITORY)",
    )
    parser.add_argument(
        "--policy", type=Path, default=None, help="default: <repo>/.unship/policy.yml"
    )
    parser.add_argument("--repo", type=Path, default=Path("."))
    parser.add_argument("--out", type=Path, default=Path("var/unship"))
    parser.add_argument("--now", type=datetime.fromisoformat, default=None)
    parser.add_argument("--observation", type=parse_duration, default=None)
    parser.add_argument("--recency", type=parse_duration, default=None)
    parser.add_argument("--grace", type=parse_duration, default=None)
    parser.add_argument(
        "--window",
        choices=["policy", "recorded"],
        default="policy",
        help="recorded: the window starts at the first recorder start (fresh CI recordings)",
    )
    parser.add_argument(
        "--open-refs",
        type=Path,
        default=None,
        help="JSON list of open issues/PRs: [{ref, title, body}]",
    )
    args = parser.parse_args(argv)
    try:
        collector = plugins.load("collector", args.collector)
        analyzer = plugins.load("analyzer", args.analyzer)
        reporters = [plugins.load("reporter", name) for name in args.report or ["terminal"]]
    except plugins.PluginError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    events = collector.events(args.recordings)
    now = args.now or datetime.now(UTC)
    observation = args.observation
    if args.window == "recorded":
        starts = [
            datetime.fromisoformat(e["started_at"]) for e in events if e["type"] == "unship.start"
        ]
        if not starts:
            print("error: no recorder start marker in the recordings", file=sys.stderr)
            return 2
        observation = now - min(starts)
    policy = load_policy(args.policy or args.repo / ".unship/policy.yml").with_windows(
        observation=observation, recency=args.recency, grace=args.grace
    )
    open_refs = json.loads(args.open_refs.read_text()) if args.open_refs else []
    result = map_usage(args.repo, events, policy, now, open_refs, analyzer)
    document = build_document(
        result, repo_name=args.repo_name, analyzer=args.analyzer, collector=args.collector
    )
    data, report = write_outputs(result, args.out, document)
    print(f"wrote {data} and {report}", file=sys.stderr)
    failed = False
    for reporter in reporters:
        try:
            if status := reporter.report(document):
                print(f"{reporter.name}: {status}", file=sys.stderr)
        except ReportError as error:
            print(f"error: {reporter.name}: {error}", file=sys.stderr)
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
