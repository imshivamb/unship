"""Full-text-ish search across the user's saved items."""

from fastapi import APIRouter, Query

from app.auth import CurrentUser, Db
from app.flags import is_enabled
from app.routes.items import item_out
from app.schemas import ItemOut
from app.services.ranking import rank_by_recency, rank_by_relevance

router = APIRouter(tags=["search"])


@router.get("/search")
def search(
    user: CurrentUser,
    db: Db,
    q: str = Query(min_length=1, max_length=100),
    limit: int = Query(default=20, ge=1, le=100),
) -> list[ItemOut]:
    """Match items by title, notes, URL or tag."""
    like = f"%{q.lower()}%"
    rows = db.execute(
        "SELECT DISTINCT i.* FROM items i"
        " JOIN collections c ON c.id = i.collection_id AND c.owner_id = ?"
        " LEFT JOIN item_tags it ON it.item_id = i.id"
        " LEFT JOIN tags t ON t.id = it.tag_id"
        " WHERE i.deleted_at IS NULL AND (lower(i.title) LIKE ? OR lower(i.notes) LIKE ?"
        " OR lower(i.url) LIKE ? OR t.name LIKE ?)",
        (user["id"], like, like, like, like),
    ).fetchall()
    if is_enabled("search_ranking_v2"):
        ranked = rank_by_relevance(rows, q)
    else:
        ranked = rank_by_recency(rows)
    return [item_out(db, r) for r in ranked[:limit]]
