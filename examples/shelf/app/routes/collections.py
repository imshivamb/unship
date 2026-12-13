"""Reading-list collections owned by a user."""

import sqlite3

from fastapi import APIRouter, HTTPException, Response, status

from app.auth import CurrentUser, Db
from app.db import utcnow
from app.schemas import CollectionIn, CollectionOut, CollectionPatch

router = APIRouter(tags=["collections"])

COLLECTION_SELECT = """
SELECT c.*, (
    SELECT COUNT(*) FROM items i WHERE i.collection_id = c.id AND i.deleted_at IS NULL
) AS item_count
FROM collections c
"""


def get_owned_collection(db: sqlite3.Connection, collection_id: int, user) -> sqlite3.Row:
    """Fetch a collection the user owns, or raise 404."""
    row = db.execute(
        COLLECTION_SELECT + " WHERE c.id = ? AND c.owner_id = ?", (collection_id, user["id"])
    ).fetchone()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Collection not found")
    return row


def collection_out(row: sqlite3.Row) -> CollectionOut:
    """Convert a collection row (with ``item_count``) to its response model."""
    return CollectionOut(
        id=row["id"],
        name=row["name"],
        description=row["description"],
        item_count=row["item_count"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


@router.get("/collections")
def list_collections(user: CurrentUser, db: Db) -> list[CollectionOut]:
    """List the user's collections, most recently updated first."""
    rows = db.execute(
        COLLECTION_SELECT + " WHERE c.owner_id = ? ORDER BY c.updated_at DESC, c.id DESC",
        (user["id"],),
    ).fetchall()
    return [collection_out(r) for r in rows]


@router.post("/collections", status_code=status.HTTP_201_CREATED)
def create_collection(body: CollectionIn, user: CurrentUser, db: Db) -> CollectionOut:
    """Create a collection."""
    now = utcnow()
    cur = db.execute(
        "INSERT INTO collections (owner_id, name, description, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (user["id"], body.name, body.description, now, now),
    )
    return collection_out(get_owned_collection(db, cur.lastrowid, user))


@router.get("/collections/{collection_id}")
def get_collection(collection_id: int, user: CurrentUser, db: Db) -> CollectionOut:
    """Fetch one collection."""
    return collection_out(get_owned_collection(db, collection_id, user))


@router.patch("/collections/{collection_id}")
def update_collection(
    collection_id: int, body: CollectionPatch, user: CurrentUser, db: Db
) -> CollectionOut:
    """Rename a collection or change its description."""
    current = get_owned_collection(db, collection_id, user)
    db.execute(
        "UPDATE collections SET name = ?, description = ?, updated_at = ? WHERE id = ?",
        (
            body.name if body.name is not None else current["name"],
            body.description if body.description is not None else current["description"],
            utcnow(),
            collection_id,
        ),
    )
    return collection_out(get_owned_collection(db, collection_id, user))


@router.delete("/collections/{collection_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_collection(collection_id: int, user: CurrentUser, db: Db) -> Response:
    """Delete a collection and everything in it."""
    get_owned_collection(db, collection_id, user)
    db.execute("DELETE FROM collections WHERE id = ?", (collection_id,))
    return Response(status_code=status.HTTP_204_NO_CONTENT)
