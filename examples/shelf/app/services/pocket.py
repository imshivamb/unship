"""Parsing of Pocket's HTML bookmark export."""

from dataclasses import dataclass, field
from html.parser import HTMLParser


@dataclass
class PocketEntry:
    url: str
    title: str
    tags: list[str] = field(default_factory=list)


class _PocketParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.entries: list[PocketEntry] = []
        self._current: PocketEntry | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        values = dict(attrs)
        href = values.get("href")
        if href:
            tags = [t for t in (values.get("tags") or "").split(",") if t]
            self._current = PocketEntry(url=href, title="", tags=tags)

    def handle_data(self, data: str) -> None:
        if self._current is not None:
            self._current.title += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._current is not None:
            self._current.title = self._current.title.strip() or self._current.url
            self.entries.append(self._current)
            self._current = None


def parse_pocket_export(html: str) -> list[PocketEntry]:
    """Extract links, titles and tags from a Pocket ``ril_export.html`` file."""
    parser = _PocketParser()
    parser.feed(html)
    return parser.entries
