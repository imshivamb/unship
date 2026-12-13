"""Read-only share links for collections."""

import uuid

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from app.auth import CurrentUser, Db
from app.db import utcnow
from app.routes.collections import get_owned_collection
from app.routes.items import item_tags

router = APIRouter(tags=["sharing"])


class ShareLink(BaseModel):
    token: str
    path: str
    created_at: str


class SharedItem(BaseModel):
    url: str
    title: str
    tags: list[str]


class SharedCollection(BaseModel):
    name: str
    description: str
    owner: str
    items: list[SharedItem]


@router.post("/collections/{collection_id}/share", status_code=status.HTTP_201_CREATED)
def create_share_link(collection_id: int, user: CurrentUser, db: Db) -> ShareLink:
    """Create a link anyone can use to view the collection without signing in."""
    get_owned_collection(db, collection_id, user)
    token, now = uuid.uuid4().hex, utcnow()
    db.execute(
        "INSERT INTO shares (token, collection_id, created_by, created_at) VALUES (?, ?, ?, ?)",
        (token, collection_id, user["id"], now),
    )
    return ShareLink(token=token, path=f"/shared/{token}", created_at=now)


@router.get("/shared/{token}")
def view_shared_collection(token: str, db: Db) -> SharedCollection:
    """Public view of a shared collection: titles, links and tags only."""
    row = db.execute(
        "SELECT c.id, c.name, c.description, u.name AS owner FROM shares s"
        " JOIN collections c ON c.id = s.collection_id JOIN users u ON u.id = c.owner_id"
        " WHERE s.token = ?",
        (token,),
    ).fetchone()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Share link not found")
    items = db.execute(
        "SELECT id, url, title FROM items WHERE collection_id = ? AND deleted_at IS NULL"
        " ORDER BY created_at DESC, id DESC",
        (row["id"],),
    ).fetchall()
    return SharedCollection(
        name=row["name"],
        description=row["description"],
        owner=row["owner"],
        items=[
            SharedItem(url=i["url"], title=i["title"], tags=item_tags(db, i["id"])) for i in items
        ],
    )
