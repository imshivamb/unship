"""When code last changed, from ``git blame``; used for the recency window."""

import subprocess
from datetime import UTC, datetime
from functools import cache
from pathlib import Path

UNCOMMITTED = "0" * 40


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
