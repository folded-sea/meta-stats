"""UTM map lives outside the repo: /etc/meta-stats by default, UTM_MAP_PATH overrides."""

from __future__ import annotations

from pathlib import Path

from meta_stats.config import DEFAULT_UTM_MAP_PATH, load_config

BASE = "META_APP_ID=1\nMETA_APP_SECRET=s\nMETA_TOKEN=t\nFB_PAGE_ID=2\n"


def _write(tmp_path: Path, extra: str = "") -> Path:
    cfg = tmp_path / "config.env"
    cfg.write_text(BASE + extra, encoding="utf-8")
    cfg.chmod(0o600)
    return cfg


def test_default_utm_map_path_is_under_etc(tmp_path: Path) -> None:
    assert Path("/etc/meta-stats/utm_map.csv") == DEFAULT_UTM_MAP_PATH
    assert load_config(_write(tmp_path)).utm_map_path == DEFAULT_UTM_MAP_PATH


def test_utm_map_path_override(tmp_path: Path) -> None:
    cfg = load_config(_write(tmp_path, "UTM_MAP_PATH=/srv/data/utm.csv\n"))
    assert cfg.utm_map_path == Path("/srv/data/utm.csv")


def test_repo_ships_only_the_example() -> None:
    root = Path(__file__).resolve().parent.parent
    assert (root / "utm_map.csv.example").exists()
    assert not (root / "utm_map.csv").exists()
