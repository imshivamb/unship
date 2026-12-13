"""Nightly maintenance, scheduled daily at 03:00 UTC.

Run with ``python -m app.jobs.nightly``.
"""

import argparse
from pathlib import Path

from app.db import connect
from app.services.maintenance import prune_orphan_tags, purge_deleted_items


def main(argv: list[str] | None = None) -> dict[str, int]:
    """Empty the trash and drop tags no item uses; print and return what was removed."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=None, help="database file (default: SHELF_DB)")
    parser.add_argument("--days", type=int, default=30, help="trash retention in days")
    args = parser.parse_args(argv)
    with connect(args.db) as conn:
        result = {
            "items_purged": purge_deleted_items(conn, older_than_days=args.days),
            "tags_pruned": prune_orphan_tags(conn),
        }
    print(f"nightly: {result}")
    return result


if __name__ == "__main__":
    main()
