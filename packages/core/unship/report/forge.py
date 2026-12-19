"""The ``forge`` Reporter: send evidence and lifecycle events to the Unship Forge app.

The body is JSON: an evidence document (``unship.evidence/v1``) or one lifecycle event
(``unship.event/v1``). Two headers let the web trigger check that the
document came from this repository's CI and is fresh:

- ``X-Unship-Timestamp``: Unix seconds when it was sent.
- ``X-Unship-Signature``: ``sha256=`` + HMAC-SHA256 of ``"<timestamp>." + body``, keyed
  with the shared secret.

Configuration comes from the options or the environment: ``UNSHIP_FORGE_URL`` and
``UNSHIP_FORGE_SECRET``. Only evidence leaves CI, never source code.
"""

import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from typing import Any

from unship.report import ReportError

TIMEOUT = 30.0
EVENT_SCHEMA = "unship.event/v1"
EVENTS = (
    "started",  # CI began to work on the item
    "pull_request",  # the change is proposed
    "proof",  # tests and replay finished
    "merged",
    "tombstone_hit",  # production called tombstoned code
    "resurrected",
    "failed",  # nothing merged; data.reason says why
)


def sign(secret: str, timestamp: str, body: bytes) -> str:
    """The signature header value for ``body`` sent at ``timestamp``."""
    mac = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256)
    return "sha256=" + mac.hexdigest()


def send(document: dict[str, Any], url: str | None = None, secret: str | None = None) -> int:
    """POST one signed document to the web trigger; return the HTTP status."""
    url = url or os.environ.get("UNSHIP_FORGE_URL")
    secret = secret or os.environ.get("UNSHIP_FORGE_SECRET")
    if not url or not secret:
        raise ReportError("set UNSHIP_FORGE_URL and UNSHIP_FORGE_SECRET to report to Forge")
    body = json.dumps(document, sort_keys=True, separators=(",", ":")).encode()
    timestamp = str(int(time.time()))
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Unship-Timestamp": timestamp,
            "X-Unship-Signature": sign(secret, timestamp, body),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return response.status
    except urllib.error.HTTPError as error:
        raise ReportError(f"Forge refused the document: HTTP {error.code}") from error
    except OSError as error:
        raise ReportError(f"cannot reach Forge: {error}") from error


def event(repository: str | None, item: str, name: str, data: dict[str, Any]) -> dict[str, Any]:
    """One lifecycle event of one item (``schema/event.v1.json``)."""
    if name not in EVENTS:
        raise ValueError(f"unknown event {name!r}")
    return {
        "schema": EVENT_SCHEMA,
        "repo": {"name": repository},
        "item": item,
        "event": name,
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "data": data,
    }


class ForgeReporter:
    """POSTs the evidence document to the Forge web trigger."""

    name = "forge"

    def __init__(self, url: str | None = None, secret: str | None = None) -> None:
        self.url, self.secret = url, secret

    def report(self, document: dict[str, Any]) -> str:
        """Send the document; return the web trigger's status."""
        return f"sent to Forge (HTTP {send(document, self.url, self.secret)})"
