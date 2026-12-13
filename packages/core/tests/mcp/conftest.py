"""A seeded repo copy with the artifacts CI would produce: recordings, the usage mapper's
candidates.json and a replay report."""

import shutil
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connect
from app.main import create_app
from app.seed import seed
from repo_helpers import copy_working_tree
from traffic.generate import TrafficGenerator, in_process_sender
from unship.analyze.candidates import map_usage, write_outputs
from unship.analyze.evidence import load_events
from unship.mcp.tools import Workspace
from unship.policy import load_policy
from unship.prove.replay import run_replay


@pytest.fixture(scope="session")
def built(tmp_path_factory) -> tuple[Path, Path, datetime]:
    """(repo, recordings, now): the read-only master copy; tests that write use a clone."""
    tmp = tmp_path_factory.mktemp("mcp")
    repo = copy_working_tree(tmp / "repo")
    recordings = tmp / "recordings"
    with pytest.MonkeyPatch.context() as mp:
        mp.delenv("SHELF_SEED_KEY", raising=False)
        mp.setenv("SHELF_DB", str(tmp / "shelf.db"))
        mp.setenv("UNSHIP_RECORDING", "file")
        mp.setenv("UNSHIP_RECORDING_DIR", str(recordings))
        mp.setenv("UNSHIP_REDACTION_KEY", "k")
        mp.setenv("UNSHIP_SNAPSHOT_REF", "seed:7")
        with connect(tmp / "shelf.db") as conn:
            seed(conn)
        client = TestClient(create_app())
        generator = TrafficGenerator(in_process_sender(client), seed=42)
        with client:
            generator.run(1500)
    events = load_events(recordings)
    start = datetime.fromisoformat(events[0]["started_at"])
    now = datetime.fromisoformat(events[-1]["ts"])
    policy = load_policy(repo / ".unship/policy.yml").with_windows(
        observation=timedelta(seconds=int((now - start).total_seconds())), recency=timedelta(0)
    )
    write_outputs(map_usage(repo, events, policy, now), repo / "var/unship")
    run_replay(repo, "main", "main", recordings, repo / "var/unship/replay", "shared")
    return repo, recordings, now


@pytest.fixture
def workspace(built) -> Workspace:
    repo, recordings, _ = built
    return Workspace.at(repo, recordings=recordings)


@pytest.fixture
def writable(built, tmp_path) -> Workspace:
    """A private clone (with .git) for tests that change the working tree."""
    repo, recordings, _ = built
    clone = tmp_path / "repo"
    shutil.copytree(repo, clone)
    rec = tmp_path / "recordings"
    shutil.copytree(recordings, rec)
    return Workspace.at(clone, recordings=rec)
