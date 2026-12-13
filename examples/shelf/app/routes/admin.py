"""Team administration."""

from fastapi import APIRouter
from pydantic import BaseModel

from app.auth import AdminUser, Db

router = APIRouter(prefix="/admin", tags=["admin"])


class AdminUserRow(BaseModel):
    id: int
    email: str
    name: str
    is_admin: bool
    items: int
    created_at: str


@router.get("/users")
def list_users(_: AdminUser, db: Db) -> list[AdminUserRow]:
    """Every user with the number of live items they have saved."""
    rows = db.execute(
        "SELECT u.*, (SELECT COUNT(*) FROM items i JOIN collections c ON c.id = i.collection_id"
        " WHERE c.owner_id = u.id AND i.deleted_at IS NULL) AS items FROM users u ORDER BY u.id"
    ).fetchall()
    return [
        AdminUserRow(
            id=r["id"],
            email=r["email"],
            name=r["name"],
            is_admin=bool(r["is_admin"]),
            items=r["items"],
            created_at=r["created_at"],
        )
        for r in rows
    ]
