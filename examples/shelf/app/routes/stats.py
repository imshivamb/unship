"""Reading statistics for the current user."""

import sqlite3
from datetime import timedelta

from fastapi import APIRouter, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from app import clock
from app.auth import CurrentUser, Db
from app.services.digest import render_digest_html
from app.services.reading import estimate_read_minutes

router = APIRouter(tags=["stats"])

LIVE_ITEMS = (
    "SELECT i.* FROM items i JOIN collections c ON c.id = i.collection_id"
    " WHERE c.owner_id = ? AND i.deleted_at IS NULL"
)


class MyStats(BaseModel):
    saved: int
    read: int
    unread: int
    minutes_read: int
    top_tags: list[str]


class YearInReview(BaseModel):
    year: int
    saved: int
    read: int
    minutes_read: int
    busiest_month: str | None
    top_tags: list[str]


def top_tags(
    db: sqlite3.Connection, user_id: int, year: int | None = None, n: int = 3
) -> list[str]:
    """The user's ``n`` most used tags, optionally only on items saved in ``year``."""
    sql = (
        "SELECT t.name, COUNT(*) AS n FROM tags t JOIN item_tags it ON it.tag_id = t.id"
        " JOIN items i ON i.id = it.item_id AND i.deleted_at IS NULL"
        " JOIN collections c ON c.id = i.collection_id WHERE c.owner_id = ?"
    )
    params: list = [user_id]
    if year is not None:
        sql += " AND substr(i.created_at, 1, 4) = ?"
        params.append(str(year))
    rows = db.execute(sql + " GROUP BY t.name ORDER BY n DESC, t.name LIMIT ?", (*params, n))
    return [r["name"] for r in rows]


@router.get("/stats/me")
def my_stats(user: CurrentUser, db: Db) -> MyStats:
    """Totals across all of the user's collections."""
    items = db.execute(LIVE_ITEMS, (user["id"],)).fetchall()
    read = [i for i in items if i["read_at"]]
    return MyStats(
        saved=len(items),
        read=len(read),
        unread=len(items) - len(read),
        minutes_read=sum(estimate_read_minutes(i["word_count"]) for i in read),
        top_tags=top_tags(db, user["id"]),
    )


@router.get("/stats/year-in-review")
def year_in_review(user: CurrentUser, db: Db, year: int = Query(ge=2000, le=2100)) -> YearInReview:
    """A summary of one calendar year of reading, shown to users each December."""
    items = db.execute(
        LIVE_ITEMS + " AND substr(i.created_at, 1, 4) = ?", (user["id"], str(year))
    ).fetchall()
    read = [i for i in items if i["read_at"] and i["read_at"].startswith(str(year))]
    months: dict[str, int] = {}
    for item in items:
        month = item["created_at"][:7]
        months[month] = months.get(month, 0) + 1
    busiest = max(sorted(months), key=months.__getitem__) if months else None
    return YearInReview(
        year=year,
        saved=len(items),
        read=len(read),
        minutes_read=sum(estimate_read_minutes(i["word_count"]) for i in read),
        busiest_month=busiest,
        top_tags=top_tags(db, user["id"], year=year),
    )


@router.get("/stats/digest-preview", response_class=HTMLResponse)
def digest_preview(user: CurrentUser, db: Db) -> HTMLResponse:
    """Preview of this week's digest email: unread items saved in the last seven days."""
    since = (clock.now() - timedelta(days=7)).isoformat(timespec="seconds")
    rows = db.execute(
        LIVE_ITEMS + " AND i.read_at IS NULL AND i.created_at >= ? ORDER BY i.created_at DESC",
        (user["id"], since),
    ).fetchall()
    items = [
        {
            "title": r["title"],
            "url": r["url"],
            "read_minutes": estimate_read_minutes(r["word_count"]),
        }
        for r in rows
    ]
    return HTMLResponse(render_digest_html(user["name"], items))
