"""One retirement, or one restoration, from change to merge. Runs in the user's own CI.

Run with::

    unship retire --item "POST /imports/pocket" --recordings recordings
    unship merge --item "POST /imports/pocket" --approved '<data of the proof event>'
    unship restore --id ts-post-imports-pocket --hit '{"hits": 1}'

``retire`` works in this order, and stops at the first step that fails:

1. Scan the current commit. The item must be a candidate now, whatever an older scan said.
2. Change the code: a tombstone first; after the grace period, or for a flag or an unused
   dependency, the removal.
3. Commit on a new branch and open a pull request with the evidence.
4. Prove: run the policy's checks, then replay recorded traffic against both versions.
5. Set the ``unship/proof`` status check and comment the proof.
6. Merge when the proof passed, in hands-off mode or with ``--merge``; in supervised mode a
   human approves and ``merge`` does it. A failed proof closes the pull request with the
   reason. Nothing unproven merges.

``restore`` puts tombstoned code back after a hit. It needs no approval and no model: the
checks run, then it merges.

Every step is reported to Forge when ``UNSHIP_FORGE_URL`` is set. Put ``unship:hold`` on the
pull request to stop before the merge.

Exit codes: 0 done, 1 refused or not proven (nothing merged), 2 the pipeline itself failed.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from unship import audit, plugins
from unship.analyze.candidates import map_usage, write_outputs
from unship.analyze.evidence import load_events
from unship.evidence import build_document, find
from unship.policy import Policy, PolicyError, load_policy, parse_duration
from unship.prove.replay import EXIT_PASS, EXIT_REPLAY_ERROR, run_replay
from unship.prove.report import headline
from unship.report import ReportError
from unship.report.forge import event, send
from unship.retire.remove import RemoveError, remove_item
from unship.retire.tombstone import TombstoneError, apply_tombstone, load_registry, tombstone_id
from unship.watch.resurrect import (
    ResurrectError,
    explanation,
    hit_evidence,
    reported_hit,
    resurrect,
)

SUBCOMMANDS = ("retire", "merge", "restore")
STATUS = "unship/proof"
HOLD = "unship:hold"
REPLAY_OUT = "replay"
CREDENTIALS = ("UNSHIP_FORGE_URL", "UNSHIP_FORGE_SECRET", "GITHUB_TOKEN")


class Stop(Exception):
    """The item must not be changed, or the change is not proven. Nothing merges."""


class Pipeline:
    """The steps that retiring and restoring share."""

    def __init__(
        self, repo: Path, out: Path, item: str, host: plugins.CodeHost, repository: str | None
    ) -> None:
        self.repo, self.out, self.item = repo.resolve(), out.resolve(), item
        self.host, self.repository = host, repository
        self.policy: Policy = load_policy(self.repo / ".unship/policy.yml")
        self.base = self.git("rev-parse", "HEAD")
        self.target = self.git("rev-parse", "--abbrev-ref", "HEAD")
        self.pull: dict[str, Any] = {}
        self.outcome: dict[str, Any] | None = None  # what a merge means for Forge
        self.out.mkdir(parents=True, exist_ok=True)

    def git(self, *args: str) -> str:
        done = subprocess.run(["git", *args], cwd=self.repo, capture_output=True, text=True)
        if done.returncode != 0:
            raise RuntimeError(f"git {args[0]} failed: {done.stderr.strip()}")
        return done.stdout.strip()

    def tell(self, name: str, **data: Any) -> None:
        """Report one step; a lost report never changes the outcome."""
        print(f"unship: {name} {json.dumps(data, sort_keys=True)[:400]}", flush=True)
        if not os.environ.get("UNSHIP_FORGE_URL"):
            return
        try:
            send(event(self.repository, self.item, name, data))
        except ReportError as error:
            print(f"warning: {error}", file=sys.stderr)

    def propose(self, branch: str, title: str, body: str) -> str:
        """Commit the working tree, push it and open the pull request; return the commit."""
        self.git("switch", "-q", "-C", branch)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", title)
        head = self.git("rev-parse", "HEAD")
        self.git("push", "-q", "--force", "origin", branch)
        self.pull = self.host.open_pull_request(branch, self.target, title, body)
        self.host.set_status(head, STATUS, "pending", "Running the checks and the replay")
        return head

    def checks(self) -> list[dict[str, Any]]:
        """Run the policy's checks on the changed code, without Unship's credentials: a test
        that calls tombstoned code is not a production hit, and tests need no tokens."""
        env = {k: v for k, v in os.environ.items() if k not in CREDENTIALS}
        results = []
        for command in self.policy.project.checks:
            started = time.monotonic()
            done = subprocess.run(
                command, shell=True, cwd=self.repo, env=env, capture_output=True, text=True
            )
            results.append(
                {
                    "command": command,
                    "passed": done.returncode == 0,
                    "seconds": round(time.monotonic() - started, 1),
                    "output": (done.stdout + done.stderr)[-1500:] if done.returncode else "",
                }
            )
        return results

    def finish(self, head: str, title: str, passed: bool, reason: str, merge: bool) -> None:
        """Set the status check; then merge, wait for a human, or close."""
        self.host.set_status(head, STATUS, "success" if passed else "failure", reason)
        if not passed:
            self.host.close(self.pull["number"])
            raise Stop(reason)
        if HOLD in self.host.labels(self.pull["number"]):
            print(f"unship: {HOLD} is set; a human decides")
        elif merge:
            commit = self.host.merge(self.pull["number"], head, title)
            if self.outcome is not None:
                self.tell("merged", commit=commit, **self.pull, **self.outcome)


def retire(pipe: Pipeline, args: argparse.Namespace) -> None:
    """Retire one item (see the module docstring)."""
    if pipe.policy.mode == "report-only":
        raise Stop("the policy mode is report-only, so Unship changes nothing")
    pipe.tell("started", run=_run_url())
    document = scan(pipe, args)
    entry = find(document, pipe.item)
    if entry is None:
        raise Stop(f"{pipe.item} is not in the scan of {pipe.base[:12]}")
    if entry["verdict"] != "candidate" or entry["symbol"] != pipe.item:
        raise Stop(f"{pipe.item} is {entry['verdict']}: {entry['detail'] or entry['reason']}")
    summary = change(pipe, document, entry)
    receipt = measure(pipe, summary)
    title = f"refactor: {summary['action']} {pipe.item}"
    evidence = {"window": document["window"], "requests": document["usage"]["requests"]}
    body = pull_request_body(pipe.item, entry, document, summary, receipt)
    head = pipe.propose(f"unship/{tombstone_id(pipe.item)}", title, body)
    pipe.tell(
        "pull_request", **pipe.pull, action=summary["action"], receipt=receipt, evidence=evidence
    )

    checks = pipe.checks()
    code, replay = run_replay(
        pipe.repo, pipe.base, head, args.recordings, pipe.out / REPLAY_OUT, args.env
    )
    failed = [c["command"] for c in checks if not c["passed"]]
    line = headline(replay)
    passed = code == EXIT_PASS and not failed
    reason = line if not failed else f"checks failed: {', '.join(failed)}"
    if code == EXIT_REPLAY_ERROR:
        reason = f"the replay could not run: {str(replay.get('error', ''))[:200]}"
    proof = {
        "passed": passed,
        "summary": reason,
        "checks": checks,
        "differences": len(replay.get("diffs", [])),
        "coverage": replay.get("coverage", {}),
        "examples": replay.get("diffs", [])[:3],
    }
    report = (pipe.out / REPLAY_OUT / "replay-report.md").read_text()
    pipe.host.comment(pipe.pull["number"], proof_comment(checks, report))
    pipe.outcome = {
        "action": summary["action"],
        "tombstone": summary.get("id"),
        "grace_ends": summary.get("grace_ends"),
        "receipt": receipt,
    }
    pipe.tell(
        "proof",
        **pipe.pull,
        **proof,
        base=pipe.base,
        head=head,
        title=title,
        outcome=pipe.outcome,
    )
    pipe.finish(head, title, passed, reason, args.merge or pipe.policy.mode == "hands-off")


def merge(pipe: Pipeline, args: argparse.Namespace) -> None:
    """Merge a proven pull request that a human approved (supervised mode).

    GitHub refuses when the branch moved after the proof, and Unship refuses when the base
    moved, because the proof is about exactly these two commits.
    """
    approved = json.loads(args.approved)
    pipe.pull = {"number": int(approved["number"]), "url": approved["url"]}
    if pipe.base != approved["base"]:
        raise Stop("the base branch moved after the proof; approve the retirement again")
    pipe.outcome = approved["outcome"]
    pipe.finish(approved["head"], approved["title"], True, "Proof passed; approved", merge=True)


def restore(pipe: Pipeline, args: argparse.Namespace) -> None:
    """Put tombstoned code back and mark it keep."""
    registry = load_registry(pipe.repo, pipe.policy.project)
    if args.id not in registry:
        raise Stop(f"there is no tombstone {args.id}")
    if args.hit:
        hits = reported_hit(json.loads(args.hit))
    else:
        hits = hit_evidence(load_events(args.recordings), args.id)
    summary = resurrect(pipe.repo, args.id, hits, datetime.now(UTC), pipe.policy.project)
    data = {"id": args.id, "hits": hits["hits"]}
    audit.append(pipe.repo, "resurrect", pipe.item, audit.default_actor(), None, data)
    title = f"fix: restore {pipe.item} after a production call"
    story = explanation(summary)
    head = pipe.propose(f"unship/restore-{args.id}", title, story)
    checks = pipe.checks()
    failed = [c["command"] for c in checks if not c["passed"]]
    reason = f"checks failed: {', '.join(failed)}" if failed else "The tombstone is removed"
    pipe.finish(head, title, not failed, reason, merge=True)
    pipe.tell("resurrected", **pipe.pull, hits=hits, marker=summary["marker"], story=story)


def scan(pipe: Pipeline, args: argparse.Namespace) -> dict[str, Any]:
    """The evidence document for the current commit."""
    events = load_events(args.recordings)
    now = datetime.now(UTC)
    policy = pipe.policy.with_windows(recency=args.recency, grace=args.grace)
    if args.window == "recorded":
        starts = [e["started_at"] for e in events if e["type"] == "unship.start"]
        if not starts:
            raise Stop("no recorder start marker in the recordings")
        policy = policy.with_windows(observation=now - datetime.fromisoformat(min(starts)))
    planned = [
        ref
        for ref in pipe.host.open_references()
        if not ref["body"].startswith("Unship proposes")  # its own pull requests
    ]
    result = map_usage(pipe.repo, events, policy, now, planned)
    document = build_document(result, repo_name=pipe.repository)
    write_outputs(result, pipe.out, document)
    if document["status"] != "ok":
        raise Stop("; ".join(document["problems"]) or document["status"])
    return document


def change(pipe: Pipeline, document: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
    """Edit the working tree: tombstone or remove. The audit entry is part of the change."""
    project, grace = pipe.policy.project, pipe.policy.windows.grace
    if entry["phase"] == "tombstone":
        days = grace.total_seconds() / 86400
        mode = pipe.policy.tombstone_mode
        done = apply_tombstone(
            pipe.repo, document, pipe.item, mode, datetime.now(UTC), days, project
        )
        summary = {"action": "tombstone", **done}
        name, data = "tombstone", {"id": done["id"], "mode": mode}
    else:
        summary = {"action": "remove", **remove_item(pipe.repo, document, pipe.item, pipe.policy)}
        name, data = "remove", {"symbols": summary["symbols"]}
    evidence = audit.evidence_hash(pipe.out / "evidence.json")
    audit.append(pipe.repo, name, pipe.item, audit.default_actor(), evidence, data)
    return summary


def measure(pipe: Pipeline, summary: dict[str, Any]) -> dict[str, Any]:
    """The receipt: only what git and the change itself can count."""
    pipe.git("add", "-A")
    added = removed = 0
    for line in pipe.git("diff", "--cached", "--numstat").splitlines():
        plus, minus, path = line.split("\t")
        if not path.startswith(".unship/") and plus != "-" and not path.endswith(".lock"):
            added, removed = added + int(plus), removed + int(minus)
    symbols = summary.get("symbols", [])
    return {
        "lines_added": added,
        "lines_removed": removed,
        "symbols": len(symbols),
        "routes": summary.get("routes", []),
        "dependencies": summary.get("dependencies", []),
        "files": summary.get("files", []),
        "tests": summary.get("tests", []),
    }


def pull_request_body(item, entry, document, summary, receipt) -> str:
    """The pull request text: what, why it is safe, and how to stop it."""
    usage, window = document["usage"], document["window"]
    lines = [f"Unship proposes to {summary['action']} `{item}`.", "", "## Evidence", ""]
    lines += [
        f"- Verdict: {entry['detail']} ({entry['confidence']} confidence).",
        f"- Window: {window['start']} to {window['end']}, {usage['requests']} recorded requests "
        f"on {usage['routes_with_traffic']} routes.",
        "- No live code, config, scheduled job or open issue refers to it.",
    ]
    lines += [f"- Caveat: {caveat}" for caveat in entry["caveats"]]
    if summary["action"] == "tombstone":
        lines += [
            "",
            "## Change",
            "",
            f"- Tombstone `{summary['id']}` in {summary['mode']} mode. Every call is reported.",
            f"- Grace period: ends {summary['grace_ends']}. A call restores the code.",
        ]
    else:
        lines += ["", "## Removed", "", f"- {receipt['lines_removed']} lines"]
        for label in ("routes", "symbols", "dependencies", "files", "tests"):
            if summary[label]:
                lines.append(f"- {label}: {', '.join(f'`{v}`' for v in summary[label])}")
    lines += [
        "",
        "## Control",
        "",
        f"The `{STATUS}` check must pass before this merges. Add the label `{HOLD}` to stop.",
        "",
    ]
    return "\n".join(lines)


def proof_comment(checks: list[dict[str, Any]], report: str) -> str:
    """The replay report with the check results below it."""
    lines = [report.rstrip(), "", "## Checks", ""]
    for check in checks:
        mark = "passed" if check["passed"] else "FAILED"
        lines.append(f"- `{check['command']}`: {mark} in {check['seconds']}s")
    text = "\n".join(lines) + "\n"
    return re.sub(r"\n{3,}", "\n\n", text)[:60_000]


def _run_url() -> str | None:
    if run := os.environ.get("GITHUB_RUN_ID"):
        server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
        return f"{server}/{os.environ.get('GITHUB_REPOSITORY')}/actions/runs/{run}"
    return None


def main(argv: list[str] | None = None, host: plugins.CodeHost | None = None) -> int:
    """CLI entry point. ``host`` replaces the code host plugin in tests."""
    parser = argparse.ArgumentParser(description="Retire or restore one item.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in SUBCOMMANDS:
        sub = commands.add_parser(name)
        sub.add_argument("--repo", type=Path, default=Path("."))
        sub.add_argument("--repo-name", default=os.environ.get("GITHUB_REPOSITORY"))
        sub.add_argument("--recordings", type=Path, default=Path("recordings"))
        sub.add_argument("--out", type=Path, default=Path("var/unship"))
        sub.add_argument("--code-host", default="github", help="CodeHost plugin name")
        if name == "merge":
            sub.add_argument("--item", required=True)
            sub.add_argument("--approved", required=True, help="JSON from the proof event")
            continue
        if name == "restore":
            sub.add_argument("--id", required=True, help="tombstone id")
            sub.add_argument("--hit", help="JSON from a live hit; otherwise the recordings")
            continue
        sub.add_argument("--item", required=True, help="symbol, as in the evidence document")
        sub.add_argument("--merge", action="store_true", help="a human approved the merge")
        sub.add_argument("--env", choices=["uv", "shared"], default="uv")
        sub.add_argument("--window", choices=["policy", "recorded"], default="policy")
        sub.add_argument("--recency", type=parse_duration, default=None)
        sub.add_argument("--grace", type=parse_duration, default=None)
    args = parser.parse_args(argv)
    try:
        item = getattr(args, "item", None)
        if item is None:
            project = load_policy(args.repo / ".unship/policy.yml").project
            item = load_registry(args.repo, project).get(args.id, {}).get("item", args.id)
        host = host or plugins.load("code_host", args.code_host)
        pipe = Pipeline(args.repo, args.out, item, host, args.repo_name)
    except (PolicyError, plugins.PluginError, RuntimeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    try:
        {"retire": retire, "merge": merge, "restore": restore}[args.command](pipe, args)
    except (Stop, TombstoneError, RemoveError, ResurrectError, audit.AuditError) as error:
        pipe.tell("failed", reason=str(error), stage=args.command, **pipe.pull)
        return 1
    except Exception as error:  # report before failing, so nobody waits for a dead run
        pipe.tell("failed", reason=f"unexpected: {error}"[:500], stage=args.command, **pipe.pull)
        print(f"error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
