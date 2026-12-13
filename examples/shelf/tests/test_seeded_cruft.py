"""Every row in demo/seeded_cruft.md points at something that really exists in Shelf."""

import importlib
import inspect
import json
import re
import tomllib
from pathlib import Path

import pytest

from app.main import app

# Asserts the seeded demo state in demo/seeded_cruft.md (see pyproject markers).
pytestmark = pytest.mark.ground_truth

ROOT = Path(__file__).resolve().parents[1]
ALLOWED = {
    "candidate",
    "candidate-live-in-reality",
    "protected-policy",
    "protected-public",
    "protected-static-ref",
    "protected-keep-marker",
    "replay-trap",
    "escalate",
}


def load_cases() -> list[dict[str, str]]:
    """Parse the cases table of demo/seeded_cruft.md into dicts."""
    text = (ROOT / "demo/seeded_cruft.md").read_text().split("## Cases", 1)[1]
    lines = [line for line in text.splitlines() if line.startswith("|")]
    header = [cell.strip() for cell in lines[0].strip("|").split("|")]
    rows = []
    for line in lines[2:]:
        cells = [cell.strip().strip("`") for cell in line.strip("|").split("|")]
        rows.append(dict(zip(header, cells, strict=True)))
    return rows


CASES = load_cases()


def case_id(case: dict[str, str]) -> str:
    return f"{case['expected']}:{case['symbol']}"


def test_table_parses_and_uses_allowed_values() -> None:
    assert len(CASES) >= 20
    assert {c["expected"] for c in CASES} == ALLOWED


@pytest.mark.parametrize("case", CASES, ids=case_id)
def test_case_resolves(case: dict[str, str]) -> None:
    assert (ROOT / case["file"]).exists()
    kind, symbol = case["kind"], case["symbol"]
    if kind == "endpoint":
        method, path = symbol.split(" ", 1)
        assert method.lower() in app.openapi()["paths"][path]
    elif kind == "function":
        module_name, qualname = symbol.split(":")
        module = importlib.import_module(module_name)
        assert module.__file__.endswith(case["file"])
        if qualname != "*":
            assert callable(getattr(module, qualname))
    elif kind == "dependency":
        deps = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["dependencies"]
        assert any(re.match(rf"{re.escape(symbol)}\b", d) for d in deps)
    elif kind == "flag":
        assert symbol in json.loads((ROOT / case["file"]).read_text())
    elif kind != "image":
        pytest.fail(f"unknown kind {kind}")


def test_keep_marker_sits_on_the_protected_function() -> None:
    (case,) = [c for c in CASES if c["expected"] == "protected-keep-marker"]
    module_name, qualname = case["symbol"].split(":")
    func = getattr(importlib.import_module(module_name), qualname)
    lines = inspect.getsourcelines(inspect.getmodule(func))[0]
    def_line = inspect.getsourcelines(func)[1]
    assert "unship: keep" in lines[def_line - 2]
