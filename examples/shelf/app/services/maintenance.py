"""Housekeeping for the Shelf database."""

import sqlite3
from datetime import timedelta

from app import clock


def purge_deleted_items(db: sqlite3.Connection, older_than_days: int = 30) -> int:
    """Permanently delete items that have been in the trash longer than the given days."""
    cutoff = (clock.now() - timedelta(days=older_than_days)).isoformat(timespec="seconds")
    cur = db.execute("DELETE FROM items WHERE deleted_at IS NOT NULL AND deleted_at < ?", (cutoff,))
    return cur.rowcount


def prune_orphan_tags(db: sqlite3.Connection) -> int:
    """Delete tags no longer attached to any item."""
    cur = db.execute("DELETE FROM tags WHERE id NOT IN (SELECT DISTINCT tag_id FROM item_tags)")
    return cur.rowcount
