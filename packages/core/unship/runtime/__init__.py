"""What an app imports from Unship at run time: the tombstone decorator."""

from unship.runtime.tombstones import TombstoneBlocked, tombstoned

__all__ = ["TombstoneBlocked", "tombstoned"]
