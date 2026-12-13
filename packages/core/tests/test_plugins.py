"""Plugins are found through entry points, so another package can add one without
changing Unship, and a broken or unknown plugin fails with a clear message."""

import json

import pytest

from repo_helpers import SHELF
from unship import plugins
from unship.analyze.candidates import main as scan_main


def install(site, name: str, entry_points: str, module: str) -> None:
    """Make a minimal installed distribution visible on ``site``."""
    info = site / f"{name}-0.1.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: 0.1\n")
    (info / "entry_points.txt").write_text(entry_points)
    (site / f"{name}.py").write_text(module)


@pytest.fixture
def site(tmp_path, monkeypatch):
    path = tmp_path / "site"
    path.mkdir()
    monkeypatch.syspath_prepend(str(path))
    return path


def test_a_third_party_collector_feeds_the_scan(site, tmp_path, capsys) -> None:
    install(
        site,
        "acme_usage",
        "[unship.collectors]\nacme = acme_usage:AcmeCollector\n",
        "class AcmeCollector:\n"
        "    name = 'acme'\n"
        "    def events(self, source):\n"
        "        return []\n",
    )
    assert "acme" in plugins.available("collector")
    assert plugins.load("collector", "acme").events("anything") == []
    repo = tmp_path / "repo"
    (repo / ".unship").mkdir(parents=True)
    (repo / "app").mkdir()
    (repo / "app" / "__init__.py").write_text("")
    example = (SHELF.parents[1] / ".unship/policy.yml").read_text()
    text = example.replace("source: [src/myapp]", "source: [app]")
    (repo / ".unship" / "policy.yml").write_text(text)
    code = scan_main(
        [
            "--collector", "acme",
            "--repo", str(repo),
            "--policy", str(repo / ".unship/policy.yml"),
            "--out", str(tmp_path / "out"),
            "--now", "2026-12-01T00:00:00+00:00",
        ]
    )  # fmt: skip
    assert code == 0
    result = json.loads((tmp_path / "out" / "candidates.json").read_text())
    assert result["status"] == "insufficient_evidence"  # the collector gave no usage at all
    assert result["problems"][0] == "telemetry gap in the observation window"
    assert result["problems"][1].startswith("too little traffic: 0 requests")


def test_unknown_and_broken_plugins_fail_clearly(site, capsys) -> None:
    assert scan_main(["--analyzer", "cobol"]) == 2
    assert "no analyzer plugin named 'cobol' (available: python)" in capsys.readouterr().err
    install(site, "broken", "[unship.reporters]\nbroken = broken:Nope\n", "")
    with pytest.raises(plugins.PluginError, match="failed to load"):
        plugins.load("reporter", "broken")
    install(site, "halfway", "[unship.reporters]\nhalfway = halfway:Half\n", "class Half: pass\n")
    with pytest.raises(plugins.PluginError, match="does not implement Reporter"):
        plugins.load("reporter", "halfway")
