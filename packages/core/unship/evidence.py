"""The evidence document (``evidence.v1``): the one format every surface reads.

The usage mapper classifies a repository; ``build_document`` turns its result into the
public document, and the lookup helpers answer "what does Unship know about this symbol?".
The JSON Schema is ``unship/schema/evidence.v1.json``.
"""

from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

SCHEMA = "unship.evidence/v1"
SCHEMA_FILE = Path(__file__).parent / "schema" / "evidence.v1.json"
FILE_NAME = "evidence.json"
VERDICT_ORDER = {"candidate": 0, "escalated": 1, "protected": 2, "alive": 3}
KIND_ORDER = {"endpoint": 0, "function": 1, "flag": 2, "dependency": 3, "image": 4}
CANDIDATE_FIELDS = ("phase", "confidence", "includes", "test_refs", "warnings", "caveats")


def build_document(
    result: dict[str, Any],
    *,
    repo_name: str | None = None,
    analyzer: str = "python",
    collector: str = "recorder",
) -> dict[str, Any]:
    """The evidence document for one usage-mapper result. The order is deterministic."""
    items = (
        [_candidate(c) for c in result["candidates"]]
        + [_listed(e, "escalated") for e in result["escalated"]]
        + [_listed(s, "protected") for s in result["skipped"]]
        + [_alive(a) for a in result.get("alive", [])]
    )
    items.sort(key=lambda i: (VERDICT_ORDER[i["verdict"]], KIND_ORDER[i["kind"]], i["symbol"]))
    return {
        "schema": SCHEMA,
        "tool": {
            "name": "unship",
            "version": _version(),
            "analyzer": analyzer,
            "collector": collector,
        },
        "generated_at": result["generated_at"],
        "repo": {"name": repo_name, "commit": result["commit"]},
        "mode": result["mode"],
        "windows": result["windows"],
        "window": result["window"],
        "status": result["status"],
        "problems": result["problems"],
        "usage": result["evidence"],
        "items": items,
        "tombstones": result.get("tombstones", []),
    }


def items_with(document: dict[str, Any], verdict: str) -> list[dict[str, Any]]:
    """The items with one verdict, in document order."""
    return [i for i in document["items"] if i["verdict"] == verdict]


def find(document: dict[str, Any], symbol: str) -> dict[str, Any] | None:
    """The item that covers ``symbol``: its own entry, a candidate that includes it, or a
    ``module:*`` entry for its module. A tombstone matches by id or item."""
    for item in document["items"]:
        if item["symbol"] == symbol:
            return item
    for item in document["items"]:
        if any(_covers(name, symbol) for name in [item["symbol"], *item.get("includes", [])]):
            return item
    for tombstone in document.get("tombstones", []):
        if symbol in (tombstone["id"], tombstone["item"]):
            return {"verdict": "tombstoned", "symbol": tombstone["item"], **tombstone}
    return None


def _covers(name: str, symbol: str) -> bool:
    """``name`` is ``symbol`` itself, or ``module:*`` for the module ``symbol`` is in."""
    return name == symbol or (name.endswith(":*") and symbol.startswith(name[:-1]))


def _candidate(entry: dict[str, Any]) -> dict[str, Any]:
    hard_delete = entry["phase"] == "hard-delete"
    item = _base(
        entry,
        "candidate",
        "grace-period-passed" if hard_delete else "no-usage",
        entry["evidence"].get("detail", "")
        if hard_delete
        else "no requests and no calls in the observation window",
        entry["evidence"],
    )
    item.update({name: entry[name] for name in CANDIDATE_FIELDS})
    item["origin"] = entry.get("origin")
    return item


def _listed(entry: dict[str, Any], verdict: str) -> dict[str, Any]:
    return _base(entry, verdict, entry["reason"], entry["detail"], {})


def _alive(entry: dict[str, Any]) -> dict[str, Any]:
    return _base(entry, "alive", "has-usage", entry["detail"], entry["evidence"])


def _base(entry, verdict: str, reason: str, detail: str, evidence) -> dict[str, Any]:
    return {
        "id": f"{entry['kind']}:{entry['symbol']}",
        "kind": entry["kind"],
        "symbol": entry["symbol"],
        "location": {"file": entry["file"], "line": entry["line"]},
        "verdict": verdict,
        "reason": reason,
        "detail": detail,
        "evidence": evidence,
    }


def _version() -> str:
    try:
        return version("unship")
    except PackageNotFoundError:  # running from a source tree without installing
        return "0+unknown"
