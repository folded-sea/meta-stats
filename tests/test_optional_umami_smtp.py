"""Tests for optional Umami and optional SMTP configuration."""

from __future__ import annotations

import csv
import logging
from pathlib import Path
from unittest.mock import patch

import pytest

from meta_stats.__main__ import main
from meta_stats.collect_fb import CollectResult
from meta_stats.config import Config, ConfigError, load_config
from meta_stats.mailer import send_alert_email, send_daily_report_email
from meta_stats.token import TokenStatus


def test_partial_umami_config_raises_error(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.env"
    cfg_file.write_text(
        "META_APP_ID=a\nMETA_APP_SECRET=s\nMETA_TOKEN=t\nFB_PAGE_ID=p\n"
        "UMAMI_URL=https://umami.example.invalid\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError) as exc_info:
        load_config(cfg_file)
    msg = str(exc_info.value)
    assert "UMAMI_API_KEY" in msg
    assert "UMAMI_WEBSITE_IDS" in msg


def test_partial_smtp_config_raises_error(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.env"
    cfg_file.write_text(
        "META_APP_ID=a\nMETA_APP_SECRET=s\nMETA_TOKEN=t\nFB_PAGE_ID=p\n"
        "SMTP_HOST=smtp.example.invalid\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError) as exc_info:
        load_config(cfg_file)
    msg = str(exc_info.value)
    assert "MAIL_FROM" in msg
    assert "MAIL_TO" in msg


def test_once_without_umami_or_smtp_succeeds_and_skips_umami(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.env"
    cfg_file.write_text(
        "META_APP_ID=app1\nMETA_APP_SECRET=sec1\nMETA_TOKEN=tok1\nFB_PAGE_ID=page1\n",
        encoding="utf-8",
    )
    db_path = tmp_path / "stats.db"
    reports_dir = tmp_path / "reports"
    log_file = tmp_path / "run.log"

    def fake_fb_collect(_client, store, *, page_id, page_token, snapshot_date, now=None):
        store.upsert_video(
            platform="fb",
            video_id="fb_101",
            account_id=page_id,
            caption="Test Reel",
            permalink="https://www.facebook.com/reel/fb_101/",
            published_at="2026-12-17T18:00:00Z",
            length_sec=20.0,
        )
        store.upsert_metrics_batch(
            platform="fb",
            video_id="fb_101",
            snapshot_date=snapshot_date,
            metrics={"blue_reels_play_count": 300, "post_impressions_unique": 250},
        )
        return CollectResult(platform="fb", videos_found=1, videos_ok=1)

    valid_status = TokenStatus(
        is_valid=True,
        expires_at=0,
        data_access_expires_at=0,
        days_until_expiry=None,
        days_until_data_access_expiry=None,
        scopes=["read_insights"],
        token_type="SYSTEM_USER",
        alerts=[],
    )

    with (
        patch("meta_stats.__main__.check_token", return_value=valid_status),
        patch("meta_stats.__main__.resolve_page_and_ig", return_value=("page_tok", None)),
        patch("meta_stats.__main__.collect_fb_reels", side_effect=fake_fb_collect),
        patch("meta_stats.__main__.collect_umami_daily") as mock_umami_daily,
        patch("meta_stats.__main__.collect_umami_cumulative") as mock_umami_cum,
        patch("meta_stats.mailer._send_smtp") as mock_smtp,
    ):
        rc = main(
            [
                "--once",
                "--config",
                str(cfg_file),
                "--db",
                str(db_path),
                "--reports-dir",
                str(reports_dir),
                "--utm-map",
                str(tmp_path / "nonexistent_utm.csv"),
                "--log-file",
                str(log_file),
                "--date",
                "2026-12-18",
            ]
        )

    assert rc == 0
    mock_umami_daily.assert_not_called()
    mock_umami_cum.assert_not_called()
    mock_smtp.assert_not_called()

    csv_path = reports_dir / "video_report_2026-12-18.csv"
    assert csv_path.exists()
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    assert rows[0]["plays"] == "300"
    assert rows[0]["site_visitors"] == ""
    assert rows[0]["site_visits"] == ""
    assert rows[0]["visit_rate"] == ""


def test_alerts_without_smtp_log_only(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    cfg = Config(smtp_enabled=False)
    with patch("meta_stats.mailer._send_smtp") as mock_smtp, caplog.at_level(logging.WARNING):
        sent = send_alert_email(
            cfg,
            subject="[meta-stats] Alert",
            alerts=["Token expires soon"],
            reports_dir=tmp_path,
        )
    assert sent is False
    mock_smtp.assert_not_called()
    assert "Token expires soon" in caplog.text
    assert not (tmp_path / "ALERT.txt").exists()

    # Daily report email also skipped cleanly without SMTP
    from meta_stats.report import ReportSummary

    csv_path = tmp_path / "video_report_2026-12-18.csv"
    csv_path.write_text("platform,plays\nfb,1\n", encoding="utf-8")
    summary = ReportSummary(
        snapshot_date="2026-12-18",
        csv_path=csv_path,
        latest_path=tmp_path / "latest.csv",
        readme_path=tmp_path / "README.md",
        total_videos=1,
        fb_videos=1,
        ig_videos=0,
        top_delta_videos=[],
    )
    with patch("meta_stats.mailer._send_smtp") as mock_smtp2:
        assert send_daily_report_email(cfg, summary=summary, errors=[], reports_dir=tmp_path) is False
        mock_smtp2.assert_not_called()
