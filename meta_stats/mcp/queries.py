"""Read-only SQLite query layer for the meta-stats MCP server.

Opens stats.db strictly with mode=ro and PRAGMA query_only=ON.
Never imports meta_client, token, or any write/Umami module.
"""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from meta_stats.logging_utils import redact_text

PACIFIC_TZ = ZoneInfo("America/Los_Angeles")

MAX_LIST_LIMIT = 200
MAX_TOP_LIMIT = 50
MAX_HISTORY_DAYS = 400
MAX_RESPONSE_BYTES = 1_048_576  # 1 MB

VALID_PLATFORMS = frozenset({"fb", "ig"})
VALID_PLATFORM_FILTERS = frozenset({"fb", "ig", "all"})

METRIC_WHITELIST = (
    "plays",
    "plays_incl_replays",
    "initial_plays",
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
)

TOP_METRIC_WHITELIST = METRIC_WHITELIST + ("plays_delta_1d",)


class QueryError(ValueError):
    """Safe, user-facing query or validation error (no SQL/path/stack details)."""


def open_readonly_connection(db_path: str | Path) -> sqlite3.Connection:
    """Open SQLite in strict read-only mode without WAL modification."""
    path = Path(db_path).resolve()
    if not path.exists():
        raise QueryError("Stats database is not available.")
    uri = f"file:{quote(str(path))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


def _run_with_retry(db_path: str | Path, fn: Any) -> Any:
    """Execute a read-only DB function with up to 3 retries on lock/rollback errors."""
    delays = (0.1, 0.3, 0.7)
    last_exc: Exception | None = None
    for attempt in range(len(delays) + 1):
        conn: sqlite3.Connection | None = None
        try:
            conn = open_readonly_connection(db_path)
            return fn(conn)
        except QueryError:
            raise
        except sqlite3.OperationalError as exc:
            last_exc = exc
            msg = str(exc).lower()
            retryable = "locked" in msg or "busy" in msg or "readonly" in msg
            if retryable and attempt < len(delays):
                time.sleep(delays[attempt])
                continue
            raise QueryError("Database is temporarily busy; please retry shortly.") from None
        except sqlite3.DatabaseError:
            raise QueryError("Failed to read stats database.") from None
        finally:
            if conn is not None:
                conn.close()
    raise QueryError("Database is temporarily busy; please retry shortly.") from last_exc


def _parse_date_param(value: str | None, name: str) -> date | None:
    if value is None or value == "":
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise QueryError(f"Invalid {name}: expected YYYY-MM-DD.") from exc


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


def _pub_pacific(iso_str: str | None) -> tuple[str | None, date | None]:
    dt = _parse_utc(iso_str)
    if dt is None:
        return None, None
    pac = dt.astimezone(PACIFIC_TZ)
    return pac.strftime("%Y-%m-%d %H:%M"), pac.date()


def _has_media_type_column(conn: sqlite3.Connection) -> bool:
    rows = conn.execute("PRAGMA table_info(videos)").fetchall()
    return any(str(r["name"]) == "media_type" for r in rows)


def _get_num(metrics: dict[str, sqlite3.Row], name: str) -> float | None:
    row = metrics.get(name)
    if row is None or row["value_num"] is None:
        return None
    return float(row["value_num"])


def _get_json(metrics: dict[str, sqlite3.Row], name: str) -> Any:
    row = metrics.get(name)
    if row is None or not row["value_json"]:
        return None
    try:
        return json.loads(row["value_json"])
    except (ValueError, TypeError):
        return None


def _sum_json_or_num(metrics: dict[str, sqlite3.Row], name: str) -> float | None:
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


def _analyze_retention(graph: Any, length_sec: float | None) -> tuple[float | None, float | None]:
    if not graph:
        return None, None
    points: list[tuple[int, float]] = []
    if isinstance(graph, dict):
        for k, v in graph.items():
            try:
                points.append((int(k), float(v)))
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
    idx_3s = min(len(values) - 1, max(0, round(3.0 / step_sec)))
    retention_3s = round(values[idx_3s], 4)

    max_drop = -1.0
    drop_idx = 1
    for i in range(1, len(values)):
        drop = values[i - 1] - values[i]
        if drop > max_drop:
            max_drop = drop
            drop_idx = i
    biggest_drop_sec = round(drop_idx * step_sec, 1) if max_drop > 0 else None
    return retention_3s, biggest_drop_sec


def _to_int(val: float | None) -> int | None:
    return round(val) if val is not None else None


def _compute_metrics_dict(
    platform: str,
    length_sec: float | None,
    snap: dict[str, sqlite3.Row],
    prev_snap: dict[str, sqlite3.Row] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Convert raw metric_snapshots rows into CSV-aligned metric names (missing -> None)."""
    notes: list[str] = []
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
        plays = _get_num(snap, "fb_reels_total_plays")
        plays_incl_replays = plays
        initial_plays = _get_num(snap, "blue_reels_play_count")
        if prev_snap:
            prev_plays = _get_num(prev_snap, "fb_reels_total_plays")
        viewers = _get_num(snap, "post_total_media_view_unique")
        if viewers is None:
            viewers = _get_num(snap, "post_impressions_unique")

        avg_ms = _get_num(snap, "post_video_avg_time_watched")
        if avg_ms is not None:
            avg_watch_sec = round(avg_ms / 1000.0, 2)

        ret_graph = _get_json(snap, "post_video_retention_graph")
        retention_3s, biggest_drop_sec = _analyze_retention(ret_graph, length_sec)
        end = _retention_end(ret_graph)
        retention_end = round(end, 4) if end is not None else None
        view_ms = _get_num(snap, "post_video_view_time")
        if view_ms is not None:
            total_watch_sec = round(view_ms / 1000.0, 1)

        reactions_or_likes = _sum_json_or_num(snap, "post_video_likes_by_reaction_type")
        if reactions_or_likes is not None:
            notes.append("FB reactions total")
        comments_shares = _sum_json_or_num(snap, "post_video_social_actions")
        if comments_shares is not None:
            notes.append("FB comments+shares combined")
        social = _get_json(snap, "post_video_social_actions")
        comments = _social_action(social, "COMMENT")
        shares = _social_action(social, "SHARE")
        interactions = _sum_present(reactions_or_likes, comments_shares)
        follows = _get_num(snap, "post_video_followers")

    elif platform == "ig":
        plays = _get_num(snap, "views")
        if prev_snap:
            prev_plays = _get_num(prev_snap, "views")

        viewers = _get_num(snap, "viewers")
        if viewers is None:
            reach = _get_num(snap, "reach")
            if reach is not None:
                viewers = reach
                notes.append("viewers fallback to reach")

        reach = _get_num(snap, "reach")
        avg_ms = _get_num(snap, "ig_reels_avg_watch_time")
        if avg_ms is not None:
            avg_watch_sec = round(avg_ms / 1000.0, 2)
        view_ms = _get_num(snap, "ig_reels_video_view_total_time")
        if view_ms is not None:
            total_watch_sec = round(view_ms / 1000.0, 1)
        interactions = _get_num(snap, "total_interactions")

        raw_skip = _get_num(snap, "reels_skip_rate")
        if raw_skip is not None:
            skip_rate = round(raw_skip, 4)

        reactions_or_likes = _get_num(snap, "likes")
        comments = _get_num(snap, "comments")
        shares = _get_num(snap, "shares")
        if comments is not None or shares is not None:
            comments_shares = (comments or 0.0) + (shares or 0.0)
        saves = _get_num(snap, "saved")

    plays_delta_1d: int | None = None
    if plays is not None and prev_plays is not None:
        plays_delta_1d = round(plays - prev_plays)

    avg_watch_pct: float | None = None
    if avg_watch_sec is not None and length_sec is not None and length_sec > 0:
        avg_watch_pct = round(avg_watch_sec / length_sec, 4)

    metrics = {
        "plays": _to_int(plays),
        "plays_incl_replays": _to_int(plays_incl_replays),
        "initial_plays": _to_int(initial_plays),
        "plays_delta_1d": plays_delta_1d,
        "viewers": _to_int(viewers),
        "reach": _to_int(reach),
        "avg_watch_sec": avg_watch_sec,
        "avg_watch_pct": avg_watch_pct,
        "total_watch_sec": total_watch_sec,
        "retention_3s": retention_3s,
        "retention_end": retention_end,
        "biggest_drop_sec": biggest_drop_sec,
        "skip_rate": skip_rate,
        "interactions": _to_int(interactions),
        "reactions_or_likes": _to_int(reactions_or_likes),
        "comments": _to_int(comments),
        "shares": _to_int(shares),
        "comments_shares": _to_int(comments_shares),
        "saves": _to_int(saves),
        "follows": _to_int(follows),
    }
    return metrics, notes


def _load_snapshots_for_date(
    conn: sqlite3.Connection, snap_date: str
) -> dict[tuple[str, str], dict[str, sqlite3.Row]]:
    rows = conn.execute(
        """
        SELECT platform, video_id, metric, value_num, value_json
        FROM metric_snapshots
        WHERE snapshot_date = ?
        """,
        (snap_date,),
    ).fetchall()
    out: dict[tuple[str, str], dict[str, sqlite3.Row]] = {}
    for r in rows:
        out.setdefault((str(r["platform"]), str(r["video_id"])), {})[str(r["metric"])] = r
    return out


def _load_latest_snapshots(
    conn: sqlite3.Connection,
) -> tuple[dict[tuple[str, str], str], dict[tuple[str, str], dict[str, sqlite3.Row]]]:
    """Return latest snapshot_date and metrics map for every (platform, video_id)."""
    latest_dates_rows = conn.execute(
        """
        SELECT platform, video_id, MAX(snapshot_date) AS latest_date
        FROM metric_snapshots
        GROUP BY platform, video_id
        """
    ).fetchall()
    latest_dates: dict[tuple[str, str], str] = {
        (str(r["platform"]), str(r["video_id"])): str(r["latest_date"])
        for r in latest_dates_rows
    }

    rows = conn.execute(
        """
        SELECT m.platform, m.video_id, m.snapshot_date, m.metric, m.value_num, m.value_json
        FROM metric_snapshots m
        INNER JOIN (
            SELECT platform, video_id, MAX(snapshot_date) AS latest_date
            FROM metric_snapshots
            GROUP BY platform, video_id
        ) latest
            ON m.platform = latest.platform
           AND m.video_id = latest.video_id
           AND m.snapshot_date = latest.latest_date
        """
    ).fetchall()
    snaps: dict[tuple[str, str], dict[str, sqlite3.Row]] = {}
    for r in rows:
        snaps.setdefault((str(r["platform"]), str(r["video_id"])), {})[str(r["metric"])] = r
    return latest_dates, snaps


def _fetch_videos(
    conn: sqlite3.Connection,
    *,
    platform: str = "all",
    published_since: date | None = None,
    published_until: date | None = None,
) -> list[sqlite3.Row]:
    has_mt = _has_media_type_column(conn)
    mt_expr = "media_type" if has_mt else "'reel' AS media_type"

    if platform == "all":
        rows = conn.execute(
            f"""
            SELECT platform, video_id, account_id, caption, permalink,
                   published_at, length_sec, {mt_expr}
            FROM videos
            ORDER BY published_at DESC, platform ASC, video_id ASC
            """
        ).fetchall()
    else:
        rows = conn.execute(
            f"""
            SELECT platform, video_id, account_id, caption, permalink,
                   published_at, length_sec, {mt_expr}
            FROM videos
            WHERE platform = ?
            ORDER BY published_at DESC, platform ASC, video_id ASC
            """,
            (platform,),
        ).fetchall()

    filtered: list[sqlite3.Row] = []
    for r in rows:
        _, pub_date = _pub_pacific(r["published_at"])
        if published_since is not None and (pub_date is None or pub_date < published_since):
            continue
        if published_until is not None and (pub_date is None or pub_date > published_until):
            continue
        filtered.append(r)
    return filtered


def _enforce_size_limit(payload: dict[str, Any]) -> dict[str, Any]:
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if len(encoded) > MAX_RESPONSE_BYTES:
        raise QueryError("Result exceeds 1 MB limit; narrow the date range or reduce limit.")
    return payload


def list_posts(
    db_path: str | Path,
    *,
    platform: str = "all",
    published_since: str | None = None,
    published_until: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """List posts ordered by published_at descending with latest summary metrics."""
    if platform not in VALID_PLATFORM_FILTERS:
        raise QueryError("Invalid platform: must be 'fb', 'ig', or 'all'.")
    if not isinstance(limit, int) or limit < 1 or limit > MAX_LIST_LIMIT:
        raise QueryError(f"Invalid limit: must be between 1 and {MAX_LIST_LIMIT}.")
    since_d = _parse_date_param(published_since, "published_since")
    until_d = _parse_date_param(published_until, "published_until")
    if since_d and until_d and since_d > until_d:
        raise QueryError("published_since must not be after published_until.")

    def _query(conn: sqlite3.Connection) -> dict[str, Any]:
        videos = _fetch_videos(
            conn, platform=platform, published_since=since_d, published_until=until_d
        )
        latest_dates, latest_snaps = _load_latest_snapshots(conn)
        today_pac = datetime.now(PACIFIC_TZ).date()

        items: list[dict[str, Any]] = []
        for v in videos[:limit]:
            plat = str(v["platform"])
            vid = str(v["video_id"])
            key = (plat, vid)
            pub_str, pub_d = _pub_pacific(v["published_at"])
            snap_date_str = latest_dates.get(key)
            ref_d = date.fromisoformat(snap_date_str) if snap_date_str else today_pac
            days_live = max(0, (ref_d - pub_d).days) if pub_d else None
            length_sec = float(v["length_sec"]) if v["length_sec"] is not None else None
            metrics, _ = _compute_metrics_dict(plat, length_sec, latest_snaps.get(key, {}))

            items.append(
                {
                    "id": vid,
                    "platform": plat,
                    "media_type": str(v["media_type"] or "reel"),
                    "caption": (str(v["caption"])[:100]) if v["caption"] else None,
                    "permalink": v["permalink"],
                    "published_at": pub_str,
                    "days_live": days_live,
                    "snapshot_date": snap_date_str,
                    "plays": metrics["plays"],
                    "viewers": metrics["viewers"],
                    "avg_watch_sec": metrics["avg_watch_sec"],
                }
            )
        return _enforce_size_limit({"count": len(items), "posts": items})

    return _run_with_retry(db_path, _query)


def get_post(
    db_path: str | Path,
    *,
    platform: str | None = None,
    post_id: str | None = None,
    permalink: str | None = None,
) -> dict[str, Any]:
    """Get a single post and all metrics from its latest snapshot."""
    if not post_id and not permalink:
        raise QueryError("Provide either post_id (with platform) or permalink.")
    if post_id and permalink:
        raise QueryError("Provide either post_id or permalink, not both.")
    if post_id:
        if platform not in VALID_PLATFORMS:
            raise QueryError("platform must be 'fb' or 'ig' when querying by post_id.")
    elif platform is not None and platform not in VALID_PLATFORMS:
        raise QueryError("Invalid platform: must be 'fb' or 'ig'.")

    def _query(conn: sqlite3.Connection) -> dict[str, Any]:
        has_mt = _has_media_type_column(conn)
        mt_expr = "media_type" if has_mt else "'reel' AS media_type"

        if post_id:
            row = conn.execute(
                f"""
                SELECT platform, video_id, account_id, caption, permalink,
                       published_at, length_sec, {mt_expr}
                FROM videos
                WHERE platform = ? AND video_id = ?
                LIMIT 1
                """,
                (platform, post_id.strip()),
            ).fetchone()
        else:
            norm = str(permalink).strip().rstrip("/")
            if platform:
                row = conn.execute(
                    f"""
                    SELECT platform, video_id, account_id, caption, permalink,
                           published_at, length_sec, {mt_expr}
                    FROM videos
                    WHERE platform = ? AND RTRIM(permalink, '/') = ?
                    LIMIT 1
                    """,
                    (platform, norm),
                ).fetchone()
            else:
                row = conn.execute(
                    f"""
                    SELECT platform, video_id, account_id, caption, permalink,
                           published_at, length_sec, {mt_expr}
                    FROM videos
                    WHERE RTRIM(permalink, '/') = ?
                    LIMIT 1
                    """,
                    (norm,),
                ).fetchone()

        if row is None:
            return {"found": False, "post": None}

        plat = str(row["platform"])
        vid = str(row["video_id"])
        latest_row = conn.execute(
            """
            SELECT MAX(snapshot_date) AS latest_date
            FROM metric_snapshots
            WHERE platform = ? AND video_id = ?
            """,
            (plat, vid),
        ).fetchone()
        snap_date = str(latest_row["latest_date"]) if latest_row and latest_row["latest_date"] else None

        snap: dict[str, sqlite3.Row] = {}
        prev_snap: dict[str, sqlite3.Row] = {}
        if snap_date:
            snap_rows = conn.execute(
                """
                SELECT metric, value_num, value_json
                FROM metric_snapshots
                WHERE platform = ? AND video_id = ? AND snapshot_date = ?
                """,
                (plat, vid, snap_date),
            ).fetchall()
            snap = {str(r["metric"]): r for r in snap_rows}

            prev_date = (date.fromisoformat(snap_date) - timedelta(days=1)).isoformat()
            prev_rows = conn.execute(
                """
                SELECT metric, value_num, value_json
                FROM metric_snapshots
                WHERE platform = ? AND video_id = ? AND snapshot_date = ?
                """,
                (plat, vid, prev_date),
            ).fetchall()
            prev_snap = {str(r["metric"]): r for r in prev_rows}

        pub_str, pub_d = _pub_pacific(row["published_at"])
        ref_d = date.fromisoformat(snap_date) if snap_date else datetime.now(PACIFIC_TZ).date()
        days_live = max(0, (ref_d - pub_d).days) if pub_d else None
        length_sec = float(row["length_sec"]) if row["length_sec"] is not None else None
        metrics, notes = _compute_metrics_dict(plat, length_sec, snap, prev_snap)

        post_data = {
            "id": vid,
            "platform": plat,
            "media_type": str(row["media_type"] or "reel"),
            "caption": (str(row["caption"])[:100]) if row["caption"] else None,
            "permalink": row["permalink"],
            "published_at": pub_str,
            "length_sec": length_sec,
            "days_live": days_live,
            "snapshot_date": snap_date,
            **metrics,
            "note": "; ".join(notes) if notes else None,
        }
        return _enforce_size_limit({"found": True, "post": post_data})

    return _run_with_retry(db_path, _query)


def get_post_history(
    db_path: str | Path,
    *,
    platform: str,
    post_id: str,
    since: str | None = None,
    until: str | None = None,
    metrics: list[str] | None = None,
) -> dict[str, Any]:
    """Return daily metric time series and daily plays delta for one post (max 400 days)."""
    if platform not in VALID_PLATFORMS:
        raise QueryError("Invalid platform: must be 'fb' or 'ig'.")
    if not post_id or not post_id.strip():
        raise QueryError("post_id is required.")

    since_d = _parse_date_param(since, "since")
    until_d = _parse_date_param(until, "until")
    if since_d and until_d:
        if since_d > until_d:
            raise QueryError("since must not be after until.")
        if (until_d - since_d).days > MAX_HISTORY_DAYS:
            raise QueryError(f"Date range cannot exceed {MAX_HISTORY_DAYS} days.")

    selected_metrics: list[str]
    if metrics is not None:
        invalid = [m for m in metrics if m not in METRIC_WHITELIST]
        if invalid:
            raise QueryError(f"Unsupported metric(s): {', '.join(invalid)}.")
        selected_metrics = list(dict.fromkeys(metrics))
    else:
        selected_metrics = list(METRIC_WHITELIST)

    def _query(conn: sqlite3.Connection) -> dict[str, Any]:
        video = conn.execute(
            """
            SELECT platform, video_id, caption, permalink, published_at, length_sec
            FROM videos
            WHERE platform = ? AND video_id = ?
            LIMIT 1
            """,
            (platform, post_id.strip()),
        ).fetchone()
        if video is None:
            return {"found": False, "post_id": post_id, "platform": platform, "history": []}

        # Determine effective date bounds (cap at MAX_HISTORY_DAYS)
        eff_until = until_d
        eff_since = since_d
        if eff_until is None:
            row_max = conn.execute(
                """
                SELECT MAX(snapshot_date) AS max_d
                FROM metric_snapshots
                WHERE platform = ? AND video_id = ?
                """,
                (platform, post_id.strip()),
            ).fetchone()
            if not row_max or not row_max["max_d"]:
                return {"found": True, "post_id": post_id, "platform": platform, "history": []}
            eff_until = date.fromisoformat(str(row_max["max_d"]))
        if eff_since is None:
            eff_since = eff_until - timedelta(days=MAX_HISTORY_DAYS)
        elif (eff_until - eff_since).days > MAX_HISTORY_DAYS:
            raise QueryError(f"Date range cannot exceed {MAX_HISTORY_DAYS} days.")

        # Fetch 1 day prior to eff_since so first day's plays_delta_1d can be computed
        query_since = (eff_since - timedelta(days=1)).isoformat()
        rows = conn.execute(
            """
            SELECT snapshot_date, metric, value_num, value_json
            FROM metric_snapshots
            WHERE platform = ? AND video_id = ?
              AND snapshot_date >= ? AND snapshot_date <= ?
            ORDER BY snapshot_date ASC
            """,
            (platform, post_id.strip(), query_since, eff_until.isoformat()),
        ).fetchall()

        by_date: dict[str, dict[str, sqlite3.Row]] = {}
        for r in rows:
            by_date.setdefault(str(r["snapshot_date"]), {})[str(r["metric"])] = r

        length_sec = float(video["length_sec"]) if video["length_sec"] is not None else None
        history: list[dict[str, Any]] = []
        for snap_date_str in sorted(by_date.keys()):
            d_obj = date.fromisoformat(snap_date_str)
            if d_obj < eff_since or d_obj > eff_until:
                continue
            prev_str = (d_obj - timedelta(days=1)).isoformat()
            full_metrics, _ = _compute_metrics_dict(
                platform, length_sec, by_date[snap_date_str], by_date.get(prev_str)
            )
            entry: dict[str, Any] = {"snapshot_date": snap_date_str}
            for m_name in selected_metrics:
                entry[m_name] = full_metrics[m_name]
            entry["plays_delta_1d"] = full_metrics["plays_delta_1d"]
            history.append(entry)

        return _enforce_size_limit(
            {
                "found": True,
                "platform": platform,
                "post_id": post_id.strip(),
                "since": eff_since.isoformat(),
                "until": eff_until.isoformat(),
                "count": len(history),
                "history": history,
            }
        )

    return _run_with_retry(db_path, _query)


def day_summary(
    db_path: str | Path,
    *,
    snapshot_date: str | None = None,
) -> dict[str, Any]:
    """Return one row per post for a given Pacific date (default: latest snapshot date)."""
    parsed_d = _parse_date_param(snapshot_date, "date")

    def _query(conn: sqlite3.Connection) -> dict[str, Any]:
        if parsed_d is not None:
            target_str = parsed_d.isoformat()
        else:
            row = conn.execute(
                "SELECT MAX(snapshot_date) AS latest_date FROM metric_snapshots"
            ).fetchone()
            if not row or not row["latest_date"]:
                return {
                    "date": None,
                    "post_count": 0,
                    "fb_count": 0,
                    "ig_count": 0,
                    "total_plays_delta_1d": None,
                    "posts": [],
                }
            target_str = str(row["latest_date"])

        target_d = date.fromisoformat(target_str)
        prev_str = (target_d - timedelta(days=1)).isoformat()

        videos = _fetch_videos(conn, platform="all")
        today_snaps = _load_snapshots_for_date(conn, target_str)
        prev_snaps = _load_snapshots_for_date(conn, prev_str)

        posts: list[dict[str, Any]] = []
        fb_count = 0
        ig_count = 0
        delta_sum = 0
        has_any_delta = False

        for v in videos:
            plat = str(v["platform"])
            vid = str(v["video_id"])
            key = (plat, vid)
            snap = today_snaps.get(key)
            if not snap:
                continue

            if plat == "fb":
                fb_count += 1
            elif plat == "ig":
                ig_count += 1

            pub_str, pub_d = _pub_pacific(v["published_at"])
            days_live = max(0, (target_d - pub_d).days) if pub_d else None
            length_sec = float(v["length_sec"]) if v["length_sec"] is not None else None
            metrics, notes = _compute_metrics_dict(plat, length_sec, snap, prev_snaps.get(key))
            if metrics["plays_delta_1d"] is not None:
                delta_sum += int(metrics["plays_delta_1d"])
                has_any_delta = True

            posts.append(
                {
                    "id": vid,
                    "platform": plat,
                    "media_type": str(v["media_type"] or "reel"),
                    "published_at": pub_str,
                    "caption": (str(v["caption"])[:100]) if v["caption"] else None,
                    "permalink": v["permalink"],
                    "days_live": days_live,
                    **metrics,
                    "note": "; ".join(notes) if notes else None,
                }
            )

        return _enforce_size_limit(
            {
                "date": target_str,
                "post_count": len(posts),
                "fb_count": fb_count,
                "ig_count": ig_count,
                "total_plays_delta_1d": delta_sum if has_any_delta else None,
                "posts": posts,
            }
        )

    return _run_with_retry(db_path, _query)


def top_posts(
    db_path: str | Path,
    *,
    metric: str,
    platform: str = "all",
    published_since: str | None = None,
    published_until: str | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    """Rank posts descending by the latest value of a whitelisted metric."""
    if metric not in TOP_METRIC_WHITELIST:
        raise QueryError(
            f"Invalid metric: must be one of {', '.join(TOP_METRIC_WHITELIST)}."
        )
    if platform not in VALID_PLATFORM_FILTERS:
        raise QueryError("Invalid platform: must be 'fb', 'ig', or 'all'.")
    if not isinstance(limit, int) or limit < 1 or limit > MAX_TOP_LIMIT:
        raise QueryError(f"Invalid limit: must be between 1 and {MAX_TOP_LIMIT}.")
    since_d = _parse_date_param(published_since, "published_since")
    until_d = _parse_date_param(published_until, "published_until")
    if since_d and until_d and since_d > until_d:
        raise QueryError("published_since must not be after published_until.")

    def _query(conn: sqlite3.Connection) -> dict[str, Any]:
        videos = _fetch_videos(
            conn, platform=platform, published_since=since_d, published_until=until_d
        )
        latest_dates, latest_snaps = _load_latest_snapshots(conn)

        # Load previous-day snapshots only if ranking by plays_delta_1d
        prev_snaps_by_date: dict[str, dict[tuple[str, str], dict[str, sqlite3.Row]]] = {}
        if metric == "plays_delta_1d":
            unique_prev = {
                (date.fromisoformat(d) - timedelta(days=1)).isoformat()
                for d in latest_dates.values()
            }
            for pd in unique_prev:
                prev_snaps_by_date[pd] = _load_snapshots_for_date(conn, pd)

        scored: list[dict[str, Any]] = []
        for v in videos:
            plat = str(v["platform"])
            vid = str(v["video_id"])
            key = (plat, vid)
            snap_date_str = latest_dates.get(key)
            if not snap_date_str:
                continue
            prev_snap = None
            if metric == "plays_delta_1d":
                pd = (date.fromisoformat(snap_date_str) - timedelta(days=1)).isoformat()
                prev_snap = prev_snaps_by_date.get(pd, {}).get(key)

            length_sec = float(v["length_sec"]) if v["length_sec"] is not None else None
            metrics, _ = _compute_metrics_dict(plat, length_sec, latest_snaps.get(key, {}), prev_snap)
            val = metrics[metric]
            if val is None:
                continue

            pub_str, _ = _pub_pacific(v["published_at"])
            scored.append(
                {
                    "id": vid,
                    "platform": plat,
                    "media_type": str(v["media_type"] or "reel"),
                    "caption": (str(v["caption"])[:100]) if v["caption"] else None,
                    "permalink": v["permalink"],
                    "published_at": pub_str,
                    "snapshot_date": snap_date_str,
                    "metric": metric,
                    "value": val,
                    "plays": metrics["plays"],
                    "viewers": metrics["viewers"],
                }
            )

        scored.sort(key=lambda item: float(item["value"]), reverse=True)
        top_items = scored[:limit]
        return _enforce_size_limit(
            {"metric": metric, "platform": platform, "count": len(top_items), "posts": top_items}
        )

    return _run_with_retry(db_path, _query)


def collection_status(
    db_path: str | Path,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Return latest collector run status, latest snapshot date per platform, and 26h staleness."""
    now_utc = now or datetime.now(timezone.utc)

    def _query(conn: sqlite3.Connection) -> dict[str, Any]:
        latest_run = conn.execute(
            """
            SELECT run_id, started_at, finished_at, status, videos_ok, videos_failed, error_summary
            FROM runs
            ORDER BY run_id DESC
            LIMIT 1
            """
        ).fetchone()

        last_success = conn.execute(
            """
            SELECT finished_at
            FROM runs
            WHERE status = 'success' AND finished_at IS NOT NULL
            ORDER BY run_id DESC
            LIMIT 1
            """
        ).fetchone()

        plat_rows = conn.execute(
            """
            SELECT platform, MAX(snapshot_date) AS latest_date
            FROM metric_snapshots
            GROUP BY platform
            """
        ).fetchall()
        latest_by_platform = {
            str(r["platform"]): str(r["latest_date"]) for r in plat_rows if r["latest_date"]
        }

        hours_since_success: float | None = None
        stale_over_26h = True
        if last_success and last_success["finished_at"]:
            last_dt = _parse_utc(str(last_success["finished_at"]))
            if last_dt is not None:
                hours_since_success = round((now_utc - last_dt).total_seconds() / 3600.0, 2)
                stale_over_26h = hours_since_success > 26.0

        run_info: dict[str, Any] | None = None
        if latest_run is not None:
            raw_err = latest_run["error_summary"]
            safe_err = redact_text(str(raw_err)) if raw_err else None
            run_info = {
                "started_at": latest_run["started_at"],
                "finished_at": latest_run["finished_at"],
                "status": latest_run["status"],
                "videos_ok": int(latest_run["videos_ok"]),
                "videos_failed": int(latest_run["videos_failed"]),
                "error_summary": safe_err,
            }

        return {
            "latest_run": run_info,
            "latest_snapshot_by_platform": {
                "fb": latest_by_platform.get("fb"),
                "ig": latest_by_platform.get("ig"),
            },
            "hours_since_last_success": hours_since_success,
            "stale_over_26h": stale_over_26h,
        }

    return _run_with_retry(db_path, _query)
