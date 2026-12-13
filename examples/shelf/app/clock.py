"""The current time for Shelf. The replay app can pin it per request through ``pinned``."""

from contextvars import ContextVar
from datetime import UTC, datetime

pinned: ContextVar[datetime | None] = ContextVar("shelf_pinned_now", default=None)


def now() -> datetime:
    """The current UTC time, or the time pinned for the current request."""
    return pinned.get() or datetime.now(UTC)
