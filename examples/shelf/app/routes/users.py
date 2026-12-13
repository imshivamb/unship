"""Sign-up and the current user's profile."""

import secrets

from fastapi import APIRouter, HTTPException, status

from app.auth import CurrentUser, Db, hash_token
from app.db import utcnow
from app.schemas import UserCreate, UserCreated, UserOut

router = APIRouter(tags=["users"])


@router.post("/users", status_code=status.HTTP_201_CREATED)
def create_user(body: UserCreate, db: Db) -> UserCreated:
    """Register a user and return their API token; this is the only time it is shown."""
    email = body.email.strip().lower()
    if db.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered")
    token = secrets.token_hex(16)
    cur = db.execute(
        "INSERT INTO users (email, name, token_hash, created_at) VALUES (?, ?, ?, ?)",
        (email, body.name, hash_token(token), utcnow()),
    )
    row = db.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()
    return UserCreated(**user_fields(row), token=token)


@router.get("/users/me")
def get_me(user: CurrentUser) -> UserOut:
    """Return the authenticated user."""
    return UserOut(**user_fields(user))


def user_fields(row) -> dict:
    """Public fields of a user row."""
    return {
        "id": row["id"],
        "email": row["email"],
        "name": row["name"],
        "is_admin": bool(row["is_admin"]),
        "created_at": row["created_at"],
    }
