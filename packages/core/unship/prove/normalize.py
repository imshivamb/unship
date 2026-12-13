"""Normalization of volatile values before replay responses are compared.

The rules are a fixed table, applied to every string in a JSON body and to the whole text
of other bodies. Anything not matched by a rule is compared exactly: status codes, list
order, integer ids, numbers, booleans and nulls. Order is behavior (the stale-flag trap is
an ordering change), so it is never normalized.
"""

import hashlib
import json
import re
from typing import Any

RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "timestamp",
        re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?"),
        "<timestamp>",
    ),
    (
        "uuid",
        re.compile(
            r"(?<![0-9a-fA-F])[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}"
            r"(?![0-9a-fA-F])"
        ),
        "<token>",
    ),
    (
        "hex-token",
        re.compile(r"(?<![0-9a-fA-F])(?:[0-9a-fA-F]{64}|[0-9a-fA-F]{32})(?![0-9a-fA-F])"),
        "<token>",
    ),
)


def normalize_text(text: str) -> str:
    """Apply every rule, in order, to a string."""
    for _, pattern, replacement in RULES:
        text = pattern.sub(replacement, text)
    return text


def normalize_json(value: Any) -> Any:
    """Normalize every string in a decoded JSON value; keys, order and numbers stay."""
    if isinstance(value, str):
        return normalize_text(value)
    if isinstance(value, list):
        return [normalize_json(v) for v in value]
    if isinstance(value, dict):
        return {k: normalize_json(v) for k, v in value.items()}
    return value


def normalize_body(content_type: str | None, body: bytes) -> tuple[str, Any]:
    """``("json", value)``, ``("text", str)`` or ``("binary", sha256)`` for comparison."""
    if (content_type or "").startswith("application/json") and body:
        try:
            return "json", normalize_json(json.loads(body))
        except ValueError:
            pass
    try:
        return "text", normalize_text(body.decode("utf-8"))
    except UnicodeDecodeError:
        return "binary", hashlib.sha256(body).hexdigest()
