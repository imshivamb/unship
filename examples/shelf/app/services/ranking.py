"""Ordering of search results."""

import sqlite3
from collections.abc import Sequence


def rank_by_relevance(rows: Sequence[sqlite3.Row], query: str) -> list[sqlite3.Row]:
    """Title matches first, then unread before read, then newest first."""
    q = query.lower()
    newest_first = sorted(rows, key=lambda row: (row["created_at"], row["id"]), reverse=True)
    return sorted(
        newest_first, key=lambda row: (q not in row["title"].lower(), bool(row["read_at"]))
    )


def rank_by_recency(rows: Sequence[sqlite3.Row]) -> list[sqlite3.Row]:
    """Newest first."""
    return sorted(rows, key=lambda row: (row["created_at"], row["id"]), reverse=True)
