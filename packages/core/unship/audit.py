"""The audit trail: an append-only, hash-chained record of every change Unship makes.

Each line of ``.unship/audit.jsonl`` is one entry. An entry carries the hash of the entry
before it, so editing, removing or reordering any past entry breaks the chain, and
``unship audit verify`` finds where. The file is committed together with the change it
records, so the trail travels with the code.

Every entry names the actor (``human``, ``agent`` or ``ci``), the item and the hash of the
evidence document the decision was made on.

Run with::

    unship audit verify [--repo .]
"""

import argparse
import hashlib
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

AUDIT_FILE = ".unship/audit.jsonl"
GENESIS = "0" * 64
ACTOR_TYPES = ("human", "agent", "ci")


class AuditError(ValueError):
    """The audit trail is broken: an entry was changed, removed or reordered."""


def default_actor() -> dict[str, str]:
    """``ci`` inside GitHub Actions, otherwise the human at the keyboard."""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return {"type": "ci", "name": os.environ.get("GITHUB_WORKFLOW", "github-actions")}
    return {"type": "human", "name": os.environ.get("USER", "unknown")}


def evidence_hash(path: Path) -> str | None:
    """SHA-256 of an evidence document file, or ``None`` when there is none."""
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def append(
    repo: Path,
    event: str,
    item: str,
    actor: dict[str, str],
    evidence: str | None,
    data: dict[str, Any],
    now: datetime | None = None,
) -> dict[str, Any]:
    """Append one entry to the repo's audit trail and return it."""
    if actor.get("type") not in ACTOR_TYPES:
        raise AuditError(f"actor type must be one of {', '.join(ACTOR_TYPES)}")
    path = repo / AUDIT_FILE
    entries = read(path)
    verify(entries)
    entry = {
        "seq": len(entries) + 1,
        "ts": (now or datetime.now(UTC)).isoformat(timespec="seconds"),
        "event": event,
        "item": item,
        "actor": actor,
        "evidence": evidence,
        "data": data,
        "prev": entries[-1]["hash"] if entries else GENESIS,
    }
    entry["hash"] = _hash(entry)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        handle.write(json.dumps(entry, sort_keys=True, separators=(",", ":")) + "\n")
    return entry


def read(path: Path) -> list[dict[str, Any]]:
    """All entries in an audit file, in file order."""
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def verify(entries: list[dict[str, Any]]) -> None:
    """Raise ``AuditError`` at the first entry that breaks the chain."""
    prev = GENESIS
    for number, entry in enumerate(entries, 1):
        if entry.get("seq") != number:
            raise AuditError(f"entry {number} has seq {entry.get('seq')}: removed or reordered")
        if entry.get("prev") != prev:
            raise AuditError(f"entry {number} does not follow entry {number - 1}")
        if entry.get("hash") != _hash(entry):
            raise AuditError(f"entry {number} was changed after it was written")
        prev = entry["hash"]


def _hash(entry: dict[str, Any]) -> str:
    body = {k: v for k, v in entry.items() if k != "hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def main(argv: list[str] | None = None) -> int:
    """CLI entry point: exit 0 when the trail is intact, 1 when it is broken."""
    parser = argparse.ArgumentParser(description="Check the Unship audit trail.")
    parser.add_argument("action", choices=["verify"])
    parser.add_argument("--repo", type=Path, default=Path("."))
    args = parser.parse_args(argv)
    entries = read(args.repo / AUDIT_FILE)
    try:
        verify(entries)
    except AuditError as error:
        print(f"broken: {error}", file=sys.stderr)
        return 1
    print(f"intact: {len(entries)} entries")
    return 0


if __name__ == "__main__":
    sys.exit(main())
