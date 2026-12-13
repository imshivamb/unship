"""The policy file loads, and every kind of mistake in it fails loudly."""

import copy
import re
from datetime import timedelta

import pytest
import yaml

from repo_helpers import SHELF
from unship.policy import PolicyError, load_policy, parse_policy

REAL = yaml.safe_load((SHELF / ".unship/policy.yml").read_text())
DELETE = object()


def test_repo_policy_loads() -> None:
    policy = load_policy(SHELF / ".unship/policy.yml")
    assert policy.mode == "hands-off"
    assert policy.tombstone_mode == "observe"
    assert policy.windows.observation == timedelta(days=30)
    assert policy.protected_path_reason("app/routes/billing.py").startswith(
        "app/routes/billing.py:"
    )
    assert "recorder" in policy.protected_path_reason("app/middleware/recorder.py")
    assert policy.protected_path_reason("app/db/migrations/0001.py")
    assert policy.protected_path_reason("app/routes/items.py") is None
    assert policy.public_route_reason("GET", "/shared/{token}")
    assert policy.merge_criteria.replay_max_diffs == 0
    compressed = policy.with_windows(observation=timedelta(minutes=20))
    assert compressed.windows.observation == timedelta(minutes=20)
    assert compressed.windows.recency == policy.windows.recency


def test_example_policy_loads_and_only_reports() -> None:
    example = SHELF.parents[1] / ".unship/policy.yml"
    assert load_policy(example).mode == "report-only"


def test_policy_without_mode_only_reports() -> None:
    assert parse_policy(broken("mode", DELETE)).mode == "report-only"


def broken(path: str, value):
    data = copy.deepcopy(REAL)
    *parents, last = path.split(".")
    target = data
    for key in parents:
        target = target[int(key)] if key.isdigit() else target[key]
    if value is DELETE:
        del target[int(last) if last.isdigit() else last]
    else:
        target[int(last) if last.isdigit() else last] = value
    return data


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        ("mode", "yolo", "mode must be one of"),
        ("tombstones.mode", "bury", "tombstones.mode must be one of observe, block"),
        ("tombstones", DELETE, "policy is missing tombstones"),
        ("windows.observation", "30x", "bad duration"),
        ("windows.grace", DELETE, "windows is missing grace"),
        ("surprise", 1, "unknown key"),
        ("protected_paths.0.reason", DELETE, "protected_paths[0] is missing reason"),
        ("protected_paths.0.reason", " ", "protected_paths[0].reason must be a non-empty"),
        ("public_routes.0.route", "/shared/{token}", "must look like 'GET /path'"),
        ("evidence.min_requests", -1, "must be >= 0"),
        ("merge_criteria.replay_min_live_route_coverage", 1.5, "must be >= 0 and <= 1"),
        ("merge_criteria.tests_must_pass", "yes", "must be true or false"),
        ("merge_criteria.scans_max_new_high", DELETE, "merge_criteria is missing"),
        ("project", DELETE, "policy is missing project"),
        ("project.source", [], "non-empty list of paths"),
        ("project.source", ["../elsewhere"], "repo-relative paths"),
        ("project.flags.check", "is_enabled", "must look like 'module:function'"),
        ("project.flags.file", DELETE, "needs both file and check"),
        ("project.tombstones.where", "x", "unknown key"),
    ],
)
def test_invalid_policies_are_rejected(path, value, message) -> None:
    with pytest.raises(PolicyError, match=re.escape(message)):
        parse_policy(broken(path, value))
