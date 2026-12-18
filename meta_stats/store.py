"""SQLite persistence layer for videos, metric snapshots, UTM mapping, Umami, and runs."""

from __future__ import annotations

import csv
import json
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "schema.sql"


class Store:
    """SQLite database wrapper with idempotent upserts."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.init_schema()

    def init_schema(self) -> None:
        schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
        self.conn.executescript(schema_sql)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()

    def upsert_video(
        self,
        *,
        platform: str,
        video_id: str,
        account_id: str,
        caption: str | None,
        permalink: str | None,
        published_at: str | None,
        length_sec: float | None,
        first_seen_at: str | None = None,
    ) -> None:
        seen_ts = first_seen_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        trimmed_caption = caption[:100] if caption else None
        self.conn.execute(
            """
            INSERT INTO videos (
                platform, video_id, account_id, caption, permalink,
                published_at, length_sec, first_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(platform, video_id) DO UPDATE SET
                account_id = excluded.account_id,
                caption = COALESCE(excluded.caption, videos.caption),
                permalink = COALESCE(excluded.permalink, videos.permalink),
                published_at = COALESCE(excluded.published_at, videos.published_at),
                length_sec = COALESCE(excluded.length_sec, videos.length_sec)
            """,
            (
                platform,
                video_id,
                account_id,
                trimmed_caption,
                permalink,
                published_at,
                length_sec,
                seen_ts,
            ),
        )
        self.conn.commit()

    def upsert_metric_snapshot(
        self,
        *,
        platform: str,
        video_id: str,
        snapshot_date: str,
        metric: str,
        value_num: float | None,
        value_json: str | None,
        fetched_at: str | None = None,
    ) -> None:
        ts = fetched_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.conn.execute(
            """
            INSERT INTO metric_snapshots (
                platform, video_id, snapshot_date, metric, value_num, value_json, fetched_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(platform, video_id, snapshot_date, metric) DO UPDATE SET
                value_num = excluded.value_num,
                value_json = excluded.value_json,
                fetched_at = excluded.fetched_at
            """,
            (platform, video_id, snapshot_date, metric, value_num, value_json, ts),
        )
        self.conn.commit()

    def upsert_metrics_batch(
        self,
        *,
        platform: str,
        video_id: str,
        snapshot_date: str,
        metrics: dict[str, Any],
        fetched_at: str | None = None,
    ) -> None:
        ts = fetched_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows: list[tuple[Any, ...]] = []
        for metric_name, raw_val in metrics.items():
            value_num: float | None = None
            value_json: str | None = None
            if raw_val is None or raw_val == "":
                value_num = None
                value_json = None
            elif isinstance(raw_val, bool):
                value_num = float(int(raw_val))
            elif isinstance(raw_val, (int, float)):
                value_num = float(raw_val)
            elif isinstance(raw_val, (dict, list)):
                if len(raw_val) == 0:
                    value_json = None
                else:
                    value_json = json.dumps(raw_val, ensure_ascii=False, sort_keys=True)
            else:
                try:
                    value_num = float(raw_val)
                except (ValueError, TypeError):
                    value_json = json.dumps(raw_val, ensure_ascii=False)
            rows.append(
                (platform, video_id, snapshot_date, metric_name, value_num, value_json, ts)
            )

        self.conn.executemany(
            """
            INSERT INTO metric_snapshots (
                platform, video_id, snapshot_date, metric, value_num, value_json, fetched_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(platform, video_id, snapshot_date, metric) DO UPDATE SET
                value_num = excluded.value_num,
                value_json = excluded.value_json,
                fetched_at = excluded.fetched_at
            """,
            rows,
        )
        self.conn.commit()

    def import_utm_map(self, csv_path: str | Path) -> int:
        """Import utm_map.csv into video_utm. Supports video_id or permalink matching."""
        path = Path(csv_path)
        if not path.exists():
            logger.info("UTM map file not found at %s; skipping import", path)
            return 0

        imported = 0
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            for row in reader:
                platform = (row.get("platform") or "").strip().lower()
                utm_content = (row.get("utm_content") or "").strip()
                if not platform or not utm_content:
                    continue

                raw_ref = (
                    row.get("video_id_or_permalink")
                    or row.get("video_id")
                    or row.get("permalink")
                    or ""
                ).strip()
                if not raw_ref:
                    continue

                video_id = raw_ref
                if raw_ref.startswith("http://") or raw_ref.startswith("https://") or "/" in raw_ref:
                    normalized = raw_ref.rstrip("/")
                    match = self.conn.execute(
                        """
                        SELECT video_id FROM videos
                        WHERE platform = ? AND RTRIM(permalink, '/') = ?
                        LIMIT 1
                        """,
                        (platform, normalized),
                    ).fetchone()
                    if match is None:
                        logger.debug(
                            "UTM map permalink not yet matched in videos: %s (%s)",
                            raw_ref,
                            platform,
                        )
                        continue
                    video_id = str(match["video_id"])

                self.conn.execute(
                    """
                    INSERT INTO video_utm (platform, video_id, utm_content)
                    VALUES (?, ?, ?)
                    ON CONFLICT(platform, video_id) DO UPDATE SET
                        utm_content = excluded.utm_content
                    """,
                    (platform, video_id, utm_content),
                )
                imported += 1

        self.conn.commit()
        return imported

    def upsert_umami_daily(
        self,
        *,
        website_id: str,
        date: str,
        utm_content: str,
        visitors: int | None,
        visits: int | None,
        views: int | None,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO umami_daily (
                website_id, date, utm_content, visitors, visits, views
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(website_id, date, utm_content) DO UPDATE SET
                visitors = excluded.visitors,
                visits = excluded.visits,
                views = excluded.views
            """,
            (website_id, date, utm_content, visitors, visits, views),
        )
        self.conn.commit()

    def upsert_umami_range(
        self,
        *,
        website_id: str,
        start_date: str,
        end_date: str,
        utm_content: str,
        visitors: int | None,
        visits: int | None,
        views: int | None,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO umami_range (
                website_id, start_date, end_date, utm_content, visitors, visits, views
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(website_id, start_date, end_date, utm_content) DO UPDATE SET
                visitors = excluded.visitors,
                visits = excluded.visits,
                views = excluded.views
            """,
            (website_id, start_date, end_date, utm_content, visitors, visits, views),
        )
        self.conn.commit()

    def start_run(self, started_at: str | None = None) -> int:
        ts = started_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        cur = self.conn.execute(
            "INSERT INTO runs (started_at, status) VALUES (?, ?)",
            (ts, "running"),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def finish_run(
        self,
        run_id: int,
        *,
        status: str,
        videos_ok: int,
        videos_failed: int,
        error_summary: str | None = None,
        finished_at: str | None = None,
    ) -> None:
        ts = finished_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.conn.execute(
            """
            UPDATE runs
            SET finished_at = ?, status = ?, videos_ok = ?, videos_failed = ?, error_summary = ?
            WHERE run_id = ?
            """,
            (ts, status, videos_ok, videos_failed, error_summary, run_id),
        )
        self.conn.commit()

    def last_successful_run_time(self) -> datetime | None:
        row = self.conn.execute(
            """
            SELECT finished_at FROM runs
            WHERE status = 'success' AND finished_at IS NOT NULL
            ORDER BY run_id DESC
            LIMIT 1
            """
        ).fetchone()
        if not row or not row["finished_at"]:
            return None
        text = str(row["finished_at"])
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        return datetime.fromisoformat(text).astimezone(timezone.utc)

    def previous_platform_video_count(self, platform: str, before_date: str) -> int:
        row = self.conn.execute(
            """
            SELECT snapshot_date, COUNT(DISTINCT video_id) AS cnt
            FROM metric_snapshots
            WHERE platform = ? AND snapshot_date < ?
            GROUP BY snapshot_date
            ORDER BY snapshot_date DESC
            LIMIT 1
            """,
            (platform, before_date),
        ).fetchone()
        return int(row["cnt"]) if row else 0

    def previous_run_had_umami_failure(self, current_run_id: int) -> bool:
        row = self.conn.execute(
            """
            SELECT error_summary FROM runs
            WHERE run_id < ? AND finished_at IS NOT NULL
            ORDER BY run_id DESC
            LIMIT 1
            """,
            (current_run_id,),
        ).fetchone()
        if not row or not row["error_summary"]:
            return False
        return "umami_error" in str(row["error_summary"]).lower()

    def get_all_videos(self) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                """
                SELECT v.*, u.utm_content
                FROM videos v
                LEFT JOIN video_utm u
                    ON v.platform = u.platform AND v.video_id = u.video_id
                ORDER BY v.published_at DESC, v.platform ASC, v.video_id ASC
                """
            ).fetchall()
        )

    def get_snapshots_for_date(self, snapshot_date: str) -> dict[tuple[str, str], dict[str, sqlite3.Row]]:
        rows = self.conn.execute(
            """
            SELECT platform, video_id, metric, value_num, value_json
            FROM metric_snapshots
            WHERE snapshot_date = ?
            """,
            (snapshot_date,),
        ).fetchall()
        result: dict[tuple[str, str], dict[str, sqlite3.Row]] = {}
        for row in rows:
            key = (str(row["platform"]), str(row["video_id"]))
            result.setdefault(key, {})[str(row["metric"])] = row
        return result

    def get_umami_totals(
        self,
        utm_content: str,
        start_date: str,
        end_date: str,
        website_ids: list[str] | None = None,
    ) -> tuple[int | None, int | None]:
        """Return deduplicated cumulative (visitors, visits) from umami_range filtered by website_id."""
        if website_ids:
            placeholders = ",".join("?" for _ in website_ids)
            row = self.conn.execute(
                f"""
                SELECT
                    SUM(visitors) AS total_visitors,
                    SUM(visits) AS total_visits
                FROM umami_range
                WHERE utm_content = ?
                  AND start_date = ?
                  AND end_date = ?
                  AND website_id IN ({placeholders})
                """,
                (utm_content, start_date, end_date, *website_ids),
            ).fetchone()
        else:
            row = self.conn.execute(
                """
                SELECT
                    SUM(visitors) AS total_visitors,
                    SUM(visits) AS total_visits
                FROM umami_range
                WHERE utm_content = ? AND start_date = ? AND end_date = ?
                """,
                (utm_content, start_date, end_date),
            ).fetchone()

        if not row:
            return None, None
        visitors = int(row["total_visitors"]) if row["total_visitors"] is not None else None
        visits = int(row["total_visits"]) if row["total_visits"] is not None else None
        return visitors, visits
