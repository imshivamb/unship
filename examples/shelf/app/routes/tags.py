"""Tags on saved items."""

from fastapi import APIRouter, status
from pydantic import BaseModel, Field

from app.auth import CurrentUser, Db
from app.routes.items import get_owned_item, item_out
from app.schemas import ItemOut

router = APIRouter(tags=["tags"])


class TagIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)


class TagCount(BaseModel):
    name: str
    count: int


@router.get("/tags")
def list_tags(user: CurrentUser, db: Db) -> list[TagCount]:
    """Tags used across the user's items, most used first."""
    rows = db.execute(
        "SELECT t.name, COUNT(*) AS count FROM tags t"
        " JOIN item_tags it ON it.tag_id = t.id"
        " JOIN items i ON i.id = it.item_id AND i.deleted_at IS NULL"
        " JOIN collections c ON c.id = i.collection_id AND c.owner_id = ?"
        " GROUP BY t.name ORDER BY count DESC, t.name",
        (user["id"],),
    ).fetchall()
    return [TagCount(name=r["name"], count=r["count"]) for r in rows]


@router.post("/items/{item_id}/tags", status_code=status.HTTP_201_CREATED)
def add_tag(item_id: int, body: TagIn, user: CurrentUser, db: Db) -> ItemOut:
    """Attach a tag to an item, creating the tag if needed."""
    get_owned_item(db, item_id, user)
    name = body.name.strip().lower()
    db.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (name,))
    tag_id = db.execute("SELECT id FROM tags WHERE name = ?", (name,)).fetchone()["id"]
    db.execute("INSERT OR IGNORE INTO item_tags (item_id, tag_id) VALUES (?, ?)", (item_id, tag_id))
    return item_out(db, get_owned_item(db, item_id, user))
