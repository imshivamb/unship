"""What git knows about a piece of code: when it last changed (``git blame``, for the recency
window) and which commit introduced it (for its origin story)."""

import re
import subprocess
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any

UNCOMMITTED = "0" * 40
_PULL = re.compile(r"\(#(\d+)\)\s*$")  # how GitHub titles a squash merge
_ISSUE = re.compile(r"\b[A-Z][A-Z0-9]+-\d+\b")


@cache
def _blame(repo: Path, file: str) -> dict[int, datetime | None]:
    """Line number -> author time of the commit that last changed it (None: uncommitted)."""
    result = subprocess.run(
        ["git", "blame", "--porcelain", "--", file],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return {}
    times: dict[str, datetime | None] = {}
    line_commits: dict[int, str] = {}
    current = ""
    for row in result.stdout.splitlines():
        parts = row.split(" ")
        if len(parts) >= 3 and len(parts[0]) == 40 and parts[1].isdigit():
            current = parts[0]
            line_commits[int(parts[2])] = current
        elif row.startswith("author-time ") and current != UNCOMMITTED:
            times[current] = datetime.fromtimestamp(int(parts[1]), UTC)
    return {line: times.get(sha) for line, sha in line_commits.items()}


def line_changed_at(repo: Path, file: str, line: int) -> datetime | None:
    """When ``file:line`` last changed; ``None`` if uncommitted or not tracked (treat as new)."""
    return _blame(repo.resolve(), file).get(line)


def introduced_by(repo: Path, text: str | None, file: str) -> dict[str, Any] | None:
    """The oldest commit that added ``text`` to ``file``: its author, date, pull request and
    issue keys. Without a text, the commit that added the file.

    ``None`` when git cannot know: outside git, in a shallow clone, or not committed yet.
    """

    def git(*args: str) -> str:
        done = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
        return done.stdout if done.returncode == 0 else ""

    if git("rev-parse", "--is-shallow-repository").strip() != "false":
        return None
    commits = git(
        "log",
        "--reverse",
        "--format=%H%x1f%an%x1f%aI%x1f%s%x1f%b%x1e",
        *([f"-S{text}"] if text else []),
        "--",
        file,
    )
    if not commits.strip():
        return None
    sha, author, date, subject, body = commits.split("\x1e")[0].strip("\n").split("\x1f")
    pull = _PULL.search(subject)
    return {
        "commit": sha,
        "author": author,
        "date": date,
        "title": _PULL.sub("", subject).strip(),
        "pull_request": int(pull.group(1)) if pull else None,
        "issues": sorted(set(_ISSUE.findall(f"{subject}\n{body}"))),
    }
