"""CI recording sources, and the mapper's recorded window on a fresh CI recording."""

import json
from pathlib import Path

import jsonschema
import pytest

from repo_helpers import copy_working_tree
from unship.analyze.candidates import main as mapper_main
from unship.collect.recordings import RecordingError, obtain
from unship.collect.recordings import main as recordings_main
from unship.evidence import SCHEMA_FILE


def lines(directory: Path) -> list[dict]:
    (path,) = directory.glob("*.jsonl")
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_generated_recording_feeds_the_mapper_with_a_recorded_window(tmp_path) -> None:
    repo = copy_working_tree(tmp_path / "repo")
    out = tmp_path / "rec"
    summary = obtain("generate", repo, out, ref="HEAD", requests=600, env_mode="shared")
    assert summary["requests"] == 600 and set(summary["by_status"]) <= {"200", "201", "204", "404"}
    events = lines(out)
    assert events[0]["type"] == "unship.start" and events[-1]["type"] == "unship.stop"
    assert events[0]["snapshot"] == {"ref": "seed:7", "scope": "instance"}
    schema = json.loads((SCHEMA_FILE.parent / "usage-events.v1.json").read_text())
    for event in events:
        jsonschema.validate(event, schema)  # the recorder writes the Collector contract
    requests = [e for e in events if e["type"] == "unship.request"]
    assert len(requests) == 601 and requests[0]["route"] == "/healthz"  # + readiness probe
    assert not list((repo / "var" / "replay" / "worktrees").iterdir())  # cleaned up

    report = tmp_path / "usage"
    code = mapper_main(
        [
            "--recordings",
            str(out),
            "--repo",
            str(repo),
            "--out",
            str(report),
            "--window",
            "recorded",
            "--recency",
            "0m",
        ]
    )
    data = json.loads((report / "evidence.json").read_text())
    assert code == 0 and data["status"] == "ok", data["problems"]
    assert data["window"]["start"] == events[0]["started_at"][:19] + "+00:00"
    assert data["usage"]["requests"] == 601 and data["usage"]["gaps"] == []


def test_other_sources(tmp_path, capsys) -> None:
    source = tmp_path / "prod"
    source.mkdir()
    (source / "a.jsonl").write_text("{}\n")
    assert obtain(f"dir:{source}", tmp_path, tmp_path / "out") == {
        "source": f"dir:{source}",
        "files": 1,
    }
    with pytest.raises(RecordingError, match="unknown recording source"):
        obtain("nowhere", tmp_path, tmp_path / "out2")
    assert recordings_main(["--source", "nowhere", "--out", str(tmp_path / "o")]) == 2
    assert "unknown recording source" in capsys.readouterr().err
