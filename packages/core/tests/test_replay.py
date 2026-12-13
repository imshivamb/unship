"""Replay prover end to end: real git worktrees, real servers, recorded traffic.

The fixture copies the current working tree into a temporary git repo as the base
commit, records traffic against it, and adds one commit per scenario on top.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connect
from app.main import create_app
from app.seed import USERS, seed, token_for
from repo_helpers import copy_working_tree, git
from traffic.generate import TrafficGenerator, in_process_sender
from unship.prove.replay import EXIT_GATE_FAILED, EXIT_PASS, EXIT_REPLAY_ERROR, run_replay

# Asserts the seeded demo state in demo/seeded_cruft.md (see pyproject markers).
pytestmark = pytest.mark.ground_truth


@pytest.fixture(scope="module")
def repo(tmp_path_factory) -> Path:
    """The current working tree as the base commit of a throwaway repo."""
    return copy_working_tree(tmp_path_factory.mktemp("repo"))


def record(directory: Path, db: Path, session) -> Path:
    """Run ``session(client)`` against a freshly seeded Shelf with recording on."""
    with pytest.MonkeyPatch.context() as mp:
        mp.delenv("SHELF_SEED_KEY", raising=False)
        mp.setenv("SHELF_DB", str(db))
        mp.setenv("UNSHIP_RECORDING", "file")
        mp.setenv("UNSHIP_RECORDING_DIR", str(directory))
        mp.setenv("UNSHIP_REDACTION_KEY", "replay-test")
        mp.setenv("UNSHIP_SNAPSHOT_REF", "seed:7")
        with connect(db) as conn:
            seed(conn)
        client = TestClient(create_app())
        prepared = session(client)
        with client:
            prepared()
    return directory


@pytest.fixture(scope="module")
def recording(tmp_path_factory) -> Path:
    """600 normal-mode requests recorded from the base code."""
    tmp = tmp_path_factory.mktemp("recording")

    def session(client):
        generator = TrafficGenerator(in_process_sender(client), seed=42)
        return lambda: generator.run(600)

    return record(tmp / "rec", tmp / "shelf.db", session)


def commit(repo: Path, branch: str, edits: dict[str, list[tuple[str, str]]], deletes=()) -> str:
    """A commit on top of base that applies ``{path: [(old, new), ...]}`` text edits."""
    git(repo, "switch", "-q", "-c", branch, "main")
    for path, pairs in edits.items():
        text = (repo / path).read_text()
        for old, new in pairs:
            assert old in text, (path, old)
            text = text.replace(old, new)
        (repo / path).write_text(text)
    for path in deletes:
        (repo / path).unlink()
    git(repo, "commit", "-q", "-am", branch)
    sha = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "-q", "main")
    return sha


def replay(repo, head, recordings, tmp_path, env="shared", base="main"):
    return run_replay(repo, base, head, recordings, tmp_path / "out", env)


FLAG_CHECK = """    if is_enabled("search_ranking_v2"):
        ranked = rank_by_relevance(rows, q)
    else:
        ranked = rank_by_recency(rows)
"""


def test_bad_mr_that_only_deletes_the_flag_config_is_caught(repo, recording, tmp_path) -> None:
    head = commit(repo, "bad-mr", {"app/flags.json": [('"search_ranking_v2": true', "")]})
    code, report = replay(repo, head, recording, tmp_path)
    assert code == EXIT_GATE_FAILED
    assert report["coverage"]["live_routes_hit"] == report["coverage"]["live_routes"] == 22
    assert report["diffs"] and {d["route"] for d in report["diffs"]} == {"/search"}
    first = report["diffs"][0]
    assert first["status"] == [200, 200]
    assert any(
        change.startswith("$: same items, new order: ids [")
        or change.startswith("$: items changed: ids [")
        for change in first["changes"]
    )
    markdown = (tmp_path / "out" / "replay-report.md").read_text()
    assert "# Replay proof: GATE FAILED" in markdown
    assert "### `GET /search`" in markdown and "-> " in markdown


RANK_BY_RECENCY = '''

def rank_by_recency(rows: Sequence[sqlite3.Row]) -> list[sqlite3.Row]:
    """Newest first."""
    return sorted(rows, key=lambda row: (row["created_at"], row["id"]), reverse=True)
'''


def test_correct_flag_removal_has_zero_diffs_with_full_coverage(repo, recording, tmp_path) -> None:
    head = commit(
        repo,
        "good-mr",
        {
            "app/flags.json": [('"search_ranking_v2": true', "")],
            "app/routes/search.py": [
                (FLAG_CHECK, "    ranked = rank_by_relevance(rows, q)\n"),
                ("from app.flags import is_enabled\n", ""),
                ("rank_by_recency, ", ""),
            ],
            "app/services/ranking.py": [(RANK_BY_RECENCY, "")],
        },
    )
    code, report = replay(repo, head, recording, tmp_path)
    assert code == EXIT_PASS, report.get("error")
    assert report["diffs"] == []
    cov = report["coverage"]
    assert (cov["recorded"], cov["replayed"], cov["skipped"]) == (600, 600, {})
    assert (cov["live_routes_hit"], cov["live_routes"]) == (22, 22)
    markdown = (tmp_path / "out" / "replay-report.md").read_text()
    assert (
        "**0 behavior differences** across 600 replayed requests, covering 22/22 live "
        "routes; 0 skipped."
    ) in markdown


def test_requests_to_a_removed_route_are_diffs(repo, recording, tmp_path) -> None:
    head = commit(
        repo,
        "remove-tags-route",
        {
            "app/routes/tags.py": [('@router.get("/tags")\n', "")],
        },
    )
    code, report = replay(repo, head, recording, tmp_path)
    assert code == EXIT_GATE_FAILED
    assert {d["route"] for d in report["diffs"]} == {"/tags"}
    assert {tuple(d["status"]) for d in report["diffs"]} == {(200, 404)}


def test_tokens_issued_during_the_window_are_followed(repo, tmp_path) -> None:
    def session(client):
        def run():
            seeded = {"Authorization": f"Bearer {token_for(USERS[1][0])}"}
            client.get("/collections", headers=seeded)
            token = client.post("/users", json={"email": "new@x.dev", "name": "N"}).json()["token"]
            auth = {"Authorization": f"Bearer {token}"}
            cid = client.post("/collections", json={"name": "Mine"}, headers=auth).json()["id"]
            client.post(
                f"/collections/{cid}/items",
                json={"url": "https://a.dev", "title": "A"},
                headers=auth,
            )
            share = client.post(f"/collections/{cid}/share", headers=auth).json()["token"]
            client.get(f"/shared/{share}")
            client.get("/users/me", headers=auth)

        return run

    recordings = record(tmp_path / "rec", tmp_path / "shelf.db", session)
    code, report = replay(repo, "main", recordings, tmp_path)
    assert code == EXIT_PASS, report.get("error")
    assert (report["coverage"]["replayed"], report["coverage"]["skipped"]) == (7, {})
    assert report["diffs"] == []


def test_replay_errors(repo, recording, tmp_path) -> None:
    no_snapshot = tmp_path / "no-snapshot"
    no_snapshot.mkdir()
    for path in recording.glob("*.jsonl"):
        lines = [json.loads(line) for line in path.read_text().splitlines()]
        lines[0].pop("snapshot")
        (no_snapshot / path.name).write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    code, report = replay(repo, "main", no_snapshot, tmp_path)
    assert code == EXIT_REPLAY_ERROR and "no snapshot reference" in report["error"]

    old = commit(repo, "before-replay-app", {}, deletes=["app/replay_app.py"])
    code, report = replay(repo, "main", recording, tmp_path, base=old)
    assert code == EXIT_REPLAY_ERROR and "has no app/replay_app.py" in report["error"]
    markdown = (tmp_path / "out" / "replay-report.md").read_text()
    assert "# Replay proof: REPLAY ERROR" in markdown


def test_removed_dependency_still_imported_fails_the_gate_under_uv(
    repo, recording, tmp_path, monkeypatch
) -> None:
    git(repo, "switch", "-q", "-c", "drop-openpyxl", "main")
    # Re-locking needs package-index data, so this step may use the network; the replay
    # below runs offline from the package cache.
    removed = subprocess.run(
        ["uv", "remove", "openpyxl", "--no-sync"],
        cwd=repo,
        capture_output=True,
        text=True,
        env={k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "UV_OFFLINE")},
    )
    assert removed.returncode == 0, removed.stderr
    git(repo, "commit", "-q", "-am", "drop openpyxl")
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "-q", "main")
    monkeypatch.setenv("UV_OFFLINE", "1")

    code, report = replay(repo, head, recording, tmp_path, env="uv")
    assert code == EXIT_GATE_FAILED
    assert report["error"].startswith("head crashed at startup")
    assert "openpyxl" in report["error"]


def test_relative_paths_as_in_ci(repo, recording, tmp_path, monkeypatch) -> None:
    """CI passes relative paths; seeding runs inside the worktree, so they must resolve."""
    shutil.copytree(recording, tmp_path / "ci-recordings")
    monkeypatch.chdir(tmp_path)
    code, report = run_replay(
        repo, "main", "main", Path("ci-recordings"), Path("replay-out"), "shared"
    )
    assert code == EXIT_PASS, report.get("error")
    assert (tmp_path / "replay-out" / "replay-report.md").exists()


def test_a_harness_crash_is_a_replay_error_with_a_report(repo, recording, tmp_path) -> None:
    broken = tmp_path / "broken"
    broken.mkdir()
    for path in recording.glob("*.jsonl"):
        lines = [json.loads(line) for line in path.read_text().splitlines()]
        for line in lines:
            line.pop("seq", None)  # malformed recording
        (broken / path.name).write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    code, report = run_replay(repo, "main", "main", broken, tmp_path / "out", "shared")
    assert code == EXIT_REPLAY_ERROR
    assert report["error"].startswith("unexpected KeyError")
    assert "# Replay proof: REPLAY ERROR" in (tmp_path / "out" / "replay-report.md").read_text()
