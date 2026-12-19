"""Tests for CSV report generation, UTM import, and SMTP mailer (alerts & daily report)."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any
from unittest.mock import patch

from meta_stats.config import Config
from meta_stats.mailer import send_alert_email, send_daily_report_email
from meta_stats.report import CSV_COLUMNS, generate_report
from meta_stats.store import Store


def test_generate_report_deltas_fallback_retention_and_blanks(tmp_path: Path) -> None:
    store = Store(tmp_path / "stats.db")

    # Insert FB Reel and IG Reel
    store.upsert_video(
        platform="fb",
        video_id="fb_1",
        account_id="page_1",
        caption="FB holiday reel",
        permalink="https://www.facebook.com/reel/fb_1/",
        published_at="2026-12-15T18:00:00Z",
        length_sec=30.0,
    )
    store.upsert_video(
        platform="ig",
        video_id="ig_1",
        account_id="ig_acc_1",
        caption="IG launch reel",
        permalink="https://www.instagram.com/reel/IG1/",
        published_at="2026-12-16T18:00:00Z",
        length_sec=None,
    )

    # Import utm_map.csv (one by video_id, one by permalink)
    utm_csv = tmp_path / "utm_map.csv"
    utm_csv.write_text(
        "platform,video_id_or_permalink,utm_content\n"
        "fb,fb_1,open_a\n"
        "ig,https://www.instagram.com/reel/IG1/,open_b\n",
        encoding="utf-8",
    )
    imported = store.import_utm_map(utm_csv)
    assert imported == 2

    # Yesterday snapshot (2026-12-16)
    store.upsert_metrics_batch(
        platform="fb",
        video_id="fb_1",
        snapshot_date="2026-12-16",
        metrics={"blue_reels_play_count": 1000, "fb_reels_total_plays": 1100},
    )
    # Today snapshot (2026-12-17)
    store.upsert_metrics_batch(
        platform="fb",
        video_id="fb_1",
        snapshot_date="2026-12-17",
        metrics={
            "blue_reels_play_count": 1250,
            "fb_reels_total_plays": 1400,
            "post_impressions_unique": 1000,
            "post_video_avg_time_watched": 15000,
            "post_video_view_time": 18750000,
            "post_video_retention_graph": {"0": 1.0, "2": 0.9, "4": 0.5, "40": 0.45},
            "post_video_likes_by_reaction_type": {"LIKE": 30, "LOVE": 5},
            "post_video_social_actions": {"COMMENT": 4, "SHARE": 6},
            "post_video_followers": 3,
        },
    )
    # IG today snapshot: viewers is NULL -> must fallback to reach with note; saves NULL -> blank
    store.upsert_metrics_batch(
        platform="ig",
        video_id="ig_1",
        snapshot_date="2026-12-17",
        metrics={
            "views": 500,
            "viewers": None,
            "reach": 400,
            "likes": 20,
            "comments": 2,
            "shares": 3,
            "saved": None,
            "ig_reels_avg_watch_time": 8000,
            "ig_reels_video_view_total_time": 4000000,
            "total_interactions": 25,
            "reels_skip_rate": 0.31,
        },
    )

    # Umami deduplicated cumulative range for open_a (and another website_id that should be filtered out)
    store.upsert_umami_range(
        website_id="w1",
        start_date="2026-12-15",
        end_date="2026-12-17",
        utm_content="open_a",
        visitors=25,
        visits=30,
        views=50,
    )
    store.upsert_umami_range(
        website_id="w_other",
        start_date="2026-12-15",
        end_date="2026-12-17",
        utm_content="open_a",
        visitors=999,
        visits=999,
        views=999,
    )

    reports_dir = tmp_path / "reports"
    summary = generate_report(
        store,
        snapshot_date="2026-12-17",
        reports_dir=reports_dir,
        website_ids=["w1"],
    )
    assert summary.csv_path.exists()
    assert summary.latest_path.exists()
    assert summary.readme_path.exists()
    assert summary.csv_path.read_text(encoding="utf-8") == summary.latest_path.read_text(encoding="utf-8")

    with summary.csv_path.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))

    assert list(rows[0].keys()) == CSV_COLUMNS
    # Sorted by published_at DESC -> ig_1 (Dec 16) first, fb_1 (Dec 15) second
    ig_row, fb_row = rows[0], rows[1]

    assert ig_row["platform"] == "ig"
    assert ig_row["utm_content"] == "open_b"
    assert ig_row["plays"] == "500"
    assert ig_row["plays_delta_1d"] == ""  # No yesterday snapshot -> blank, NOT 0
    assert ig_row["viewers"] == "400"
    assert "viewers fallback to reach" in ig_row["note"]
    assert ig_row["avg_watch_sec"] == "8.00"
    assert ig_row["avg_watch_pct"] == ""  # IG has no length_sec -> blank
    assert ig_row["saves"] == ""  # Missing -> blank, NOT 0
    assert ig_row["reach"] == "400"
    assert ig_row["total_watch_sec"] == "4000.0"
    assert ig_row["interactions"] == "25"
    assert ig_row["comments"] == "2"
    assert ig_row["shares"] == "3"
    assert ig_row["initial_plays"] == ""
    assert ig_row["retention_end"] == ""
    assert ig_row["site_visitors"] == ""  # No Umami rows -> blank, NOT 0

    assert fb_row["platform"] == "fb"
    assert fb_row["utm_content"] == "open_a"
    assert fb_row["plays"] == "1400"  # total plays incl. replays = Business Suite "Views"
    assert fb_row["plays_incl_replays"] == "1400"
    assert fb_row["initial_plays"] == "1250"
    assert fb_row["plays_delta_1d"] == "300"
    assert fb_row["reach"] == ""  # FB offers no reach for Reels
    assert fb_row["total_watch_sec"] == "18750.0"
    assert fb_row["retention_end"] == "0.4500"
    assert fb_row["interactions"] == "45"  # reactions 35 + comments 4 + shares 6
    assert fb_row["comments"] == "4"
    assert fb_row["shares"] == "6"
    assert fb_row["avg_watch_sec"] == "15.00"
    assert fb_row["avg_watch_pct"] == "0.5000"
    # 30 s reel, 40 intervals of 0.75 s: 3 s is key 4, the end is key 40
    assert fb_row["retention_3s"] == "0.5000"
    assert fb_row["biggest_drop_sec"] == "3.0"  # drop 0.9 -> 0.5 ends at key 4
    assert fb_row["reactions_or_likes"] == "35"
    assert fb_row["comments_shares"] == "10"
    assert fb_row["follows"] == "3"
    assert fb_row["site_visitors"] == "25"
    assert fb_row["site_visits"] == "30"
    assert fb_row["visit_rate"] == "0.0250"

    store.close()


def test_mailer_redacts_secrets_and_writes_alert_fallback(tmp_path: Path) -> None:
    cfg = Config(
        meta_token="SECRET_META_TOKEN_12345",
        smtp_host="smtp.example.invalid",
        smtp_port=587,
        smtp_user="sender",
        smtp_password="smtp_secret_password",
        mail_from="sender@example.invalid",
        mail_to="recipient@example.invalid",
        report_email=True,
    )
    reports_dir = tmp_path / "reports"

    # Simulate SMTP failure -> must not raise, must write redacted ALERT.txt
    with patch("meta_stats.mailer._send_smtp", side_effect=OSError("connection refused")):
        ok = send_alert_email(
            cfg,
            subject="[meta-stats] Alert",
            alerts=["Token invalid: access_token=SECRET_META_TOKEN_12345"],
            reports_dir=reports_dir,
        )
    assert ok is False
    alert_txt = (reports_dir / "ALERT.txt").read_text(encoding="utf-8")
    assert "SECRET_META_TOKEN_12345" not in alert_txt
    assert "access_token=***" in alert_txt


def test_daily_report_email_respects_report_email_toggle(tmp_path: Path) -> None:
    reports_dir = tmp_path / "reports"
    reports_dir.mkdir(parents=True)
    csv_path = reports_dir / "video_report_2026-12-17.csv"
    csv_path.write_text("platform,plays\nfb,100\n", encoding="utf-8")

    from meta_stats.report import ReportSummary

    summary = ReportSummary(
        snapshot_date="2026-12-17",
        csv_path=csv_path,
        latest_path=reports_dir / "latest.csv",
        readme_path=reports_dir / "README.md",
        total_videos=1,
        fb_videos=1,
        ig_videos=0,
        top_delta_videos=[{"platform": "fb", "video_id": "1", "caption": "Clip", "plays_delta_1d": 50}],
    )

    cfg_off = Config(
        smtp_host="smtp.example.invalid",
        smtp_port=587,
        mail_from="a@example.invalid",
        mail_to="b@example.invalid",
        report_email=False,
    )
    with patch("meta_stats.mailer._send_smtp") as mock_send:
        sent = send_daily_report_email(cfg_off, summary=summary, errors=[], reports_dir=reports_dir)
        assert sent is False
        mock_send.assert_not_called()

    cfg_on = Config(
        smtp_host="smtp.example.invalid",
        smtp_port=587,
        mail_from="a@example.invalid",
        mail_to="b@example.invalid",
        report_email=True,
    )
    captured: list[Any] = []

    def fake_send(_cfg: Config, msg: Any) -> None:
        captured.append(msg)

    with patch("meta_stats.mailer._send_smtp", side_effect=fake_send):
        sent = send_daily_report_email(cfg_on, summary=summary, errors=[], reports_dir=reports_dir)
        assert sent is True
        assert len(captured) == 1
        attachments = list(captured[0].iter_attachments())
        assert len(attachments) == 1
        assert attachments[0].get_filename() == "video_report_2026-12-17.csv"
        assert attachments[0].get_payload(decode=True) == csv_path.read_bytes()
