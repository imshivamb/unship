"""Where a CI job gets its recordings from.

Run with::

    unship record --source generate --ref <commit> --out ci-recordings
    unship record --source dir:recordings --out ci-recordings

``generate`` checks the commit out as a git worktree, seeds the snapshot database, starts
the production app with recording on, drives it with the traffic generator over HTTP and
stops it cleanly, so the recording ends with a stop marker. ``dir:<path>`` copies existing
recording files.

Exit codes: 0 done, 2 the recordings could not be obtained.
"""

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

from unship.prove.replay import ReplayError, StartupError, Version, _git, build_snapshot

SNAPSHOT = {"ref": "seed:7", "scope": "instance"}
RECORDING_KEY = "ci-recording-not-secret"  # pseudonyms in throwaway CI recordings


class RecordingError(Exception):
    """The recordings could not be obtained (exit 2)."""


def obtain(
    source: str,
    repo: Path,
    out: Path,
    ref: str = "HEAD",
    requests: int = 600,
    env_mode: str = "uv",
    mode: str = "normal",
    seed: int = 42,
) -> dict:
    """Fill ``out`` with recording files from ``source``; return a short summary."""
    repo, out = repo.resolve(), out.resolve()  # subprocesses run inside a worktree
    out.mkdir(parents=True, exist_ok=True)
    if source == "generate":
        return generate(repo, ref, out, requests, env_mode, mode, seed)
    if source.startswith("dir:"):
        files = sorted(Path(source[4:]).glob("*.jsonl"))
        if not files:
            raise RecordingError(f"no *.jsonl recordings in {source[4:]}")
        for path in files:
            shutil.copy2(path, out / path.name)
        return {"source": source, "files": len(files)}
    raise RecordingError(f"unknown recording source {source!r}")


def generate(
    repo: Path, ref: str, out: Path, requests: int, env_mode: str, mode: str, seed: int
) -> dict:
    """Record generated traffic against ``ref`` running in its own worktree."""
    # The traffic generator belongs to the Shelf demo app; only this source needs it.
    from traffic.generate import TrafficGenerator, http_sender, summarize

    root = Path(_git(repo, "rev-parse", "--show-toplevel"))
    sha = _git(root, "rev-parse", "--verify", f"{ref}^{{commit}}")
    worktree = (root / "var" / "replay" / "worktrees" / f"record-{sha[:12]}").resolve()
    work = out.parent / f".{out.name}-work"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    if worktree.exists():
        _git(root, "worktree", "remove", "--force", str(worktree))
    _git(root, "worktree", "add", "--detach", str(worktree), sha)
    version = Version("record", sha, worktree, env_mode, work / "record.log")
    try:
        db = work / "shelf.db"
        build_snapshot(SNAPSHOT, version, db)
        version.start(
            db,
            app="main",
            extra_env={
                "UNSHIP_RECORDING": "file",
                "UNSHIP_RECORDING_DIR": str(out.resolve()),
                "UNSHIP_REDACTION_KEY": RECORDING_KEY,
                "UNSHIP_SNAPSHOT_REF": SNAPSHOT["ref"],
                "UNSHIP_SNAPSHOT_SCOPE": SNAPSHOT["scope"],
            },
        )
        sent = TrafficGenerator(http_sender(version.base_url), mode=mode, seed=seed).run(requests)
    except (ReplayError, StartupError) as error:
        raise RecordingError(str(error)) from error
    finally:
        version.stop()  # SIGTERM: the app shuts down cleanly and writes its stop marker
        subprocess.run(
            ["git", "worktree", "remove", "--force", str(worktree)], cwd=root, capture_output=True
        )
        shutil.rmtree(work, ignore_errors=True)
    summary = summarize(sent)
    if any(int(status) >= 500 for status in summary["by_status"]):
        raise RecordingError(f"the recorded run answered 5xx: {summary['by_status']}")
    return {
        "source": "generate",
        "commit": sha,
        "requests": summary["requests"],
        "by_status": summary["by_status"],
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description="Obtain recordings for a CI job.")
    parser.add_argument("--source", default="generate", help="generate | dir:<path>")
    parser.add_argument("--ref", default="HEAD", help="commit to record against (generate)")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repo", type=Path, default=Path("."))
    parser.add_argument("--requests", type=int, default=600)
    parser.add_argument("--mode", choices=["normal", "rare"], default="normal")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--env", choices=["uv", "shared"], default="uv")
    args = parser.parse_args(argv)
    try:
        summary = obtain(
            args.source,
            args.repo,
            args.out,
            args.ref,
            args.requests,
            args.env,
            args.mode,
            args.seed,
        )
    except RecordingError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
