"""Each tool on the seeded repo, the refusals, and the no-side-effect rule."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from repo_helpers import git
from unship import audit
from unship.mcp.tools import (
    TOOLS,
    apply_resurrection_tool,
    apply_tombstone_tool,
    get_candidates,
    get_item_evidence,
    get_policy,
    get_replay_report,
    get_tombstone_decisions,
    record_decision,
)

# Asserts the seeded demo state in demo/seeded_cruft.md (see pyproject markers).
pytestmark = pytest.mark.ground_truth

ITEM = "GET /stats/year-in-review"


def tree_hash(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        digest.update(str(path.relative_to(root)).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def test_read_tools_report_the_seeded_repo_and_change_nothing(workspace) -> None:
    before = tree_hash(workspace.repo), tree_hash(workspace.recordings)

    policy = get_policy(workspace)
    assert policy["ok"] and policy["data"]["mode"] == "hands-off"
    assert {
        "glob": "app/routes/billing.py",
        "reason": "payments and the payment provider webhook",
    } in policy["data"]["protected_paths"]

    candidates = get_candidates(workspace)
    assert candidates["ok"] and candidates["data"]["status"] == "ok"
    assert len(candidates["data"]["candidates"]) == 10
    assert {c["symbol"]: c["phase"] for c in candidates["data"]["candidates"]}[ITEM] == "tombstone"
    assert "10 candidates, 1 escalated" in candidates["summary"]

    dead = get_item_evidence(workspace, "app.services.spreadsheets:build_workbook")
    assert dead["data"]["verdict"] == "candidate"
    assert dead["data"]["entry"]["symbol"] == "GET /collections/{collection_id}/export.xlsx"
    escalated = get_item_evidence(workspace, "app.routes.export:neutralize_formula")
    assert escalated["data"]["verdict"] == "escalated"
    protected = get_item_evidence(workspace, "GET /admin/billing/invoices")
    assert protected["data"]["entry"]["reason"] == "protected-policy"
    in_module = get_item_evidence(workspace, "app.middleware.recorder:principal")
    assert in_module["data"]["entry"]["symbol"] == "app.middleware.recorder:*"
    live = get_item_evidence(workspace, "GET /search")
    assert live["ok"] and live["data"]["verdict"] == "alive"
    assert live["data"]["entry"]["evidence"]["requests"] > 0

    decisions = get_tombstone_decisions(workspace, now="2026-10-06T12:00:00+00:00")
    assert decisions["ok"] and decisions["data"]["decisions"] == []

    replay = get_replay_report(workspace)
    assert replay["ok"] and replay["data"]["exit_code"] == 0
    assert "0 behavior differences across" in replay["summary"]
    assert "covering 22/22 live routes" in replay["data"]["headline"]

    assert (tree_hash(workspace.repo), tree_hash(workspace.recordings)) == before


def test_apply_tombstone_edits_the_working_tree_and_never_commits(writable) -> None:
    commits = git(writable.repo, "rev-list", "--count", "HEAD")
    result = apply_tombstone_tool(writable, ITEM, now="2026-10-06T12:00:00+00:00")
    assert result["ok"], result["summary"]
    assert result["data"]["changed_files"] == [
        ".unship/audit.jsonl",
        "app/routes/stats.py",
        "app/tombstones.json",
    ]
    assert "Nothing is committed" in result["summary"]
    assert "## Tombstone: `GET /stats/year-in-review`" in result["data"]["mr_section"]
    assert git(writable.repo, "rev-list", "--count", "HEAD") == commits
    status = git(writable.repo, "status", "--porcelain")
    assert "app/routes/stats.py" in status and "app/tombstones.json" in status

    # The change is in the audit trail, tied to the evidence it was made on.
    (entry,) = audit.read(writable.repo / audit.AUDIT_FILE)
    assert (entry["event"], entry["item"], entry["actor"]["type"]) == ("tombstone", ITEM, "agent")
    assert entry["evidence"] == audit.evidence_hash(writable.evidence)
    assert audit.main(["verify", "--repo", str(writable.repo)]) == 0
    trail = writable.repo / audit.AUDIT_FILE
    trail.write_text(trail.read_text().replace('"mode":"observe"', '"mode":"block"'))
    assert audit.main(["verify", "--repo", str(writable.repo)]) == 1
    refused = record_decision(writable, ITEM, "skip", "a reason")
    assert not refused["ok"] and "audit trail is broken" in refused["summary"]


def test_write_tools_refuse_unsafe_requests(writable) -> None:
    def summary(item: str) -> str:
        result = apply_tombstone_tool(writable, item)
        assert not result["ok"]
        return result["summary"]

    assert summary("GET /admin/billing/invoices") == (
        "Refused: GET /admin/billing/invoices is protected (protected-policy: "
        "app/routes/billing.py: payments and the payment provider webhook)."
    )
    assert "escalated to a human" in summary("app.routes.export:neutralize_formula")
    assert "removed directly" in summary("openpyxl")
    assert "is alive" in summary("GET /search")
    assert "not a top-level candidate" in summary("app.services.spreadsheets:build_workbook")

    resurrect = apply_resurrection_tool(writable, "ts-unknown")
    assert not resurrect["ok"] and "there is no tombstone" in resurrect["summary"]


def test_report_only_mode_and_stale_reports_refuse_writes(writable) -> None:
    policy = writable.policy.read_text()
    writable.policy.write_text(policy.replace("mode: hands-off", "mode: report-only"))
    result = apply_tombstone_tool(writable, ITEM)
    assert not result["ok"] and "report-only" in result["summary"]
    writable.policy.write_text(policy)

    (writable.repo / "NOTE.md").write_text("a newer commit\n")
    git(writable.repo, "add", "NOTE.md")
    git(writable.repo, "commit", "-q", "-m", "newer")
    result = apply_tombstone_tool(writable, ITEM)
    assert not result["ok"]
    assert "Run unship scan again on the current commit" in result["summary"]
    assert result["data"]["head"] != result["data"]["report_commit"]


def test_apply_resurrection_needs_hits_and_marks_keep(writable) -> None:
    tombstone = apply_tombstone_tool(writable, ITEM, now="2026-10-06T12:00:00+00:00")
    ident = tombstone["data"]["tombstone"]["id"]
    no_hits = apply_resurrection_tool(writable, ident)
    assert not no_hits["ok"] and "no recorded hits" in no_hits["summary"]

    hit = {
        "type": "unship.tombstone_hit",
        "instance": "late",
        "seq": 1,
        "id": ident,
        "ts": "2026-10-07T09:00:00.000+00:00",
        "method": "GET",
        "route": "/stats/year-in-review",
        "mode": "observe",
    }
    (writable.recordings / "late.jsonl").write_text(json.dumps(hit) + "\n")
    decisions = get_tombstone_decisions(writable, now="2026-10-07T10:00:00+00:00")
    assert decisions["data"]["decisions"][0]["decision"] == "resurrect"

    result = apply_resurrection_tool(writable, ident, now="2026-10-07T10:00:00+00:00")
    assert result["ok"], result["summary"]
    assert "Recorded production traffic then called it 1 times" in result["data"]["issue_text"]
    source = (writable.repo / "app/routes/stats.py").read_text()
    assert "# unship: keep (resurrected 2026-10-07" in source and "@tombstoned" not in source


def test_cli_prints_the_tool_result(workspace) -> None:
    command = [
        sys.executable,
        "-m",
        "unship.mcp.cli",
        "--repo",
        str(workspace.repo),
        "--recordings",
        str(workspace.recordings),
        "get_item_evidence",
        "--symbol",
        "openpyxl",
    ]
    done = subprocess.run(command, capture_output=True, text=True)
    assert done.returncode == 0
    assert json.loads(done.stdout) == get_item_evidence(workspace, "openpyxl")
    assert set(TOOLS) == {
        "get_policy",
        "get_candidates",
        "get_item_evidence",
        "get_tombstone_decisions",
        "get_replay_report",
        "apply_tombstone",
        "apply_resurrection",
        "record_decision",
    }


def test_record_decision_checks_the_verdict_against_report_and_policy(writable) -> None:
    def refused(item: str, verdict: str) -> str:
        result = record_decision(writable, item, verdict, "evidence cited")
        assert not result["ok"]
        return result["summary"]

    assert "is protected" in refused("GET /admin/billing/invoices", "tombstone")
    assert "removed directly" in refused("openpyxl", "tombstone")
    assert "phase tombstone, not remove" in refused(ITEM, "remove")
    assert "not a tombstone with hits" in refused(ITEM, "resurrect")
    assert "verdict must be one of" in refused(ITEM, "delete")
    assert "needs a reason" in record_decision(writable, ITEM, "tombstone", " ")["summary"]

    ok = record_decision(writable, "search_ranking_v2", "remove", "config true, branch never ran")
    assert ok["ok"], ok["summary"]
    ok = record_decision(writable, ITEM, "tombstone", "0 requests, 0 calls in the window")
    assert ok["ok"], ok["summary"]
    saved = json.loads((writable.repo / "var/unship/decision.json").read_text())
    assert (saved["item"], saved["verdict"]) == (ITEM, "tombstone")
    assert record_decision(writable, "GET /admin/billing/invoices", "skip", "protected")["ok"]
