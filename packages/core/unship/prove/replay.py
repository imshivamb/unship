"""Replay prover: replay recorded traffic against two app versions and diff the behavior.

Run with::

    unship prove --base main --head HEAD --recordings recordings \\
        --out var/unship/replay [--env uv|shared]

Flow:
1. Split the recording into segments. A run with snapshot scope ``instance`` is its own
   segment; runs that share a ``shared`` snapshot ref form one segment.
2. Order each segment: instance streams keep their ``seq`` order and are merged by
   arrival time.
3. For each segment, build the snapshot database once (with the base version's seeder)
   and give each version its own byte-identical copy.
4. Check out both commits as git worktrees and start the replay-only app for each.
5. Send every replayable request to both versions, with the recorded principal and the
   recorded arrival time. Tokens issued during the replay are mapped per version.
6. Check that the base version reproduces the recorded statuses (baseline fidelity).
7. Compare normalized responses and apply the base commit's merge criteria.

Exit codes: 0 pass, 1 gate failed (behavior diff, too little coverage, or the head version
crashed), 2 replay error (setup failed, or the base version could not reproduce production).
"""

import argparse
import hashlib
import heapq
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from unship.analyze.evidence import load_events
from unship.policy import PolicyError, Replay, load_policy
from unship.prove.normalize import normalize_body
from unship.prove.report import body_changes, render_markdown

EXIT_PASS, EXIT_GATE_FAILED, EXIT_REPLAY_ERROR = 0, 1, 2
PRINCIPAL_HEADER = "X-Replay-Principal"
NOW_HEADER = "X-Replay-Now"
STARTUP_TIMEOUT = 120.0
REQUEST_TIMEOUT = 30.0
DROPPED_ENV = (
    "UNSHIP_RECORDING",
    "UNSHIP_RECORDING_DIR",
    "UNSHIP_FORGE_URL",
    "UNSHIP_FORGE_SECRET",
    "VIRTUAL_ENV",
    "UV_PROJECT_ENVIRONMENT",
)


class ReplayError(Exception):
    """The replay could not run or could not reproduce production (exit 2)."""


class HeadFailed(Exception):
    """The head version crashed at startup or during the replay (exit 1)."""


# -- segments and ordering ------------------------------------------------------------------


@dataclass
class Segment:
    snapshot: dict[str, str]
    instances: list[str]
    requests: list[dict[str, Any]]


def plan_segments(events: list[dict[str, Any]]) -> list[Segment]:
    """Group runs by starting state and order each group's requests."""
    starts = {e["instance"]: e for e in events if e["type"] == "unship.start"}
    requests: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        if event["type"] == "unship.request":
            requests.setdefault(event["instance"], []).append(event)
    groups: dict[str, list[str]] = {}
    for instance in sorted(starts, key=lambda i: (starts[i]["started_at"], i)):
        snapshot = starts[instance].get("snapshot")
        if not snapshot:
            raise ReplayError(f"run {instance} has no snapshot reference in its start marker")
        key = instance if snapshot["scope"] == "instance" else f"shared:{snapshot['ref']}"
        groups.setdefault(key, []).append(instance)
    orphans = sorted(set(requests) - set(starts))
    if orphans:
        raise ReplayError(f"requests without a start marker from {', '.join(orphans)}")
    segments = []
    for instances in groups.values():
        streams = [sorted(requests.get(i, []), key=lambda r: r["seq"]) for i in instances]
        merged = list(heapq.merge(*streams, key=_arrival_key))
        segments.append(Segment(starts[instances[0]]["snapshot"], instances, merged))
    return segments


def _arrival_key(request: dict[str, Any]) -> tuple:
    arrived = request.get("arrived_at")
    if arrived is None:  # recordings from before arrival times were recorded
        moment = datetime.fromisoformat(request["ts"]).timestamp() - request["duration_ms"] / 1000
    else:
        moment = datetime.fromisoformat(arrived).timestamp()
    return moment, request["instance"], request["seq"]


# -- versions --------------------------------------------------------------------------------


@dataclass
class Version:
    name: str
    sha: str
    worktree: Path
    env_mode: str
    log: Path
    target: Replay
    process: subprocess.Popen | None = None
    log_handle: Any = None
    base_url: str = ""
    principals: dict[str, str] = field(default_factory=dict)  # recorded hash -> this version's
    share_tokens: dict[str, str] = field(default_factory=dict)  # recorded hash -> raw token

    def python(self, *args: str) -> list[str]:
        if self.env_mode == "uv":
            return [
                "uv",
                "run",
                "--frozen",
                "--no-default-groups",
                "--directory",
                str(self.worktree),
                "python",
                *args,
            ]
        return [sys.executable, *args]

    def env(self, db: Path | None = None) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k not in DROPPED_ENV}
        if db is not None:
            env[self.target.database_env] = str(db)
        return env

    def start(self, db: Path, app: str = "replay", extra_env: dict[str, str] | None = None) -> None:
        """Serve this version on a free port: the replay app, or the production app."""
        port = _free_port()
        self.base_url = f"http://127.0.0.1:{port}"
        target = ["--factory", self.target.app] if app == "replay" else [self.target.serve]
        command = self.python(
            "-m",
            "uvicorn",
            *target,
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        )
        with self.log.open("a") as log:
            log.write(f"$ {' '.join(command)}\n")
        self.log_handle = self.log.open("a")
        self.process = subprocess.Popen(
            command,
            cwd=self.worktree,
            env={**self.env(db), **(extra_env or {})},
            stdout=self.log_handle,
            stderr=subprocess.STDOUT,
        )
        deadline = time.monotonic() + STARTUP_TIMEOUT
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise StartupError(self, "exited before it was ready")
            try:
                with urllib.request.urlopen(self.base_url + self.target.health, timeout=1):
                    return
            except OSError:
                time.sleep(0.1)
        raise StartupError(self, f"was not ready after {STARTUP_TIMEOUT:.0f}s")

    def stop(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
        self.process = None
        if self.log_handle:
            self.log_handle.close()
            self.log_handle = None

    def log_tail(self, lines: int = 15) -> str:
        text = self.log.read_text(errors="replace") if self.log.exists() else ""
        return "\n".join(text.splitlines()[-lines:])

    def send(self, method: str, path: str, headers: dict[str, str], body: bytes | None):
        request = urllib.request.Request(
            self.base_url + path, data=body, method=method, headers=headers
        )
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
                return response.status, response.headers.get("Content-Type"), response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.headers.get("Content-Type"), error.read()
        except OSError as error:
            raise CrashError(self, str(error)) from error


class StartupError(Exception):
    def __init__(self, version: Version, problem: str) -> None:
        super().__init__(f"{version.name} ({version.sha[:12]}) {problem}:\n{version.log_tail()}")
        self.version = version


class CrashError(Exception):
    def __init__(self, version: Version, problem: str) -> None:
        super().__init__(
            f"{version.name} ({version.sha[:12]}) stopped answering: {problem}\n"
            f"{version.log_tail()}"
        )
        self.version = version


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    if result.returncode != 0:
        raise ReplayError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def require_replay(target: Replay | None) -> Replay:
    """The policy's replay section; without one Unship cannot run the app."""
    if target is None:
        raise ReplayError("the policy has no project.replay section, so the app cannot be run")
    return target


# -- snapshot ---------------------------------------------------------------------------------


def build_snapshot(snapshot: dict[str, str], base: Version, target: Path) -> None:
    """Create the database a segment started from, using the base version's code."""
    ref = snapshot["ref"]
    kind, _, value = ref.partition(":")
    target.unlink(missing_ok=True)
    if kind == "seed" and value.isdigit():
        command = base.python("-m", base.target.seed, "--db", str(target), "--rng-seed", value)
        result = subprocess.run(
            command, cwd=base.worktree, env=base.env(), capture_output=True, text=True
        )
        if result.returncode != 0:
            raise ReplayError(f"seeding snapshot {ref} failed:\n{result.stderr[-2000:]}")
    elif kind == "file" and Path(value).is_file():
        shutil.copyfile(value, target)
    else:
        raise ReplayError(f"snapshot {ref!r} is not supported (use seed:<n> or file:<path>)")


def seeded_share_tokens(db: Path, query: str | None) -> dict[str, str]:
    """``sha256(token)`` -> raw share token, for share links that exist in the snapshot."""
    if not query:
        return {}
    with sqlite3.connect(db) as conn:
        rows = conn.execute(query).fetchall()
    return {hashlib.sha256(t.encode()).hexdigest(): t for (t,) in rows}


def known_principals(db: Path, query: str | None) -> set[str]:
    """Token hashes of the users that exist in the snapshot."""
    if not query:
        return set()
    with sqlite3.connect(db) as conn:
        return {h for (h,) in conn.execute(query)}


# -- replay ------------------------------------------------------------------------------------


@dataclass
class Outcome:
    recorded: int = 0
    replayed: int = 0
    skipped: dict[str, int] = field(default_factory=dict)
    recorded_routes: set[tuple[str, str]] = field(default_factory=set)
    replayed_routes: set[tuple[str, str]] = field(default_factory=set)
    diffs: list[dict[str, Any]] = field(default_factory=list)
    fidelity_mismatches: list[dict[str, Any]] = field(default_factory=list)


def replay_segment(
    segment: Segment, base: Version, head: Version, workdir: Path, outcome: Outcome, index: int
) -> None:
    """Replay one segment on fresh database copies."""
    snapshot = workdir / f"segment-{index}-snapshot.db"
    build_snapshot(segment.snapshot, base, snapshot)
    shares = seeded_share_tokens(snapshot, base.target.share_tokens)
    principals = known_principals(snapshot, base.target.principals)
    for version in (base, head):
        db = workdir / f"segment-{index}-{version.name}.db"
        shutil.copyfile(snapshot, db)
        version.principals = {}
        version.share_tokens = {h: shares[h] for h in shares}
        try:
            version.start(db)
        except StartupError as error:
            if version is base:
                raise ReplayError(str(error)) from error
            raise HeadFailed(f"head crashed at startup: {error}") from error

    for order, record in enumerate(segment.requests, 1):
        outcome.recorded += 1
        route = (record["method"], record["route"]) if record.get("route") else None
        if route:
            outcome.recorded_routes.add(route)
        reason = _unreplayable(record, principals, base)
        if reason:
            outcome.skipped[reason] = outcome.skipped.get(reason, 0) + 1
            continue
        responses = {}
        for version in (base, head):
            method, path, headers, body = _rebuild(record, version)
            try:
                responses[version.name] = version.send(method, path, headers, body)
            except CrashError as error:
                if version is base:
                    raise ReplayError(str(error)) from error
                raise HeadFailed(f"head crashed during the replay: {error}") from error
            _learn_issued(record, version, responses[version.name])
        outcome.replayed += 1
        if route:
            outcome.replayed_routes.add(route)
        shown = record["path"] + (f"?{record['query']}" if record.get("query") else "")
        _compare(record, responses, outcome, f"{index}.{order}", shown)

    for version in (base, head):
        version.stop()


def _unreplayable(record: dict[str, Any], principals: set[str], base: Version) -> str | None:
    if record.get("body_kind") in ("opaque", "truncated"):
        return f"{record['body_kind']} request body"
    principal = record.get("principal")
    if principal and principal not in principals and principal not in base.principals:
        return "principal not in the snapshot"
    for value in (record.get("path_params") or {}).values():
        if str(value).startswith("sha256:") and value[7:] not in base.share_tokens:
            return "share token not in the snapshot"
    return None


def _rebuild(record: dict[str, Any], version: Version):
    params = {
        name: version.share_tokens[value[7:]] if str(value).startswith("sha256:") else value
        for name, value in (record.get("path_params") or {}).items()
    }
    path = record["route"].format(**params) if record.get("route") and params else record["path"]
    if record.get("query"):
        path = f"{path}?{record['query']}"
    headers = dict(record.get("headers") or {})
    if principal := record.get("principal"):
        headers[PRINCIPAL_HEADER] = version.principals.get(principal, principal)
    if record.get("arrived_at"):
        headers[NOW_HEADER] = record["arrived_at"]
    body = None
    if record.get("body_kind") == "json":
        body = json.dumps(record["body"]).encode()
        headers.setdefault("content-type", "application/json")
    return record["method"], path, headers, body


def _learn_issued(record: dict[str, Any], version: Version, response) -> None:
    issued = (record.get("response") or {}).get("issued") or {}
    if not issued:
        return
    _, content_type, body = response
    if not (content_type or "").startswith("application/json"):
        return
    try:
        data = json.loads(body)
    except ValueError:
        return
    for name, recorded in issued.items():
        token = data.get(name) if isinstance(data, dict) else None
        if isinstance(token, str):
            recorded_hash = recorded.removeprefix("sha256:")
            version.principals[recorded_hash] = hashlib.sha256(token.encode()).hexdigest()
            version.share_tokens[recorded_hash] = token


def _compare(record, responses, outcome: Outcome, order: str, path: str) -> None:
    (b_status, b_type, b_body), (h_status, h_type, h_body) = responses["base"], responses["head"]
    recorded_status = (record.get("response") or {}).get("status")
    if recorded_status is not None and b_status != recorded_status:
        outcome.fidelity_mismatches.append(
            {
                "order": order,
                "method": record["method"],
                "path": path,
                "recorded_status": recorded_status,
                "base_status": b_status,
            }
        )
    base_norm = (b_status, _media(b_type), normalize_body(b_type, b_body))
    head_norm = (h_status, _media(h_type), normalize_body(h_type, h_body))
    if base_norm == head_norm:
        return
    outcome.diffs.append(
        {
            "order": order,
            "method": record["method"],
            "route": record.get("route") or "(no route)",
            "path": path,
            "status": [b_status, h_status],
            "content_type": [_media(b_type), _media(h_type)],
            "changes": body_changes(base_norm[2], head_norm[2]),
        }
    )


def _media(content_type: str | None) -> str | None:
    return content_type.split(";")[0].strip() if content_type else None


# -- orchestration -----------------------------------------------------------------------------


def run_replay(
    repo: Path, base_ref: str, head_ref: str, recordings: Path, out: Path, env_mode: str = "uv"
) -> tuple[int, dict[str, Any]]:
    """Run the whole replay; returns the exit code and the report document.

    Every failure of the harness itself is a replay error (exit 2), never a gate result.
    """
    # Subprocesses run inside the worktrees, so every path they get must be absolute.
    repo, recordings, out = repo.resolve(), recordings.resolve(), out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {"base": {"ref": base_ref}, "head": {"ref": head_ref}, "env": env_mode}
    worktrees: list[Path] = []
    versions: list[Version] = []
    try:
        segments = plan_segments(load_events(recordings))
        if not segments:
            raise ReplayError(f"no recorded runs in {recordings}")
        root = Path(_git(repo, "rev-parse", "--show-toplevel"))
        workdir = out / "work"
        shutil.rmtree(workdir, ignore_errors=True)
        workdir.mkdir(parents=True)
        for name, ref in (("base", base_ref), ("head", head_ref)):
            sha = _git(root, "rev-parse", "--verify", f"{ref}^{{commit}}")
            path = (root / "var" / "replay" / "worktrees" / f"{name}-{sha[:12]}").resolve()
            if path.exists():
                _git(root, "worktree", "remove", "--force", str(path))
            _git(root, "worktree", "add", "--detach", str(path), sha)
            worktrees.append(path)
            report[name]["sha"] = sha
        try:  # the base commit's policy governs both versions
            policy = load_policy(worktrees[0] / ".unship/policy.yml")
        except PolicyError as error:
            raise ReplayError(f"base commit policy: {error}") from error
        target = require_replay(policy.project.replay)
        for name, path in zip(("base", "head"), worktrees, strict=True):
            sha = report[name]["sha"]
            file = target.app.split(":")[0].replace(".", "/") + ".py"
            if not (path / file).exists():
                raise ReplayError(f"{name} commit {sha[:12]} has no {file}")
            log = out / f"{name}.log"
            log.write_text("")
            versions.append(Version(name, sha, path, env_mode, log, target))
        base, head = versions
        outcome = Outcome()
        for index, segment in enumerate(segments, 1):
            replay_segment(segment, base, head, workdir, outcome, index)
        if outcome.fidelity_mismatches:
            report.update(_summary(outcome, policy, segments))
            raise ReplayError(
                f"the base version did not reproduce {len(outcome.fidelity_mismatches)} "
                "recorded statuses, so the replay does not match production"
            )
        report.update(_summary(outcome, policy, segments))
        code = EXIT_PASS if report["gate"]["passed"] else EXIT_GATE_FAILED
    except HeadFailed as error:
        report["result"] = "gate_failed"
        report["error"] = str(error)
        code = EXIT_GATE_FAILED
    except ReplayError as error:
        report["result"] = "replay_error"
        report["error"] = str(error)
        code = EXIT_REPLAY_ERROR
    except Exception as error:  # a bug or broken input in the harness: never a verdict
        report["result"] = "replay_error"
        report["error"] = f"unexpected {type(error).__name__}: {error}\n" + "".join(
            traceback.format_exception(error)[-6:]
        )
        code = EXIT_REPLAY_ERROR
    finally:
        for version in versions:
            version.stop()
        for path in worktrees:
            subprocess.run(
                ["git", "worktree", "remove", "--force", str(path)], cwd=repo, capture_output=True
            )
    report["exit_code"] = code
    (out / "replay-report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    (out / "replay-report.md").write_text(render_markdown(report))
    return code, report


def _summary(outcome: Outcome, policy, segments: list[Segment]) -> dict[str, Any]:
    live = sorted(outcome.recorded_routes)
    hit = sorted(outcome.replayed_routes)
    coverage = len(hit) / len(live) if live else 0.0
    criteria = policy.merge_criteria
    passed = (
        len(outcome.diffs) <= criteria.replay_max_diffs
        and coverage >= criteria.replay_min_live_route_coverage
    )
    return {
        "result": "pass" if passed else "gate_failed",
        "segments": [
            {"snapshot": s.snapshot, "instances": s.instances, "requests": len(s.requests)}
            for s in segments
        ],
        "coverage": {
            "recorded": outcome.recorded,
            "replayed": outcome.replayed,
            "skipped": dict(sorted(outcome.skipped.items())),
            "live_routes": len(live),
            "live_routes_hit": len(hit),
            "live_route_coverage": round(coverage, 4),
            "missed_routes": [f"{m} {r}" for m, r in sorted(set(live) - set(hit))],
        },
        "diffs": outcome.diffs,
        "fidelity_mismatches": outcome.fidelity_mismatches[:20],
        "gate": {
            "passed": passed,
            "replay_max_diffs": criteria.replay_max_diffs,
            "replay_min_live_route_coverage": criteria.replay_min_live_route_coverage,
        },
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entry point; the exit code is the gate result."""
    parser = argparse.ArgumentParser(description="Replay recorded traffic against two commits.")
    parser.add_argument("--base", required=True, help="commit the recording came from")
    parser.add_argument("--head", required=True, help="commit to check")
    parser.add_argument("--recordings", type=Path, default=Path("recordings"))
    parser.add_argument("--out", type=Path, default=Path("var/unship/replay"))
    parser.add_argument("--repo", type=Path, default=Path("."))
    parser.add_argument("--env", choices=["uv", "shared"], default="uv")
    args = parser.parse_args(argv)
    code, report = run_replay(args.repo, args.base, args.head, args.recordings, args.out, args.env)
    print(render_markdown(report).splitlines()[2])
    print(f"wrote {args.out / 'replay-report.md'} (exit {code})")
    return code


if __name__ == "__main__":
    sys.exit(main())
