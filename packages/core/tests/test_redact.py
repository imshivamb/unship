"""Redaction is the only thing between request data and the recordings; test it directly."""

import hashlib
import hmac

from unship.collect.recorder import REDACTED, Redactor


def test_secrets_redacted_and_emails_pseudonymized_at_any_depth() -> None:
    redactor = Redactor(b"k1")
    doc = {
        "email": "Ann@Example.com",
        "profile": {
            "Password": "hunter2",
            "card": {"number": "4242", "exp": "12/30"},
            "name": "Ann",
        },
        "items": [{"API_KEY": "abc", "title": "ok"}],
        "access_token": "t0k",
    }
    out = redactor.json(doc)
    assert out["email"] == redactor.pseudonym("ann@example.com")
    assert out["profile"] == {"Password": REDACTED, "card": REDACTED, "name": "Ann"}
    assert out["items"] == [{"API_KEY": REDACTED, "title": "ok"}]
    assert out["access_token"] == REDACTED
    for raw in ("Ann@Example.com", "hunter2", "4242", "12/30", "abc", "t0k"):
        assert raw not in repr(out)


def test_pseudonyms_are_keyed_hmacs() -> None:
    a, b = Redactor(b"key-a"), Redactor(b"key-b")
    expected = hmac.new(b"key-a", b"ann@example.com", hashlib.sha256).hexdigest()[:16]
    assert a.pseudonym(" ANN@example.com ") == f"u-{expected}@redacted.invalid"
    assert a.pseudonym("ann@example.com") == a.pseudonym("Ann@Example.com")
    assert a.pseudonym("ann@example.com") != b.pseudonym("ann@example.com")
    plain = hashlib.sha256(b"ann@example.com").hexdigest()[:16]
    assert plain not in a.pseudonym("ann@example.com")


def test_query_strings_are_redacted() -> None:
    redactor = Redactor(b"k")
    out = redactor.query("q=kafka&token=abc&email=a%40b.c&limit=5")
    assert out.startswith("q=kafka&token=%5BREDACTED%5D&email=u-")
    assert out.endswith("&limit=5")
    assert "abc" not in out and "a%40b.c" not in out
