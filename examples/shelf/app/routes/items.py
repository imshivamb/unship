"""Saved items (bookmarks) inside a collection."""

import sqlite3

from fastapi import APIRouter, HTTPException, Response, status

from app.auth import CurrentUser, Db
from app.db import utcnow
from app.routes.collections import get_owned_collection
from app.schemas import ItemIn, ItemOut, ItemPatch
from app.services.reading import estimate_read_minutes
from app.services.urls import normalize_url

router = APIRouter(tags=["items"])


def item_tags(db: sqlite3.Connection, item_id: int) -> list[str]:
    """Tag names on an item, alphabetical."""
    rows = db.execute(
        "SELECT t.name FROM tags t JOIN item_tags it ON it.tag_id = t.id"
        " WHERE it.item_id = ? ORDER BY t.name",
        (item_id,),
    ).fetchall()
    return [r["name"] for r in rows]


def item_out(db: sqlite3.Connection, row: sqlite3.Row) -> ItemOut:
    """Convert an item row to its response model."""
    return ItemOut(
        id=row["id"],
        collection_id=row["collection_id"],
        url=row["url"],
        title=row["title"],
        notes=row["notes"],
        word_count=row["word_count"],
        read_minutes=estimate_read_minutes(row["word_count"]),
        tags=item_tags(db, row["id"]),
        read_at=row["read_at"],
        created_at=row["created_at"],
    )


def get_owned_item(db: sqlite3.Connection, item_id: int, user) -> sqlite3.Row:
    """Fetch a live item in one of the user's collections, or raise 404."""
    row = db.execute(
        "SELECT i.* FROM items i JOIN collections c ON c.id = i.collection_id"
        " WHERE i.id = ? AND c.owner_id = ? AND i.deleted_at IS NULL",
        (item_id, user["id"]),
    ).fetchone()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Item not found")
    return row


def insert_item(db: sqlite3.Connection, collection_id: int, body: ItemIn) -> int:
    """Store a new item with a normalized URL and return its id."""
    cur = db.execute(
        "INSERT INTO items (collection_id, url, title, notes, word_count, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (collection_id, normalize_url(body.url), body.title, body.notes, body.word_count, utcnow()),
    )
    db.execute("UPDATE collections SET updated_at = ? WHERE id = ?", (utcnow(), collection_id))
    return cur.lastrowid


@router.get("/collections/{collection_id}/items")
def list_items(
    collection_id: int, user: CurrentUser, db: Db, unread: bool = False
) -> list[ItemOut]:
    """List items in a collection, newest first; ``unread=true`` hides read ones."""
    get_owned_collection(db, collection_id, user)
    sql = "SELECT * FROM items WHERE collection_id = ? AND deleted_at IS NULL"
    if unread:
        sql += " AND read_at IS NULL"
    rows = db.execute(sql + " ORDER BY created_at DESC, id DESC", (collection_id,)).fetchall()
    return [item_out(db, r) for r in rows]


@router.post("/collections/{collection_id}/items", status_code=status.HTTP_201_CREATED)
def create_item(collection_id: int, body: ItemIn, user: CurrentUser, db: Db) -> ItemOut:
    """Save a link into a collection."""
    get_owned_collection(db, collection_id, user)
    item_id = insert_item(db, collection_id, body)
    return item_out(db, get_owned_item(db, item_id, user))


@router.get("/items/{item_id}")
def get_item(item_id: int, user: CurrentUser, db: Db) -> ItemOut:
    """Fetch one item."""
    return item_out(db, get_owned_item(db, item_id, user))


@router.patch("/items/{item_id}")
def update_item(item_id: int, body: ItemPatch, user: CurrentUser, db: Db) -> ItemOut:
    """Edit an item's title or notes."""
    current = get_owned_item(db, item_id, user)
    db.execute(
        "UPDATE items SET title = ?, notes = ? WHERE id = ?",
        (
            body.title if body.title is not None else current["title"],
            body.notes if body.notes is not None else current["notes"],
            item_id,
        ),
    )
    return item_out(db, get_owned_item(db, item_id, user))


@router.delete("/items/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_item(item_id: int, user: CurrentUser, db: Db) -> Response:
    """Move an item to the trash; the nightly job purges it later."""
    get_owned_item(db, item_id, user)
    db.execute("UPDATE items SET deleted_at = ? WHERE id = ?", (utcnow(), item_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/items/{item_id}/read")
def mark_read(item_id: int, user: CurrentUser, db: Db) -> ItemOut:
    """Mark an item as read."""
    get_owned_item(db, item_id, user)
    db.execute("UPDATE items SET read_at = COALESCE(read_at, ?) WHERE id = ?", (utcnow(), item_id))
    return item_out(db, get_owned_item(db, item_id, user))
