"""Static analysis rules, checked on the real Shelf code."""

import pytest

from app.main import create_app
from repo_helpers import SHELF, SHELF_PROJECT
from unship.analyze.static_graph import analyze, collect_test_references
from unship.policy import Project

# Asserts the seeded demo state in demo/seeded_cruft.md (see pyproject markers).
pytestmark = pytest.mark.ground_truth


@pytest.fixture(scope="module")
def model():
    return analyze(SHELF, SHELF_PROJECT)


def refs_to(model, target: str) -> list:
    return [r for r in model.refs if r.target == target]


def test_routes_match_the_running_app(model) -> None:
    paths = create_app().openapi()["paths"]
    assert {(r.method, r.path) for r in model.routes} == {
        (method.upper(), path) for path, ops in paths.items() for method in ops
    }
    handlers = {(r.method, r.path): r.handler for r in model.routes}
    assert handlers[("GET", "/admin/users")] == "app.routes.admin:list_users"  # router prefix
    assert handlers[("GET", "/healthz")] == "app.main:create_app.<locals>.healthz"


def test_decorators_and_imports_are_not_references(model) -> None:
    for route in model.routes:  # registered by decorator, never referenced
        assert refs_to(model, route.handler) == [], route.handler
    # export.py imports build_workbook at module level; only the xlsx handler uses it
    assert {r.source for r in refs_to(model, "app.services.spreadsheets:build_workbook")} == {
        "app.routes.export:export_xlsx"
    }


def test_flag_branches_and_live_references(model) -> None:
    (check,) = model.flag_checks
    assert (check.name, check.default, check.source) == (
        "search_ranking_v2",
        False,
        "app.routes.search:search",
    )
    (off,) = refs_to(model, "app.services.ranking:rank_by_recency")
    assert off.flag == ("search_ranking_v2", False)
    (guard,) = refs_to(model, "app.routes.export:neutralize_formula")
    assert (guard.source, guard.flag) == ("app.routes.export:csv_cell", None)


def test_roots_outside_http(model) -> None:
    assert "app.seed" in model.entry_modules  # `python -m app.seed` in the Dockerfile
    main_refs = [r for r in refs_to(model, "app.jobs.nightly:main") if r.main_block]
    assert main_refs and main_refs[0].source == "<module>:app.jobs.nightly"
    assert any(r.source == "<module>:app.main" for r in refs_to(model, "app.main:create_app"))


def test_markers_and_test_references(model) -> None:
    keep = [f.symbol for f in model.functions.values() if f.keep_marker]
    assert keep == ["app.services.suggestions:suggest_tags"]
    symbols, routes = collect_test_references(SHELF, model, SHELF_PROJECT)
    assert symbols["app.services.urls:canonical_url"] == {"tests/app/test_items.py"}
    assert "tests/app/test_export.py" in routes[("GET", "/collections/{collection_id}/export.xlsx")]


def test_a_decorator_defined_in_the_app_is_referenced_where_it_is_applied(tmp_path) -> None:
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "__init__.py").write_text("")
    (tmp_path / "app" / "cache.py").write_text(
        "def memo(fn):\n    return fn\n\n\n@memo\ndef answer():\n    return 42\n\n\n"
        "def outer():\n    if True:\n        @memo\n        def inner():\n"
        "            return helper()\n    return inner\n\n\ndef helper():\n    return 1\n"
    )
    model = analyze(tmp_path, Project(source=("app",)))
    sources = {r.source for r in refs_to(model, "app.cache:memo")}
    assert sources == {"<module>:app.cache", "app.cache:outer"}
    assert refs_to(model, "app.cache:answer") == []  # decoration is not a reference to it
    assert {r.source for r in refs_to(model, "app.cache:helper")} == {
        "app.cache:outer.<locals>.inner"  # body of a def nested inside an `if`
    }


def test_any_layout_is_analyzed_from_the_project_config(tmp_path) -> None:
    """A src layout with its own package name, flag function and test folders."""
    pkg = tmp_path / "src" / "acme"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "toggles.py").write_text("def on(name, default=False):\n    return default\n")
    (pkg / "pricing.py").write_text(
        "from acme.toggles import on\n\n\ndef price():\n    if on('new_rounding'):\n"
        "        return rounded()\n    return 1\n\n\ndef rounded():\n    return 2\n"
    )
    (tmp_path / "spec").mkdir()
    (tmp_path / "spec" / "test_pricing.py").write_text("from acme.pricing import rounded\n")
    (tmp_path / "spec" / "load").mkdir()
    (tmp_path / "spec" / "load" / "test_load.py").write_text("from acme.pricing import price\n")
    project = Project(
        source=("src/acme",),
        tests=("spec",),
        tool_tests=("spec/load",),
        flags_check="acme.toggles:on",
    )
    model = analyze(tmp_path, project)
    assert set(model.functions) == {"acme.toggles:on", "acme.pricing:price", "acme.pricing:rounded"}
    assert model.functions["acme.pricing:rounded"].file == "src/acme/pricing.py"
    (ref,) = refs_to(model, "acme.pricing:rounded")
    assert ref.flag == ("new_rounding", True)
    symbols, _ = collect_test_references(tmp_path, model, project)
    assert symbols == {"acme.pricing:rounded": {"spec/test_pricing.py"}}  # spec/load is tooling
