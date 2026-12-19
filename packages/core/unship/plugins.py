"""Plugin interfaces and the registry that finds plugins.

Unship talks to the outside world only through five interfaces:

- ``Collector``: where usage comes from (recorded requests, OpenTelemetry spans, ...).
- ``Analyzer``: one language's static analysis, returning the language-neutral
  ``StaticModel``.
- ``CodeHost``: where code lives and changes are proposed (GitHub, ...).
- ``Reporter``: where an evidence document goes (terminal, JSON file, Forge, ...).
- ``Model``: a language model for judgment and prose; optional, never required.

Plugins register as Python entry points, so another package can add one without
changing Unship::

    [project.entry-points."unship.analyzers"]
    go = "unship_go:GoAnalyzer"

The entry point names a class or factory. ``load`` calls it with keyword options.
"""

from collections.abc import Callable
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from unship.model import StaticModel
from unship.policy import Project

UsageEvent = dict[str, Any]  # one line of the usage event format (schema/usage-events.v1.json)


@runtime_checkable
class Collector(Protocol):
    """Reads usage from one source and returns it as usage events."""

    name: str

    def events(self, source: str) -> list[UsageEvent]:
        """All usage events in ``source`` (a path, URL or query, as the plugin defines),
        ordered by time."""
        ...


@runtime_checkable
class Analyzer(Protocol):
    """Static analysis for one language."""

    name: str

    def analyze(self, root: Path, project: Project) -> StaticModel:
        """The static model of the repository at ``root``."""
        ...


@runtime_checkable
class CodeHost(Protocol):
    """Proposes changes and reads planned work where the code lives."""

    name: str

    def open_references(self) -> list[dict[str, str]]:
        """Open issues and pull requests as ``{"ref", "title", "body"}``, for future-use
        checks."""
        ...

    def open_pull_request(self, branch: str, base: str, title: str, body: str) -> dict[str, Any]:
        """Open a pull request from ``branch`` into ``base``; return ``{"number", "url"}``."""
        ...

    def merge(self, number: int, sha: str, title: str) -> str:
        """Merge a pull request whose head is still ``sha``; return the merge commit."""
        ...

    def close(self, number: int) -> None:
        """Close a pull request without merging."""
        ...

    def labels(self, number: int) -> set[str]:
        """The labels on a pull request, for the hold check."""
        ...

    def comment(self, number: int, body: str) -> None:
        """Comment on an issue or pull request."""
        ...

    def set_status(self, sha: str, context: str, state: str, description: str) -> None:
        """Set a commit status check (state: pending, success, failure, error)."""
        ...


@runtime_checkable
class Reporter(Protocol):
    """Delivers an evidence document somewhere."""

    name: str

    def report(self, document: dict[str, Any]) -> str:
        """Deliver ``document`` (evidence.v1); return a short line saying where it went, or
        an empty string when the delivery itself is the visible output."""
        ...


@runtime_checkable
class Model(Protocol):
    """A language model. Unship works without one: judgment then goes to a human."""

    name: str

    def complete(self, system: str, prompt: str, max_tokens: int) -> str:
        """The model's text answer to ``prompt``."""
        ...


GROUPS: dict[str, tuple[str, type]] = {
    "collector": ("unship.collectors", Collector),
    "analyzer": ("unship.analyzers", Analyzer),
    "code_host": ("unship.code_hosts", CodeHost),
    "reporter": ("unship.reporters", Reporter),
    "model": ("unship.models", Model),
}


class PluginError(LookupError):
    """A plugin is unknown, cannot be loaded, or does not implement its interface."""


def available(kind: str) -> list[str]:
    """Names of the installed plugins of one kind, sorted."""
    group, _ = _group(kind)
    return sorted({ep.name for ep in entry_points(group=group)})


def load(kind: str, name: str, **options: Any) -> Any:
    """Create the plugin ``name`` of ``kind`` with ``options``."""
    group, interface = _group(kind)
    matches = [ep for ep in entry_points(group=group) if ep.name == name]
    if not matches:
        names = ", ".join(available(kind)) or "none installed"
        raise PluginError(f"no {kind} plugin named {name!r} (available: {names})")
    try:
        factory: Callable[..., Any] = matches[0].load()
        plugin = factory(**options)
    except Exception as error:  # a broken plugin must not look like a missing one
        raise PluginError(f"{kind} plugin {name!r} failed to load: {error}") from error
    if not isinstance(plugin, interface):
        raise PluginError(f"{kind} plugin {name!r} does not implement {interface.__name__}")
    return plugin


def _group(kind: str) -> tuple[str, type]:
    if kind not in GROUPS:
        raise PluginError(f"unknown plugin kind {kind!r}; use one of {', '.join(GROUPS)}")
    return GROUPS[kind]
