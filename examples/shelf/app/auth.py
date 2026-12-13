"""Bearer-token authentication for Shelf. Only SHA-256 hashes of tokens are stored."""

import hashlib
import sqlite3
from typing import Annotated

from fastapi import Depends, Header, HTTPException, status

from app.db import get_db

Db = Annotated[sqlite3.Connection, Depends(get_db)]


def hash_token(token: str) -> str:
    """SHA-256 hex digest of an API token; the only form tokens are stored or logged in."""
    return hashlib.sha256(token.encode()).hexdigest()


def current_user(db: Db, authorization: Annotated[str | None, Header()] = None) -> sqlite3.Row:
    """Resolve the ``Authorization: Bearer <token>`` header to a user row, or reject."""
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing bearer token")
    user = db.execute("SELECT * FROM users WHERE token_hash = ?", (hash_token(token),)).fetchone()
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid token")
    return user


CurrentUser = Annotated[sqlite3.Row, Depends(current_user)]


def require_admin(user: CurrentUser) -> sqlite3.Row:
    """Allow only admin users through."""
    if not user["is_admin"]:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Admin only")
    return user


AdminUser = Annotated[sqlite3.Row, Depends(require_admin)]
