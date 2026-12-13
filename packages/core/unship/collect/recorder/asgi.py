"""ASGI middleware that records every request for replay, with secrets removed.

Each request becomes one ``unship.request`` line. Only allow-listed headers are kept,
the bearer token becomes a ``principal`` hash, capability tokens in the URL are hashed,
body fields are redacted, and the response is reduced to status, length and a body hash.
Tokens the response issues (a sign-up token, a share token) are recorded as hashes under
``response.issued``, so replay can follow later requests that use them.

The route template comes from ``scope["route"].path_format`` (Starlette and FastAPI).
Hashes are SHA-256 hex digests; an app that stores tokens differently passes its own
``token_hash``.
"""

import hashlib
import itertools
import json
import time
from collections.abc import Callable
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from unship.collect.recorder.session import CURRENT_REQUEST, Recording
from unship.collect.recorder.sink import now_iso

SAFE_HEADERS = frozenset({"content-type", "accept"})
HASHED_PATH_PARAMS = frozenset({"token"})
ISSUED_FIELDS = ("token",)
MAX_BODY_BYTES = 1_000_000


def sha256_hex(value: str) -> str:
    """The default token hash."""
    return hashlib.sha256(value.encode()).hexdigest()


class RequestRecorder:
    """Records each HTTP request and its response summary through a :class:`Recording`.

    ``safe_headers`` are kept verbatim; ``hashed_path_params`` and ``issued_fields`` name
    capability tokens in URLs and responses, which are kept only as ``token_hash`` values.
    """

    def __init__(
        self,
        app: ASGIApp,
        recording: Recording,
        safe_headers: frozenset[str] = SAFE_HEADERS,
        hashed_path_params: frozenset[str] = HASHED_PATH_PARAMS,
        issued_fields: tuple[str, ...] = ISSUED_FIELDS,
        token_hash: Callable[[str], str] = sha256_hex,
    ) -> None:
        self.app = app
        self.recording = recording
        self.safe_headers = safe_headers
        self.hashed_path_params = hashed_path_params
        self.issued_fields = issued_fields
        self.token_hash = token_hash
        self._seq = itertools.count(1)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self.recording.active:
            await self.app(scope, receive, send)
            return

        seq = next(self._seq)
        arrived_at = now_iso()
        started = time.perf_counter()
        body = bytearray()
        truncated = False
        response: dict[str, Any] = {"status": None, "length": 0, "content_type": None}
        hasher = hashlib.sha256()
        json_body: bytearray | None = None

        async def receive_and_keep() -> Message:
            nonlocal truncated
            message = await receive()
            if message["type"] == "http.request":
                chunk = message.get("body", b"")
                if len(body) + len(chunk) > MAX_BODY_BYTES:
                    truncated = True
                else:
                    body.extend(chunk)
            return message

        async def send_and_hash(message: Message) -> None:
            nonlocal json_body
            if message["type"] == "http.response.start":
                response["status"] = message["status"]
                headers = dict(message.get("headers", []))
                content_type = headers.get(b"content-type")
                response["content_type"] = content_type.decode() if content_type else None
                if (response["content_type"] or "").startswith("application/json"):
                    json_body = bytearray()
            elif message["type"] == "http.response.body":
                chunk = message.get("body", b"")
                hasher.update(chunk)
                response["length"] += len(chunk)
                if json_body is not None:
                    json_body = (
                        None
                        if len(json_body) + len(chunk) > MAX_BODY_BYTES
                        else (json_body + chunk)
                    )
            await send(message)

        token = CURRENT_REQUEST.set((seq, scope))
        try:
            await self.app(scope, receive_and_keep, send_and_hash)
        finally:
            CURRENT_REQUEST.reset(token)
            response["sha256"] = hasher.hexdigest()
            if json_body and (issued := self._issued(bytes(json_body))):
                response["issued"] = issued
            line = self._line(scope, seq, started, bytes(body), truncated, response)
            self.recording.request_done({"arrived_at": arrived_at, **line})

    def _line(
        self,
        scope: Scope,
        seq: int,
        started: float,
        body: bytes,
        truncated: bool,
        response: dict[str, Any],
    ) -> dict[str, Any]:
        headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
        route = scope.get("route")
        template = getattr(route, "path_format", None)
        params = {
            name: f"sha256:{self.token_hash(value)}" if name in self.hashed_path_params else value
            for name, value in (scope.get("path_params") or {}).items()
        }
        path = template.format(**params) if template and params else scope["path"]
        return {
            "seq": seq,
            "duration_ms": round((time.perf_counter() - started) * 1000, 2),
            "method": scope["method"],
            "path": path,
            "route": template,
            "path_params": params,
            "query": self.recording.redactor.query(scope["query_string"].decode()),
            "headers": {k: v for k, v in headers.items() if k in self.safe_headers},
            "principal": self._principal(headers.get("authorization")),
            **self._body(body, truncated, headers.get("content-type", "")),
            "response": response,
        }

    def _body(self, body: bytes, truncated: bool, content_type: str) -> dict[str, Any]:
        if truncated:
            return {"body": None, "body_kind": "truncated"}
        if not body:
            return {"body": None, "body_kind": "none"}
        if content_type.startswith("application/json"):
            try:
                return {"body": self.recording.redactor.json(json.loads(body)), "body_kind": "json"}
            except ValueError:
                pass
        return {"body": {"sha256": hashlib.sha256(body).hexdigest()}, "body_kind": "opaque"}

    def _issued(self, body: bytes) -> dict[str, str]:
        """Hashes of tokens a JSON response hands out, keyed by field name."""
        try:
            data = json.loads(body)
        except ValueError:
            return {}
        if not isinstance(data, dict):
            return {}
        return {
            name: f"sha256:{self.token_hash(data[name])}"
            for name in self.issued_fields
            if isinstance(data.get(name), str)
        }

    def _principal(self, authorization: str | None) -> str | None:
        """The hash of a bearer token: identifies the caller without revealing the token."""
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not token:
            return None
        return self.token_hash(token)
