"""The committed sample recording is well formed and safe to publish."""

import json
import re
from pathlib import Path

import pytest
from unship.collect.recorder import Redactor

from app.seed import USERS, share_token_for, token_for
from traffic.record_sample import SAMPLE_DIR, SAMPLE_REDACTION_KEY

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def sample(monkeypatch) -> tuple[str, list[dict]]:
    monkeypatch.delenv("SHELF_SEED_KEY", raising=False)  # sample uses the dev seed key
    (path,) = (ROOT / SAMPLE_DIR).glob("*.jsonl")
    raw = path.read_text()
    return raw, [json.loads(line) for line in raw.splitlines()]


def test_sample_is_a_complete_session(sample) -> None:
    _, lines = sample
    assert lines[0]["type"] == "unship.start" and lines[-1]["type"] == "unship.stop"
    assert lines[0]["snapshot"] == {"ref": "seed:7", "scope": "instance"}
    requests = [line for line in lines if line["type"] == "unship.request"]
    assert len(requests) == lines[-1]["requests"] == 200
    called = {
        entry["function"]
        for line in lines
        if line["type"] == "unship.calls"
        for entry in line["counts"]
    }
    assert "app.routes.search:search" in called
    assert not any(name.startswith("app.seed:") for name in called)  # generator-side calls


def test_sample_holds_no_secrets_or_emails(sample) -> None:
    raw, lines = sample
    seeded_tokens = [token_for(email) for email, _, _ in USERS]
    share_tokens = [share_token_for(cid) for cid in range(1, 100)]
    for secret in seeded_tokens + share_tokens:
        assert secret not in raw
    emails = re.findall(r"[\w.+-]+@[\w-]+\.[\w.]+", raw)
    assert all(email.endswith("@redacted.invalid") for email in emails)

    redactor = Redactor(SAMPLE_REDACTION_KEY.encode())
    signups = [line for line in lines if line.get("route") == "/users"]
    assert len(signups) >= 2
    assert [line["body"]["email"] for line in signups] == [
        redactor.pseudonym(f"new.teammate{n}@shelf.dev") for n in range(1, len(signups) + 1)
    ]
    assert "new.teammate" not in raw
    requests = [line for line in lines if line["type"] == "unship.request"]
    assert all(set(line["headers"]) <= {"content-type", "accept"} for line in requests)
    assert all(line["principal"] is None or len(line["principal"]) == 64 for line in requests)
