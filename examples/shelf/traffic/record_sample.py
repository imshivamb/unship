"""Regenerate the committed sample recording in ``recordings/sample/``.

Runs Shelf in-process on a freshly seeded temporary database with recording on, and sends
normal-mode traffic through it. Run with ``python -m traffic.record_sample``.

The sample is public, so it is made with public keys only: the dev seed key (any
``SHELF_SEED_KEY`` in the environment is ignored) and the redaction key below. Every user
in it is a fake seeded or generated teammate, so knowing these keys reveals nothing real.
"""

import argparse
import os
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from app.db import connect
from app.main import create_app
from app.seed import seed
from traffic.generate import TrafficGenerator, in_process_sender, summarize

SAMPLE_REDACTION_KEY = "sample-only-not-secret"
SAMPLE_DIR = Path("recordings/sample")


SAMPLE_SEED = 6  # 200 requests with this seed include three sign-ups, so pseudonyms show


def record_sample(out: Path, requests: int = 200, seed_value: int = SAMPLE_SEED) -> Path:
    """Write a fresh sample recording into ``out``, replacing any previous one."""
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.jsonl"):
        old.unlink()
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "shelf.db"
        os.environ.pop("SHELF_SEED_KEY", None)
        os.environ.update(
            SHELF_DB=str(db_path),
            UNSHIP_RECORDING="file",
            UNSHIP_RECORDING_DIR=str(out),
            UNSHIP_REDACTION_KEY=SAMPLE_REDACTION_KEY,
            UNSHIP_SNAPSHOT_REF="seed:7",
            UNSHIP_SNAPSHOT_SCOPE="instance",
        )
        with connect(db_path) as conn:
            seed(conn)
        client = TestClient(create_app())
        # Build the generator before startup so its own token derivation in app.seed is
        # not counted as app calls; counting starts when the client enters.
        generator = TrafficGenerator(in_process_sender(client), seed=seed_value)
        with client:
            sent = generator.run(requests)
    print(summarize(sent)["by_status"])
    (path,) = out.glob("*.jsonl")
    return path


def main(argv: list[str] | None = None) -> None:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=SAMPLE_DIR)
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--seed", type=int, default=SAMPLE_SEED)
    args = parser.parse_args(argv)
    print(f"wrote {record_sample(args.out, args.requests, args.seed)}")


if __name__ == "__main__":
    main()
