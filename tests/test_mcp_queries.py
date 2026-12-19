"""Unit tests for MCP read-only queries, SQLite mode=ro enforcement, and module isolation."""

from __future__ import annotations

import ast
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from meta_stats.mcp import queries
from meta_stats.store import Store

MCP_DIR = Path(__file__).resolve().parent.parent / "meta_stats" / "mcp"


def _build_fixture_db(db_path: Path) -> Path:
    """Create a 2-platform, 5-post, 10-day snapshot SQLite DB with missing values."""
    with Store(db_path) as store:
        posts = [
            ("fb", "fb_1", "page_1", "FB Reel One", "https://www.facebook.com/reel/fb_1/", "2026-12-08T18:00:00Z", 30.0),
            ("fb", "fb_2", "page_1", "FB Reel Two", "https://www.facebook.com/reel/fb_2/", "2026-12-10T18:00:00Z", 45.0),
            ("ig", "ig_1", "ig_acc", "IG Reel One", "https://www.instagram.com/reel/IG1/", "2026-12-09T18:00:00Z", None),
            ("ig", "ig_2", "ig_acc", "IG Reel Two", "https://www.instagram.com/reel/IG2/", "2026-12-11T18:00:00Z", None),
            ("ig", "ig_3", "ig_acc", "IG Reel Missing", "https://www.instagram.com/reel/IG3/", "2026-12-15T18:00:00Z", None),
        ]
        for plat, vid, acc, cap, link, pub, length in posts:
            store.upsert_video(
                platform=plat,
                video_id=vid,
                account_id=acc,
                caption=cap,
                permalink=link,
                published_at=pub,
                length_sec=length,
            )

        start = date(2026, 12, 9)
        for day_idx in range(10):
            snap_d = (start + timedelta(days=day_idx)).isoformat()
            # fb_1: growing plays each day
            store.upsert_metrics_batch(
                platform="fb",
                video_id="fb_1",
                snapshot_date=snap_d,
                metrics={
                    "blue_reels_play_count": 1000 + day_idx * 100,
                    "fb_reels_total_plays": 1200 + day_idx * 120,
                    "post_impressions_unique": 800 + day_idx * 50,
                    "post_video_avg_time_watched": 12000,
                    "post_video_retention_graph": {"0": 1.0, "1": 0.8, "2": 0.5, "3": 0.4},
                    "post_video_likes_by_reaction_type": {"LIKE": 20 + day_idx, "LOVE": 5},
                    "post_video_social_actions": {"COMMENT": 3, "SHARE": 4},
                    "post_video_followers": 2 + day_idx,
                },
            )
            # fb_2: lower plays
            store.upsert_metrics_batch(
                platform="fb",
                video_id="fb_2",
                snapshot_date=snap_d,
                metrics={
                    "blue_reels_play_count": 380 + day_idx * 18,
                    "fb_reels_total_plays": 400 + day_idx * 20,
                    "post_impressions_unique": 300,
                },
            )
            # ig_1: viewers missing -> fallback to reach
            store.upsert_metrics_batch(
                platform="ig",
                video_id="ig_1",
                snapshot_date=snap_d,
                metrics={
                    "views": 600 + day_idx * 50,
                    "viewers": None,
                    "reach": 500 + day_idx * 30,
                    "likes": 30 + day_idx,
                    "comments": 4,
                    "shares": 6,
                    "saved": 8,
                    "ig_reels_avg_watch_time": 9000,
                    "reels_skip_rate": 0.25,
                },
            )
            # ig_2: viewers present
            store.upsert_metrics_batch(
                platform="ig",
                video_id="ig_2",
                snapshot_date=snap_d,
                metrics={
                    "views": 1500 + day_idx * 10,
                    "viewers": 1200,
                    "likes": 80,
                },
            )
            # ig_3: all metrics NULL on latest day
            if day_idx == 9:
                store.upsert_metrics_batch(
                    platform="ig",
                    video_id="ig_3",
                    snapshot_date=snap_d,
                    metrics={"views": None, "reach": None},
                )

        run_id = store.start_run("2026-12-18T15:00:00Z")
        store.finish_run(
            run_id,
            status="success",
            videos_ok=5,
            videos_failed=0,
            error_summary=None,
            finished_at="2026-12-18T15:01:00Z",
        )
    return db_path


def test_mcp_modules_never_import_meta_client_or_token() -> None:
    forbidden = {"meta_client", "token", "meta_stats.meta_client", "meta_stats.token"}
    for py_file in MCP_DIR.glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name not in forbidden, f"{py_file.name} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert mod not in forbidden, f"{py_file.name} imports from {mod}"
                for alias in node.names:
                    assert alias.name not in forbidden, f"{py_file.name} imports {alias.name}"


def test_readonly_connection_blocks_writes(tmp_path: Path) -> None:
    db_path = _build_fixture_db(tmp_path / "stats.db")
    conn = queries.open_readonly_connection(db_path)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM videos")
        with pytest.raises(sqlite3.OperationalError):
            conn.execute(
                "INSERT INTO videos (platform, video_id, account_id, first_seen_at) "
                "VALUES ('fb', 'x', 'a', '2026-12-18T00:00:00Z')"
            )
    finally:
        conn.close()


def test_six_query_tools_normal_empty_and_bounds(tmp_path: Path) -> None:
    db_path = _build_fixture_db(tmp_path / "stats.db")

    # 1. list_posts
    lp = queries.list_posts(db_path, platform="all", limit=10)
    assert lp["count"] == 5
    assert lp["posts"][0]["id"] == "ig_3"  # newest published_at first
    assert lp["posts"][0]["plays"] is None  # missing -> null, never 0
    assert "site_visitors" not in lp["posts"][0]

    lp_fb = queries.list_posts(db_path, platform="fb", published_since="2026-12-10")
    assert lp_fb["count"] == 1
    assert lp_fb["posts"][0]["id"] == "fb_2"

    with pytest.raises(queries.QueryError):
        queries.list_posts(db_path, limit=201)
    with pytest.raises(queries.QueryError):
        queries.list_posts(db_path, platform="tiktok")

    # 2. get_post (by id, by permalink, and missing)
    gp = queries.get_post(db_path, platform="fb", post_id="fb_1")
    assert gp["found"] is True
    # plays = total plays incl. replays (Business Suite "Views"); first plays in initial_plays
    assert gp["post"]["plays"] == 2280
    assert gp["post"]["plays_incl_replays"] == 2280
    assert gp["post"]["initial_plays"] == 1900
    assert gp["post"]["plays_delta_1d"] == 120
    assert gp["post"]["interactions"] == 29 + 5 + 3 + 4  # reactions + comments + shares
    assert gp["post"]["comments"] == 3
    assert gp["post"]["shares"] == 4
    assert gp["post"]["retention_end"] is None  # curve stops before key 40 (the end)
    assert gp["post"]["reach"] is None  # FB offers no reach for Reels
    assert gp["post"]["snapshot_date"] == "2026-12-18"

    gp_link = queries.get_post(db_path, permalink="https://www.instagram.com/reel/IG1")
    assert gp_link["found"] is True
    assert gp_link["post"]["viewers"] == 770  # fallback to reach
    assert "viewers fallback to reach" in (gp_link["post"]["note"] or "")

    gp_miss = queries.get_post(db_path, platform="fb", post_id="nonexistent")
    assert gp_miss["found"] is False
    assert gp_miss["post"] is None

    with pytest.raises(queries.QueryError):
        queries.get_post(db_path, platform="fb", post_id="fb_1", permalink="https://x")

    # 3. get_post_history
    hist = queries.get_post_history(
        db_path,
        platform="fb",
        post_id="fb_1",
        since="2026-12-09",
        until="2026-12-18",
        metrics=["plays", "viewers"],
    )
    assert hist["count"] == 10
    assert hist["history"][0]["plays_delta_1d"] is None  # first day has no prev day
    assert hist["history"][1]["plays_delta_1d"] == 120

    with pytest.raises(queries.QueryError):
        queries.get_post_history(
            db_path, platform="fb", post_id="fb_1", since="2025-01-01", until="2026-12-18"
        )
    with pytest.raises(queries.QueryError):
        queries.get_post_history(
            db_path, platform="fb", post_id="fb_1", metrics=["site_visitors"]
        )

    # 4. day_summary
    ds = queries.day_summary(db_path)
    assert ds["date"] == "2026-12-18"
    assert ds["post_count"] == 5
    assert ds["fb_count"] == 2
    assert ds["ig_count"] == 3
    assert ds["total_plays_delta_1d"] == 120 + 20 + 50 + 10

    ds_empty = queries.day_summary(db_path, snapshot_date="2026-01-01")
    assert ds_empty["post_count"] == 0
    assert ds_empty["posts"] == []

    # 5. top_posts
    tp = queries.top_posts(db_path, metric="plays", platform="all", limit=3)
    assert tp["count"] == 3
    assert tp["posts"][0]["id"] == "fb_1"
    assert tp["posts"][1]["id"] == "ig_2"

    with pytest.raises(queries.QueryError):
        queries.top_posts(db_path, metric="plays", limit=51)
    with pytest.raises(queries.QueryError):
        queries.top_posts(db_path, metric="not_a_metric")

    # 6. collection_status
    st_fresh = queries.collection_status(
        db_path, now=datetime(2026, 12, 18, 20, 0, tzinfo=timezone.utc)
    )
    assert st_fresh["latest_run"]["status"] == "success"
    assert st_fresh["latest_snapshot_by_platform"] == {"fb": "2026-12-18", "ig": "2026-12-18"}
    assert st_fresh["stale_over_26h"] is False

    st_stale = queries.collection_status(
        db_path, now=datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
    )
    assert st_stale["stale_over_26h"] is True


def test_day_summary_matches_csv_report(tmp_path: Path) -> None:
    import csv

    from meta_stats.report import generate_report

    db_path = _build_fixture_db(tmp_path / "stats.db")
    reports_dir = tmp_path / "reports"
    with Store(db_path) as store:
        summary = generate_report(store, snapshot_date="2026-12-18", reports_dir=reports_dir)

    with summary.csv_path.open("r", encoding="utf-8", newline="") as handle:
        csv_rows = list(csv.DictReader(handle))

    mcp_day = queries.day_summary(db_path, snapshot_date="2026-12-18")
    assert mcp_day["post_count"] == len(csv_rows)

    csv_by_link = {(r["platform"], r["permalink"]): r for r in csv_rows}
    for post in mcp_day["posts"]:
        row = csv_by_link[(post["platform"], post["permalink"])]
        assert ("" if post["plays"] is None else str(post["plays"])) == row["plays"]
        assert ("" if post["viewers"] is None else str(post["viewers"])) == row["viewers"]
        assert ("" if post["plays_delta_1d"] is None else str(post["plays_delta_1d"])) == row["plays_delta_1d"]
        expected_avg = "" if post["avg_watch_sec"] is None else f"{post['avg_watch_sec']:.2f}"
        assert expected_avg == row["avg_watch_sec"]
