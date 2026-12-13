"""The ``forge`` Reporter: send the evidence document to the Unship Forge app.

The body is the evidence document as JSON. Two headers let the web trigger check that the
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
from typing import Any

from unship.report import ReportError

TIMEOUT = 30.0


def sign(secret: str, timestamp: str, body: bytes) -> str:
    """The signature header value for ``body`` sent at ``timestamp``."""
    mac = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256)
    return "sha256=" + mac.hexdigest()


class ForgeReporter:
    """POSTs the evidence document to the Forge web trigger."""

    name = "forge"

    def __init__(self, url: str | None = None, secret: str | None = None) -> None:
        self.url = url or os.environ.get("UNSHIP_FORGE_URL")
        self.secret = secret or os.environ.get("UNSHIP_FORGE_SECRET")

    def report(self, document: dict[str, Any]) -> str:
        """Send the document; return the web trigger's status."""
        if not self.url or not self.secret:
            raise ReportError("set UNSHIP_FORGE_URL and UNSHIP_FORGE_SECRET to report to Forge")
        body = json.dumps(document, sort_keys=True, separators=(",", ":")).encode()
        timestamp = str(int(time.time()))
        request = urllib.request.Request(
            self.url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Unship-Timestamp": timestamp,
                "X-Unship-Signature": sign(self.secret, timestamp, body),
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                return f"sent to Forge (HTTP {response.status})"
        except urllib.error.HTTPError as error:
            raise ReportError(f"Forge refused the document: HTTP {error.code}") from error
        except OSError as error:
            raise ReportError(f"cannot reach Forge: {error}") from error
