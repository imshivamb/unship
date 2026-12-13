"""Bulk import of bookmarks from other services."""

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.auth import CurrentUser, Db
from app.routes.collections import get_owned_collection
from app.routes.items import insert_item
from app.schemas import ItemIn
from app.services.pocket import parse_pocket_export

router = APIRouter(tags=["imports"])


class PocketImport(BaseModel):
    collection_id: int
    html: str = Field(min_length=1, max_length=5_000_000)


class ImportResult(BaseModel):
    imported: int
    skipped: int


@router.post("/imports/pocket")
def import_pocket(body: PocketImport, user: CurrentUser, db: Db) -> ImportResult:
    """Import a Pocket HTML export into a collection, skipping URLs already saved there."""
    get_owned_collection(db, body.collection_id, user)
    existing = {
        r["url"]
        for r in db.execute(
            "SELECT url FROM items WHERE collection_id = ? AND deleted_at IS NULL",
            (body.collection_id,),
        )
    }
    imported = skipped = 0
    for entry in parse_pocket_export(body.html):
        if entry.url in existing:
            skipped += 1
            continue
        item_id = insert_item(db, body.collection_id, ItemIn(url=entry.url, title=entry.title))
        for tag in entry.tags:
            db.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (tag.lower(),))
            db.execute(
                "INSERT OR IGNORE INTO item_tags (item_id, tag_id)"
                " SELECT ?, id FROM tags WHERE name = ?",
                (item_id, tag.lower()),
            )
        existing.add(entry.url)
        imported += 1
    return ImportResult(imported=imported, skipped=skipped)
