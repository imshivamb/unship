"""The ``terminal`` Reporter: a readable summary of an evidence document."""

import sys
from typing import Any, TextIO

from unship.evidence import items_with


class TerminalReporter:
    """Prints the summary to a stream (stdout by default)."""

    name = "terminal"

    def __init__(self, stream: TextIO | None = None) -> None:
        self.stream = stream

    def report(self, document: dict[str, Any]) -> str:
        """Print the summary. The summary is the output, so there is no status line."""
        print(render(document), file=self.stream or sys.stdout)
        return ""


def render(document: dict[str, Any]) -> str:
    """The summary text: status, window, counts, then every candidate and escalation."""
    repo = document["repo"]
    where = " @ ".join(filter(None, [repo["name"], (repo["commit"] or "")[:12]])) or "no git"
    window, usage = document["window"], document["usage"]
    counts = {v: len(items_with(document, v)) for v in ("candidate", "escalated", "protected")}
    lines = [
        f"Unship scan: {document['status']} ({where}, mode {document['mode']})",
        f"Window {window['start']} to {window['end']}: {usage['requests']} requests",
        f"{counts['candidate']} candidates, {counts['escalated']} escalated, "
        f"{counts['protected']} protected, {len(items_with(document, 'alive'))} alive",
    ]
    lines += [f"  problem: {p}" for p in document["problems"]]
    candidates = items_with(document, "candidate")
    if candidates:
        width = max(len(c["symbol"]) for c in candidates)
        lines += ["", "Candidates:"]
        for c in candidates:
            loc = f"{c['location']['file']}:{c['location']['line']}"
            lines.append(
                f"  {c['phase']:<11} {c['confidence']:<6} {c['kind']:<10} "
                f"{c['symbol']:<{width}}  {loc}"
            )
    escalated = items_with(document, "escalated")
    if escalated:
        lines += ["", "Escalated to a human:"]
        lines += [f"  {e['symbol']}: {e['detail']}" for e in escalated]
    return "\n".join(lines)
