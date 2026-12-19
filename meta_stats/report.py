"""Generate daily CSV reports, latest.csv, and reports/README.md."""

from __future__ import annotations

import csv
import json
import shutil
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from meta_stats.store import Store

PACIFIC_TZ = ZoneInfo("America/Los_Angeles")

CSV_COLUMNS = [
    "platform",
    "published_at",
    "caption",
    "permalink",
    "utm_content",
    "days_live",
    "plays",
    "plays_incl_replays",
    "initial_plays",
    "plays_delta_1d",
    "viewers",
    "reach",
    "avg_watch_sec",
    "avg_watch_pct",
    "total_watch_sec",
    "retention_3s",
    "retention_end",
    "biggest_drop_sec",
    "skip_rate",
    "interactions",
    "reactions_or_likes",
    "comments",
    "shares",
    "comments_shares",
    "saves",
    "follows",
    "site_visitors",
    "site_visits",
    "visit_rate",
    "note",
]

REPORT_README_CONTENT = """# Video Report Column Definitions

Generated automatically by `meta-stats`. Missing values are left blank (never filled with `0`).
Meta metrics are cumulative (lifetime since publish); Umami metrics are summed daily from publish date through the report date.

| Column | Definition & Data Source |
| --- | --- |
| `platform` | `fb` (Facebook Page Reels) or `ig` (Instagram Reels). |
| `published_at` | Publish timestamp converted to US Pacific Time (`America/Los_Angeles`). |
| `caption` | First 100 characters of the video description/caption. |
| `permalink` | Public URL of the video. |
| `utm_content` | Matched from `utm_map.csv` (`video_utm` table). |
| `days_live` | Days elapsed between Pacific publish date and `snapshot_date`. |
| `plays` | Total plays including replays, the figure Meta shows as Views. FB: `fb_reels_total_plays`; IG: `views`. |
| `plays_incl_replays` | FB: `fb_reels_total_plays`, the same as `plays` (kept for existing readers); IG: blank. |
| `initial_plays` | FB: `blue_reels_play_count` (plays that started after an impression, excluding replays); IG: blank. |
| `plays_delta_1d` | `plays` today minus `plays` yesterday (blank if either day is missing). |
| `viewers` | FB: `post_total_media_view_unique` (older snapshots: `post_impressions_unique`, since deprecated by Meta; blank when Meta returns neither); IG: `viewers` (falls back to `reach` when unavailable, noted in `note`). |
| `reach` | IG: `reach` (unique accounts that saw the reel); FB: blank, Meta offers no reach metric for Reels. |
| `avg_watch_sec` | Average watch time in seconds (FB: `post_video_avg_time_watched / 1000`; IG: `ig_reels_avg_watch_time / 1000`). |
| `avg_watch_pct` | `avg_watch_sec / length_sec` (blank when video length is unavailable, e.g. IG). |
| `total_watch_sec` | Total watch time in seconds, replays included (FB: `post_video_view_time / 1000`; IG: `ig_reels_video_view_total_time / 1000`). |
| `retention_3s` | Approximate retention percentage around 3 seconds from FB `post_video_retention_graph`. |
| `retention_end` | FB: last point of `post_video_retention_graph`, the share of plays still watching at the end; IG: blank. |
| `biggest_drop_sec` | Approximate timestamp (seconds) of the steepest drop in FB `post_video_retention_graph`. |
| `skip_rate` | IG `reels_skip_rate` (estimated 3-second skip rate). |
| `interactions` | IG: `total_interactions`; FB: `reactions_or_likes + comments_shares`, which is how Business Suite counts interactions. |
| `reactions_or_likes` | FB: sum of `post_video_likes_by_reaction_type`; IG: `likes`. |
| `comments` | IG: `comments`; FB: the `COMMENT` part of `post_video_social_actions` when Meta breaks it down, else blank. |
| `shares` | IG: `shares`; FB: the `SHARE` part of `post_video_social_actions` when Meta breaks it down, else blank. |
| `comments_shares` | FB: `post_video_social_actions` (comments + shares combined); IG: `comments + shares`. |
| `saves` | IG: `saved`; FB: blank. |
| `follows` | FB: `post_video_followers`; IG: blank. |
| `site_visitors` | Cumulative Umami `visitors` for `utm_content` from publish date through report date. |
| `site_visits` | Cumulative Umami `visits` for `utm_content` from publish date through report date. |
| `visit_rate` | `site_visitors / viewers` (blank when denominator or numerator is missing/zero). |
| `note` | Notes on missing data, metric fallbacks, API errors, or IG 48-hour delay. |
"""


@dataclass
class ReportSummary:
    snapshot_date: str
    csv_path: Path
    latest_path: Path
    readme_path: Path
    total_videos: int
    fb_videos: int
    ig_videos: int
    top_delta_videos: list[dict[str, Any]]


def _parse_utc(iso_str: str | None) -> datetime | None:
    if not iso_str:
        return None
    text = iso_str.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _fmt_int(value: float | None) -> str:
    if value is None:
        return ""
    return str(round(value))


def _fmt_float(value: float | None, decimals: int = 2) -> str:
    if value is None:
        return ""
    return f"{value:.{decimals}f}"


def _get_num(metrics: dict[str, Any], name: str) -> float | None:
    row = metrics.get(name)
    if row is None:
        return None
    val = row["value_num"]
    return float(val) if val is not None else None


def _get_json(metrics: dict[str, Any], name: str) -> Any:
    row = metrics.get(name)
    if row is None or not row["value_json"]:
        return None
    try:
        return json.loads(row["value_json"])
    except (ValueError, TypeError):
        return None


def _sum_json_or_num(metrics: dict[str, Any], name: str) -> float | None:
    num = _get_num(metrics, name)
    if num is not None:
        return num
    obj = _get_json(metrics, name)
    if isinstance(obj, dict) and obj:
        total = 0.0
        found = False
        for v in obj.values():
            if isinstance(v, (int, float)):
                total += float(v)
                found = True
        return total if found else None
    return None


def _retention_end(graph: Any) -> float | None:
    """Last point of Meta's retention curve: the share of plays still watching at the end."""
    points: list[tuple[int, float]] = []
    if isinstance(graph, dict):
        for k, v in graph.items():
            try:
                points.append((int(k), float(v)))
            except (ValueError, TypeError):
                continue
    elif isinstance(graph, list):
        points = [(i, float(v)) for i, v in enumerate(graph) if isinstance(v, (int, float))]
    if len(points) < 2:
        return None
    return max(points)[1]


def _social_action(obj: Any, key: str) -> float | None:
    """One action type (COMMENT or SHARE) from FB post_video_social_actions, if broken down."""
    if not isinstance(obj, dict):
        return None
    for k, v in obj.items():
        if str(k).upper() == key and isinstance(v, (int, float)):
            return float(v)
    return None


def _sum_present(*values: float | None) -> float | None:
    present = [v for v in values if v is not None]
    return sum(present) if present else None


def _analyze_retention_graph(
    graph: Any, length_sec: float | None
) -> tuple[float | None, float | None]:
    """Compute approximate retention at 3s and timestamp (sec) of largest drop."""
    if not graph:
        return None, None

    points: list[tuple[int, float]] = []
    if isinstance(graph, dict):
        for k, v in graph.items():
            try:
                idx = int(k)
                val = float(v)
                points.append((idx, val))
            except (ValueError, TypeError):
                continue
        points.sort(key=lambda item: item[0])
    elif isinstance(graph, list):
        for idx, v in enumerate(graph):
            if isinstance(v, (int, float)):
                points.append((idx, float(v)))

    if len(points) < 2:
        return None, None

    values = [p[1] for p in points]
    num_intervals = max(1, len(values) - 1)
    step_sec = (length_sec / num_intervals) if (length_sec and length_sec > 0) else 1.0

    # Retention around 3 seconds
    idx_3s = min(len(values) - 1, max(0, round(3.0 / step_sec)))
    retention_3s = values[idx_3s]

    # Steepest drop between consecutive buckets
    max_drop = -1.0
    drop_idx = 1
    for i in range(1, len(values)):
        drop = values[i - 1] - values[i]
        if drop > max_drop:
            max_drop = drop
            drop_idx = i

    biggest_drop_sec = round(drop_idx * step_sec, 1) if max_drop > 0 else None
    return retention_3s, biggest_drop_sec


def generate_report(
    store: Store,
    *,
    snapshot_date: str,
    reports_dir: Path,
    extra_notes: dict[tuple[str, str], list[str]] | None = None,
    website_ids: list[str] | None = None,
) -> ReportSummary:
    """Generate video_report_YYYY-MM-DD.csv, latest.csv, and README.md."""
    reports_dir.mkdir(parents=True, exist_ok=True)
    snap_day = date.fromisoformat(snapshot_date)
    prev_date = (snap_day - timedelta(days=1)).isoformat()

    videos = store.get_all_videos()
    today_snaps = store.get_snapshots_for_date(snapshot_date)
    prev_snaps = store.get_snapshots_for_date(prev_date)
    extra_notes = extra_notes or {}

    rows_out: list[dict[str, str]] = []
    delta_candidates: list[dict[str, Any]] = []
    fb_count = 0
    ig_count = 0

    for video in videos:
        platform = str(video["platform"])
        video_id = str(video["video_id"])
        key = (platform, video_id)
        today_m = today_snaps.get(key, {})
        prev_m = prev_snaps.get(key, {})

        if platform == "fb":
            fb_count += 1
        elif platform == "ig":
            ig_count += 1

        notes: list[str] = list(extra_notes.get(key, []))

        pub_utc = _parse_utc(video["published_at"])
        if pub_utc is not None:
            pub_pac = pub_utc.astimezone(PACIFIC_TZ)
            published_at_str = pub_pac.strftime("%Y-%m-%d %H:%M")
            pub_date_pac = pub_pac.date()
            days_live: int | None = max(0, (snap_day - pub_date_pac).days)
        else:
            published_at_str = ""
            pub_date_pac = None
            days_live = None

        length_sec = float(video["length_sec"]) if video["length_sec"] is not None else None
        utm_content = str(video["utm_content"] or "")

        plays: float | None = None
        plays_incl_replays: float | None = None
        initial_plays: float | None = None
        prev_plays: float | None = None
        viewers: float | None = None
        reach: float | None = None
        avg_watch_sec: float | None = None
        total_watch_sec: float | None = None
        retention_3s: float | None = None
        retention_end: float | None = None
        interactions: float | None = None
        comments: float | None = None
        shares: float | None = None
        biggest_drop_sec: float | None = None
        skip_rate: float | None = None
        reactions_or_likes: float | None = None
        comments_shares: float | None = None
        saves: float | None = None
        follows: float | None = None

        if platform == "fb":
            plays = _get_num(today_m, "fb_reels_total_plays")
            plays_incl_replays = plays
            initial_plays = _get_num(today_m, "blue_reels_play_count")
            prev_plays = _get_num(prev_m, "fb_reels_total_plays")
            viewers = _get_num(today_m, "post_total_media_view_unique")
            if viewers is None:
                viewers = _get_num(today_m, "post_impressions_unique")

            avg_ms = _get_num(today_m, "post_video_avg_time_watched")
            if avg_ms is not None:
                avg_watch_sec = avg_ms / 1000.0

            ret_graph = _get_json(today_m, "post_video_retention_graph")
            retention_3s, biggest_drop_sec = _analyze_retention_graph(ret_graph, length_sec)
            retention_end = _retention_end(ret_graph)

            view_ms = _get_num(today_m, "post_video_view_time")
            if view_ms is not None:
                total_watch_sec = view_ms / 1000.0

            reactions_or_likes = _sum_json_or_num(today_m, "post_video_likes_by_reaction_type")
            if reactions_or_likes is not None:
                notes.append("FB reactions total")

            comments_shares = _sum_json_or_num(today_m, "post_video_social_actions")
            if comments_shares is not None:
                notes.append("FB comments+shares combined")
            social = _get_json(today_m, "post_video_social_actions")
            comments = _social_action(social, "COMMENT")
            shares = _social_action(social, "SHARE")
            interactions = _sum_present(reactions_or_likes, comments_shares)

            follows = _get_num(today_m, "post_video_followers")

        elif platform == "ig":
            plays = _get_num(today_m, "views")
            prev_plays = _get_num(prev_m, "views")

            viewers = _get_num(today_m, "viewers")
            if viewers is None:
                reach = _get_num(today_m, "reach")
                if reach is not None:
                    viewers = reach
                    notes.append("viewers fallback to reach")

            reach = _get_num(today_m, "reach")

            avg_ms = _get_num(today_m, "ig_reels_avg_watch_time")
            if avg_ms is not None:
                avg_watch_sec = avg_ms / 1000.0
            view_ms = _get_num(today_m, "ig_reels_video_view_total_time")
            if view_ms is not None:
                total_watch_sec = view_ms / 1000.0

            skip_rate = _get_num(today_m, "reels_skip_rate")
            reactions_or_likes = _get_num(today_m, "likes")
            interactions = _get_num(today_m, "total_interactions")

            comments = _get_num(today_m, "comments")
            shares = _get_num(today_m, "shares")
            if comments is not None or shares is not None:
                comments_shares = (comments or 0.0) + (shares or 0.0)

            saves = _get_num(today_m, "saved")

            if not today_m:
                notes.append("no IG snapshot data yet (up to 48h delay)")

        plays_delta_1d: float | None = None
        if plays is not None and prev_plays is not None:
            plays_delta_1d = plays - prev_plays
            delta_candidates.append(
                {
                    "platform": platform,
                    "video_id": video_id,
                    "caption": str(video["caption"] or "")[:40],
                    "plays_delta_1d": round(plays_delta_1d),
                }
            )

        avg_watch_pct: float | None = None
        if avg_watch_sec is not None and length_sec is not None and length_sec > 0:
            avg_watch_pct = avg_watch_sec / length_sec

        site_visitors: int | None = None
        site_visits: int | None = None
        if utm_content:
            start_d = pub_date_pac.isoformat() if pub_date_pac else snapshot_date
            site_visitors, site_visits = store.get_umami_totals(
                utm_content, start_d, snapshot_date, website_ids=website_ids
            )

        visit_rate: float | None = None
        if site_visitors is not None and viewers is not None and viewers > 0:
            visit_rate = site_visitors / viewers

        if plays is None and today_m:
            notes.append("plays missing")

        # Deduplicate notes while preserving order
        seen_notes: list[str] = []
        for n in notes:
            if n and n not in seen_notes:
                seen_notes.append(n)

        rows_out.append(
            {
                "platform": platform,
                "published_at": published_at_str,
                "caption": str(video["caption"] or ""),
                "permalink": str(video["permalink"] or ""),
                "utm_content": utm_content,
                "days_live": str(days_live) if days_live is not None else "",
                "plays": _fmt_int(plays),
                "plays_incl_replays": _fmt_int(plays_incl_replays),
                "initial_plays": _fmt_int(initial_plays),
                "plays_delta_1d": _fmt_int(plays_delta_1d),
                "viewers": _fmt_int(viewers),
                "reach": _fmt_int(reach),
                "avg_watch_sec": _fmt_float(avg_watch_sec, 2),
                "avg_watch_pct": _fmt_float(avg_watch_pct, 4),
                "total_watch_sec": _fmt_float(total_watch_sec, 1),
                "retention_3s": _fmt_float(retention_3s, 4),
                "retention_end": _fmt_float(retention_end, 4),
                "biggest_drop_sec": _fmt_float(biggest_drop_sec, 1),
                "skip_rate": _fmt_float(skip_rate, 4),
                "interactions": _fmt_int(interactions),
                "reactions_or_likes": _fmt_int(reactions_or_likes),
                "comments": _fmt_int(comments),
                "shares": _fmt_int(shares),
                "comments_shares": _fmt_int(comments_shares),
                "saves": _fmt_int(saves),
                "follows": _fmt_int(follows),
                "site_visitors": _fmt_int(site_visitors),
                "site_visits": _fmt_int(site_visits),
                "visit_rate": _fmt_float(visit_rate, 4),
                "note": "; ".join(seen_notes),
            }
        )

    csv_path = reports_dir / f"video_report_{snapshot_date}.csv"
    latest_path = reports_dir / "latest.csv"
    readme_path = reports_dir / "README.md"

    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(rows_out)

    shutil.copyfile(csv_path, latest_path)
    readme_path.write_text(REPORT_README_CONTENT, encoding="utf-8")

    delta_candidates.sort(key=lambda item: item["plays_delta_1d"], reverse=True)
    return ReportSummary(
        snapshot_date=snapshot_date,
        csv_path=csv_path,
        latest_path=latest_path,
        readme_path=readme_path,
        total_videos=len(rows_out),
        fb_videos=fb_count,
        ig_videos=ig_count,
        top_delta_videos=delta_candidates[:3],
    )
