"""Tests for FB, IG, and Umami collectors + SQLite idempotency and NULL semantics."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from meta_stats.collect_fb import collect_fb_reels
from meta_stats.collect_ig import collect_ig_reels
from meta_stats.meta_client import MetaAPIError, MetaClient
from meta_stats.store import Store
from meta_stats.umami import collect_umami_cumulative, collect_umami_daily

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _load_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


class MockMetaClient(MetaClient):
    """Subclasses MetaClient to dispatch canned responses by (path, params)."""

    def __init__(self, handler: Any) -> None:
        super().__init__(app_secret="sec", default_token="tok", request_interval=0.0)
        self._handler = handler
        self.retry_flags: list[tuple[Any, bool]] = []

    def get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        access_token: str | None = None,
        include_proof: bool = True,
        retry: bool = True,
    ) -> dict[str, Any]:
        self.request_count += 1
        self.retry_flags.append(((params or {}).get("metric"), retry))
        return self._handler(path, params or {}, access_token)


def test_fb_collect_normal_and_idempotent_rerun(tmp_path: Path) -> None:
    reels_list = _load_fixture("fb_video_reels.json")
    video_detail = _load_fixture("fb_video_detail.json")
    video_insights = _load_fixture("fb_video_insights.json")

    def handler(path: str, params: dict[str, Any], _token: str | None) -> dict[str, Any]:
        if path == "page_1/video_reels":
            return reels_list
        if path == "fb_vid_1001":
            return video_detail
        if path == "fb_vid_old_9999":
            return {"id": "fb_vid_old_9999", "created_time": "2026-01-01T10:00:00+0000"}
        if path == "fb_vid_1001/video_insights":
            assert "post_impressions_unique" not in params["metric"]
            if params["metric"] == "post_total_media_view_unique":
                return {"data": [{"name": "post_total_media_view_unique", "values": [{"value": 980}]}]}
            return video_insights
        raise AssertionError(f"Unexpected path: {path}")

    now = datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc)
    store = Store(tmp_path / "stats.db")
    client = MockMetaClient(handler)

    res1 = collect_fb_reels(
        client,
        store,
        page_id="page_1",
        page_token="page_tok",
        snapshot_date="2026-12-17",
        now=now,
    )
    assert res1.videos_found == 1  # Old video beyond 90 days skipped
    assert res1.videos_ok == 1
    assert res1.videos_failed == 0

    # Re-run on the same day -> must not create duplicate rows
    res2 = collect_fb_reels(
        client,
        store,
        page_id="page_1",
        page_token="page_tok",
        snapshot_date="2026-12-17",
        now=now,
    )
    assert res2.videos_ok == 1

    video_count = store.conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0]
    snap_count = store.conn.execute(
        "SELECT COUNT(*) FROM metric_snapshots WHERE snapshot_date = '2026-12-17'"
    ).fetchone()[0]
    assert video_count == 1
    assert snap_count == 10  # 9 batch metrics + viewers, no duplicates

    snaps = store.get_snapshots_for_date("2026-12-17")[("fb", "fb_vid_1001")]
    assert snaps["blue_reels_play_count"]["value_num"] == 1200.0
    assert snaps["fb_reels_total_plays"]["value_num"] == 1450.0
    assert snaps["post_total_media_view_unique"]["value_num"] == 980.0
    assert snaps["post_video_retention_graph"]["value_json"] is not None
    store.close()


def test_fb_viewers_metric_rejected_once_then_skipped(tmp_path: Path) -> None:
    """If Meta rejects the viewers metric (#100), the batch still works and it is asked only once."""
    reels = {
        "data": [
            {"id": "fb_a", "updated_time": "2026-12-17T10:00:00+0000"},
            {"id": "fb_b", "updated_time": "2026-12-16T10:00:00+0000"},
        ]
    }
    video_insights = _load_fixture("fb_video_insights.json")
    viewer_calls: list[str] = []

    def handler(path: str, params: dict[str, Any], _token: str | None) -> dict[str, Any]:
        if path == "page_1/video_reels":
            return reels
        if path in ("fb_a", "fb_b"):
            return {"id": path, "created_time": "2026-12-15T10:00:00+0000", "length": 12}
        if path.endswith("/video_insights"):
            if params["metric"] == "post_total_media_view_unique":
                viewer_calls.append(path)
                raise MetaAPIError("(#100) The value must be a valid insights metric", code=100)
            assert "," in params["metric"], "batch request expected, no per-metric fallback"
            return video_insights
        raise AssertionError(f"Unexpected path: {path}")

    store = Store(tmp_path / "stats.db")
    res = collect_fb_reels(
        MockMetaClient(handler),
        store,
        page_id="page_1",
        page_token="page_tok",
        snapshot_date="2026-12-17",
        now=datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc),
    )
    assert res.videos_ok == 2
    assert viewer_calls == ["fb_a/video_insights"]
    assert all("FB viewers unavailable" in " ".join(n) for n in res.video_notes.values())
    snaps = store.get_snapshots_for_date("2026-12-17")[("fb", "fb_b")]
    assert "post_total_media_view_unique" not in snaps
    store.close()


def test_fb_viewers_server_error_not_retried_and_skipped_for_run(tmp_path: Path) -> None:
    """HTTP 500 on the optional viewers metric: no retry, asked once per run, other metrics unaffected."""
    reels = {
        "data": [
            {"id": "fb_a", "updated_time": "2026-12-17T10:00:00+0000"},
            {"id": "fb_b", "updated_time": "2026-12-16T10:00:00+0000"},
            {"id": "fb_c", "updated_time": "2026-12-15T10:00:00+0000"},
        ]
    }
    video_insights = _load_fixture("fb_video_insights.json")
    viewer_calls: list[str] = []

    def handler(path: str, params: dict[str, Any], _token: str | None) -> dict[str, Any]:
        if path == "page_1/video_reels":
            return reels
        if path in ("fb_a", "fb_b", "fb_c"):
            return {"id": path, "created_time": "2026-12-15T10:00:00+0000", "length": 12}
        if path.endswith("/video_insights"):
            if params["metric"] == "post_total_media_view_unique":
                viewer_calls.append(path)
                raise MetaAPIError("Meta server error HTTP 500", http_status=500)
            return video_insights
        raise AssertionError(f"Unexpected path: {path}")

    client = MockMetaClient(handler)
    store = Store(tmp_path / "stats.db")
    res = collect_fb_reels(
        client,
        store,
        page_id="page_1",
        page_token="page_tok",
        snapshot_date="2026-12-17",
        now=datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc),
    )
    assert res.videos_ok == 3 and res.videos_failed == 0
    assert viewer_calls == ["fb_a/video_insights"]
    assert ("post_total_media_view_unique", False) in client.retry_flags
    # every other request keeps the normal retry behaviour
    assert all(retry for metric, retry in client.retry_flags if metric != "post_total_media_view_unique")
    for notes in res.video_notes.values():
        assert "FB viewers unavailable: Meta returns an error for this metric on reels" in notes
    snaps = store.get_snapshots_for_date("2026-12-17")[("fb", "fb_c")]
    assert snaps["blue_reels_play_count"]["value_num"] == 1200.0
    assert "post_total_media_view_unique" not in snaps
    store.close()


def test_ig_empty_values_stored_as_null_and_single_metric_error_isolated(tmp_path: Path) -> None:
    ig_media = _load_fixture("ig_media.json")

    def handler(path: str, params: dict[str, Any], _token: str | None) -> dict[str, Any]:
        if path == "ig_1/media":
            return ig_media
        if path == "ig_media_2001/insights":
            metric = params.get("metric", "")
            # Simulate batch failure on stable metrics to test per-metric fallback
            if "," in metric and "facebook_views" not in metric:
                raise MetaAPIError("Unsupported metric in batch", code=100)
            if metric == "views":
                return {"data": [{"name": "views", "values": [{"value": 850}]}]}
            if metric == "reach":
                return {"data": [{"name": "reach", "values": []}]}  # Empty -> NULL, NOT 0
            if metric == "reels_skip_rate":
                raise MetaAPIError("Metric not available", code=100)  # Single metric error
            if metric == "facebook_views,crossposted_views":
                raise MetaAPIError("Fatal", code=-1, subcode=2207086)  # Not shared to Facebook
            if metric == "likes":
                return {"data": [{"name": "likes", "values": [{"value": 45}]}]}
            return {"data": [{"name": metric, "values": []}]}
        raise AssertionError(f"Unexpected path: {path}")

    now = datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc)
    store = Store(tmp_path / "stats.db")
    client = MockMetaClient(handler)

    res = collect_ig_reels(
        client,
        store,
        ig_user_id="ig_1",
        access_token="tok",
        snapshot_date="2026-12-17",
        now=now,
    )
    assert res.videos_found == 1  # FEED photo skipped
    assert res.videos_ok == 1
    assert res.videos_failed == 0

    snaps = store.get_snapshots_for_date("2026-12-17")[("ig", "ig_media_2001")]
    assert snaps["views"]["value_num"] == 850.0
    assert snaps["likes"]["value_num"] == 45.0
    # Empty response and errored metrics must be NULL, never 0
    assert snaps["reach"]["value_num"] is None
    assert snaps["reach"]["value_json"] is None
    assert snaps["reels_skip_rate"]["value_num"] is None
    assert snaps["facebook_views"]["value_num"] is None
    assert snaps["crossposted_views"]["value_num"] is None
    assert "ig_media_2001" in res.video_notes
    assert any("not shared to Facebook" in n for n in res.video_notes["ig_media_2001"])
    store.close()


def test_ig_facebook_views_one_request_when_shared(tmp_path: Path) -> None:
    """A reel shared to Facebook gets both Facebook-side metrics from a single request."""
    ig_media = _load_fixture("ig_media.json")
    fb_side_calls: list[str] = []

    def handler(path: str, params: dict[str, Any], _token: str | None) -> dict[str, Any]:
        if path == "ig_1/media":
            return ig_media
        metric = params.get("metric", "")
        if "facebook_views" in metric:
            fb_side_calls.append(metric)
            return {
                "data": [
                    {"name": "facebook_views", "values": [{"value": 120}]},
                    {"name": "crossposted_views", "values": [{"value": 970}]},
                ]
            }
        names = metric.split(",")
        return {"data": [{"name": n, "values": [{"value": 1}]} for n in names]}

    store = Store(tmp_path / "stats.db")
    collect_ig_reels(
        MockMetaClient(handler),
        store,
        ig_user_id="ig_1",
        access_token="tok",
        snapshot_date="2026-12-17",
        now=datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc),
    )
    assert fb_side_calls == ["facebook_views,crossposted_views"]
    snaps = store.get_snapshots_for_date("2026-12-17")[("ig", "ig_media_2001")]
    assert snaps["facebook_views"]["value_num"] == 120.0
    assert snaps["crossposted_views"]["value_num"] == 970.0
    store.close()


def test_umami_payload_format_and_cumulative_website_filtering(tmp_path: Path) -> None:
    breakdown = _load_fixture("umami_breakdown.json")

    class FakeUmamiResp:
        status_code = 200
        text = ""

        def json(self) -> Any:
            return breakdown

    class FakeUmamiSession:
        def __init__(self) -> None:
            self.posts: list[dict[str, Any]] = []

        def post(self, url: str, json: Any = None, headers: Any = None, timeout: float = 30.0) -> Any:
            self.posts.append({"url": url, "json": json, "headers": headers})
            return FakeUmamiResp()

    store = Store(tmp_path / "stats.db")
    session = FakeUmamiSession()

    rows = collect_umami_daily(
        store,
        umami_url="https://umami.example.invalid",
        api_key="umami_key_test",
        website_ids=["site_1"],
        snapshot_date="2026-12-17",
        include_yesterday=False,
        session=session,  # type: ignore[arg-type]
    )
    assert rows == 2
    sent = session.posts[0]
    assert sent["headers"]["Authorization"] == "Bearer umami_key_test"
    # Verify exact Umami breakdownReportSchema payload structure
    body = sent["json"]
    assert body["websiteId"] == "site_1"
    assert body["type"] == "breakdown"
    assert body["filters"] == {}
    assert "dateRange" not in body
    assert body["parameters"]["fields"] == ["utmContent"]
    assert body["parameters"]["startDate"].endswith("Z")
    assert body["parameters"]["endDate"].endswith("Z")

    # Re-run same day -> upsert without duplicates
    collect_umami_daily(
        store,
        umami_url="https://umami.example.invalid",
        api_key="umami_key_test",
        website_ids=["site_1"],
        snapshot_date="2026-12-17",
        include_yesterday=False,
        session=session,  # type: ignore[arg-type]
    )
    total_rows = store.conn.execute("SELECT COUNT(*) FROM umami_daily").fetchone()[0]
    assert total_rows == 2

    # Cumulative range query across publish_date -> snapshot_date (deduplicated visitors)
    range_rows = collect_umami_cumulative(
        store,
        umami_url="https://umami.example.invalid",
        api_key="umami_key_test",
        website_ids=["site_1", "site_other"],
        start_dates={"2026-12-15"},
        snapshot_date="2026-12-17",
        session=session,  # type: ignore[arg-type]
    )
    assert range_rows == 4
    # Filtering by website_ids=["site_1"] must exclude site_other
    visitors, visits = store.get_umami_totals(
        "open_a", "2026-12-15", "2026-12-17", website_ids=["site_1"]
    )
    assert visitors == 32
    assert visits == 40
    store.close()
