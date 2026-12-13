"""The ``recorder`` Collector: usage events from Unship recorder JSONL files."""

from pathlib import Path

from unship.analyze.evidence import load_events
from unship.plugins import UsageEvent


class RecorderFilesCollector:
    """Reads every ``*.jsonl`` file the Unship recorder wrote into a directory."""

    name = "recorder"

    def events(self, source: str) -> list[UsageEvent]:
        """All events in the directory ``source``, ordered by time."""
        return load_events(Path(source))
