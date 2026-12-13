"""Redaction of secrets and personal data before anything is recorded."""

import hashlib
import hmac
from typing import Any
from urllib.parse import parse_qsl, urlencode

REDACTED = "[REDACTED]"
SECRET_KEY_PARTS = (
    "password",
    "token",
    "secret",
    "api_key",
    "apikey",
    "authorization",
    "card",
    "cvv",
    "iban",
)
PSEUDONYM_KEYS = ("email",)


def is_secret_key(name: str) -> bool:
    """Whether a field or parameter name looks like it holds a credential or payment data."""
    lowered = name.lower()
    return any(part in lowered for part in SECRET_KEY_PARTS)


class Redactor:
    """Replaces secrets with a marker and emails with stable keyed pseudonyms."""

    def __init__(self, key: bytes) -> None:
        if not key:
            raise ValueError("redaction key must not be empty")
        self._key = key

    def pseudonym(self, email: str) -> str:
        """HMAC-based stand-in for an email; equal inputs (ignoring case) map to equal outputs."""
        digest = hmac.new(self._key, email.strip().lower().encode(), hashlib.sha256).hexdigest()
        return f"u-{digest[:16]}@redacted.invalid"

    def value(self, key: str, value: Any) -> Any:
        """Redact one field by name, recursing into nested containers."""
        if is_secret_key(key):
            return REDACTED
        if isinstance(value, dict | list):
            return self.json(value)
        if key.lower() in PSEUDONYM_KEYS and isinstance(value, str):
            return self.pseudonym(value)
        return value

    def json(self, data: Any) -> Any:
        """A redacted copy of a decoded JSON document."""
        if isinstance(data, dict):
            return {k: self.value(k, v) for k, v in data.items()}
        if isinstance(data, list):
            return [self.json(v) for v in data]
        return data

    def query(self, query_string: str) -> str:
        """A redacted copy of a URL query string."""
        pairs = parse_qsl(query_string, keep_blank_values=True)
        return urlencode([(k, self.value(k, v)) for k, v in pairs])
