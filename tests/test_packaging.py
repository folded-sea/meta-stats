"""pyproject.toml stays in step with requirements*.txt and exposes both commands."""

from __future__ import annotations

from pathlib import Path

import pytest

tomllib = pytest.importorskip("tomllib")  # Python 3.11+

ROOT = Path(__file__).resolve().parent.parent


def _reqs(name: str) -> set[str]:
    lines = (ROOT / name).read_text(encoding="utf-8").splitlines()
    return {ln.replace(" ", "") for ln in lines if ln.strip() and not ln.startswith(("#", "-r"))}


def _project() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]


def test_dependencies_match_requirements_files() -> None:
    project = _project()
    assert {d.replace(" ", "") for d in project["dependencies"]} == _reqs("requirements.txt")
    assert {d.replace(" ", "") for d in project["optional-dependencies"]["mcp"]} == _reqs("requirements-mcp.txt")


def test_console_scripts() -> None:
    scripts = _project()["scripts"]
    assert scripts["meta-stats"] == "meta_stats.__main__:main"
    assert scripts["meta-stats-mcp"] == "meta_stats.mcp.__main__:main"


def test_schema_ships_inside_the_package() -> None:
    assert (ROOT / "meta_stats" / "schema.sql").exists()
    assert not (ROOT / "schema.sql").exists()
