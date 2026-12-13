"""Each normalization rule, and what is deliberately left alone."""

import json

import pytest

from unship.prove.normalize import RULES, normalize_body, normalize_json, normalize_text


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-10-06T09:35:06+00:00", "<timestamp>"),
        ("read at 2026-10-06T09:35:06.123Z!", "read at <timestamp>!"),
        ("2026-10-06 09:35:06", "<timestamp>"),
        ("f47ac10b-58cc-4372-a567-0e02b2c3d479", "<token>"),
        ("/shared/9f86d081884c7d659a2feaa0c55ad015", "/shared/<token>"),
        ("9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08", "<token>"),
        ("2026-10-06", "2026-10-06"),  # a plain date is a value, not a clock reading
        ("abc123", "abc123"),  # short hex is data
        ("9f86d081884c7d659a2feaa0c55ad015a", "9f86d081884c7d659a2feaa0c55ad015a"),  # 33 chars
    ],
)
def test_rules(raw, expected) -> None:
    assert normalize_text(raw) == expected


def test_rule_table_is_explicit() -> None:
    assert [name for name, _, _ in RULES] == ["timestamp", "uuid", "hex-token"]


def test_json_keeps_order_numbers_and_nulls() -> None:
    a = [
        {"id": 2, "title": "B", "read_at": None, "created_at": "2026-10-06T09:00:00+00:00"},
        {"id": 1, "title": "A", "read_at": "2026-10-06T09:01:00+00:00", "minutes": 3.5},
    ]
    b = list(reversed(a))
    assert normalize_json(a) != normalize_json(b)  # order is behavior
    assert normalize_json(a)[0] == {
        "id": 2,
        "title": "B",
        "read_at": None,
        "created_at": "<timestamp>",
    }
    assert normalize_json({"token": "9f86d081884c7d659a2feaa0c55ad015", "n": 7}) == {
        "token": "<token>",
        "n": 7,
    }


def test_bodies_by_content_type() -> None:
    body = json.dumps({"at": "2026-10-06T09:00:00+00:00"}).encode()
    assert normalize_body("application/json", body) == ("json", {"at": "<timestamp>"})
    csv = b"url,created_at\nhttps://a.com,2026-10-06T09:00:00+00:00\n"
    assert normalize_body("text/csv", csv) == (
        "text",
        "url,created_at\nhttps://a.com,<timestamp>\n",
    )
    kind, digest = normalize_body("application/octet-stream", b"\xff\xfe\x00")
    assert kind == "binary" and len(digest) == 64
