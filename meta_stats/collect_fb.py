"""Facebook Page Reels (and optional regular videos) collector."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from meta_stats.meta_client import (
    MetaAPIError,
    MetaClient,
    MetaPermissionError,
    MetaRateLimitError,
    MetaTokenError,
)
from meta_stats.store import Store

logger = logging.getLogger(__name__)

MAX_VIDEO_AGE_DAYS = 90

FB_REEL_STABLE_METRICS = (
    "blue_reels_play_count",
    "fb_reels_total_plays",
    "fb_reels_replay_count",
    "post_video_avg_time_watched",
    "post_video_view_time",
    "post_video_retention_graph",
    "post_video_likes_by_reaction_type",
    "post_video_social_actions",
    "post_video_followers",
)

# Unique viewers. Meta deprecated post_impressions_unique (the API now answers
# "(#100) The value must be a valid insights metric") and, for Page posts, names
# post_total_media_view_unique as its alternative:
# https://developers.facebook.com/documentation/pages-api/platforminsights/page/deprecated-metrics
# For Reels that table lists no replacement, and the video_insights reference does not
# list the alternative for Reels either. It is still asked for on its own, once and without
# retries, in case Meta starts to answer it: on any error (#100, or HTTP 500 as seen on
# real Pages) viewers stay blank and it is not asked again this run.
FB_REEL_VIEWERS_METRIC = "post_total_media_view_unique"
FB_DEPRECATED_VIEWERS_METRIC = "post_impressions_unique"

FB_REGULAR_VIDEO_METRICS = (
    "total_video_views",
    "total_video_avg_time_watched",
    "total_video_retention_graph",
    "total_video_complete_views",
)


@dataclass
class CollectResult:
    platform: str
    videos_found: int = 0
    videos_ok: int = 0
    videos_failed: int = 0
    rate_limited: bool = False
    video_notes: dict[str, list[str]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


def _parse_meta_time(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    elif len(text) >= 5 and text[-5] in ("+", "-") and text[-4:].isdigit():
        text = f"{text[:-2]}:{text[-2:]}"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _normalize_fb_permalink(permalink: str | None) -> str | None:
    if not permalink:
        return None
    if permalink.startswith(("http://", "https://")):
        return permalink
    return f"https://www.facebook.com/{permalink.lstrip('/')}"


def _extract_insight_value(entry: dict[str, Any]) -> Any:
    """Extract the scalar/dict value from a Graph API insights entry; empty -> None."""
    values = entry.get("values")
    if isinstance(values, list):
        if not values:
            return None
        val = values[0].get("value")
        if val is None or val == "" or val == {} or val == []:
            return None
        return val
    total_value = entry.get("total_value")
    if isinstance(total_value, dict):
        val = total_value.get("value")
        if val is None or val == "":
            return None
        return val
    return None


def _fetch_fb_insights(
    client: MetaClient,
    video_id: str,
    page_token: str,
    metrics: tuple[str, ...],
) -> tuple[dict[str, Any], list[str]]:
    """Fetch FB video_insights. Falls back to per-metric requests if batch fails."""
    results: dict[str, Any] = {m: None for m in metrics}
    notes: list[str] = []

    try:
        payload = client.get(
            f"{video_id}/video_insights",
            params={"metric": ",".join(metrics), "period": "lifetime"},
            access_token=page_token,
        )
        for item in payload.get("data") or []:
            name = item.get("name")
            if name in results:
                results[name] = _extract_insight_value(item)
        return results, notes
    except (MetaTokenError, MetaPermissionError, MetaRateLimitError):
        raise
    except MetaAPIError as exc:
        logger.warning(
            "FB batch insights failed for video %s (%s); falling back to per-metric requests",
            video_id,
            exc,
        )

    for metric in metrics:
        try:
            payload = client.get(
                f"{video_id}/video_insights",
                params={"metric": metric, "period": "lifetime"},
                access_token=page_token,
            )
            data = payload.get("data") or []
            if data:
                results[metric] = _extract_insight_value(data[0])
            else:
                results[metric] = None
        except (MetaTokenError, MetaPermissionError, MetaRateLimitError):
            raise
        except MetaAPIError as exc:
            logger.warning("FB metric %s failed for video %s: %s", metric, video_id, exc)
            results[metric] = None
            notes.append(f"{metric} error(code={exc.code})")

    return results, notes


def _fetch_fb_viewers(
    client: MetaClient,
    video_id: str,
    page_token: str,
) -> tuple[Any, bool]:
    """Fetch the optional unique-viewers metric. Returns (value, supported).

    Meta's video_insights reference does not list this metric for reels, and in
    practice Meta may answer it with an error (#100 or HTTP 500). It is optional, so
    it is asked once without retries; on any error other than a token, permission or
    rate-limit error, supported is False and the caller stops asking for this run.
    """
    try:
        payload = client.get(
            f"{video_id}/video_insights",
            params={"metric": FB_REEL_VIEWERS_METRIC, "period": "lifetime"},
            access_token=page_token,
            retry=False,
        )
    except (MetaTokenError, MetaPermissionError, MetaRateLimitError):
        raise
    except MetaAPIError as exc:
        logger.warning(
            "FB %s failed for video %s (%s); viewers stay blank and it is skipped for the rest of this run",
            FB_REEL_VIEWERS_METRIC,
            video_id,
            exc,
        )
        return None, False
    data = payload.get("data") or []
    return (_extract_insight_value(data[0]) if data else None), True


def collect_fb_reels(
    client: MetaClient,
    store: Store,
    *,
    page_id: str,
    page_token: str,
    snapshot_date: str,
    now: datetime | None = None,
    max_age_days: int = MAX_VIDEO_AGE_DAYS,
) -> CollectResult:
    """Collect Facebook Page Reels published within the last 90 days."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=max_age_days)
    result = CollectResult(platform="fb")

    # 1. List reels from /{page-id}/video_reels (with pagination)
    raw_reels: list[dict[str, Any]] = []
    next_path: str | None = f"{page_id}/video_reels"
    next_params: dict[str, Any] | None = {"limit": 50}

    while next_path:
        try:
            payload = client.get(next_path, params=next_params, access_token=page_token)
        except MetaRateLimitError as exc:
            logger.warning("FB reels listing stopped due to rate limit: %s", exc)
            result.rate_limited = True
            result.errors.append(str(exc))
            return result

        items = payload.get("data") or []
        raw_reels.extend(items)
        paging = payload.get("paging") or {}
        next_url = paging.get("next")
        if next_url and items:
            # Stop paging early if the oldest item on this page is older than cutoff
            last_updated = _parse_meta_time(items[-1].get("updated_time"))
            if last_updated and last_updated < cutoff:
                break
            next_path = next_url
            next_params = None
        else:
            break

    # 2. Enrich each reel and fetch insights
    viewers_metric_supported = True
    for reel in raw_reels:
        video_id = str(reel.get("id") or "").strip()
        if not video_id:
            continue

        # Fast-skip reels whose updated_time is already older than the 90-day cutoff
        updated_dt = _parse_meta_time(reel.get("updated_time"))
        if updated_dt and updated_dt < cutoff:
            continue

        try:
            detail = client.get(
                video_id,
                params={"fields": "created_time,length,permalink_url,description"},
                access_token=page_token,
            )
            published_dt = _parse_meta_time(
                detail.get("created_time") or reel.get("updated_time")
            )
            if published_dt and published_dt < cutoff:
                continue

            result.videos_found += 1
            published_iso = (
                published_dt.strftime("%Y-%m-%dT%H:%M:%SZ") if published_dt else None
            )
            description = detail.get("description") or reel.get("description") or ""
            length_val = detail.get("length")
            length_sec = float(length_val) if length_val is not None else None
            permalink = _normalize_fb_permalink(detail.get("permalink_url"))

            store.upsert_video(
                platform="fb",
                video_id=video_id,
                account_id=page_id,
                caption=description,
                permalink=permalink,
                published_at=published_iso,
                length_sec=length_sec,
            )

            metrics, notes = _fetch_fb_insights(
                client, video_id, page_token, FB_REEL_STABLE_METRICS
            )
            if viewers_metric_supported:
                viewers, viewers_supported = _fetch_fb_viewers(client, video_id, page_token)
                if viewers_supported:
                    metrics[FB_REEL_VIEWERS_METRIC] = viewers
                else:
                    viewers_metric_supported = False
            if not viewers_metric_supported:
                notes.append("FB viewers unavailable: Meta returns an error for this metric on reels")
            store.upsert_metrics_batch(
                platform="fb",
                video_id=video_id,
                snapshot_date=snapshot_date,
                metrics=metrics,
            )
            if notes:
                result.video_notes[video_id] = notes
            result.videos_ok += 1

        except (MetaTokenError, MetaPermissionError):
            raise
        except MetaRateLimitError as exc:
            logger.warning("FB collection stopped on video %s due to rate limit: %s", video_id, exc)
            result.rate_limited = True
            result.errors.append(str(exc))
            break
        except MetaAPIError as exc:
            logger.error("Failed collecting FB video %s: %s", video_id, exc)
            result.videos_failed += 1
            result.errors.append(f"fb:{video_id}: {exc}")

    return result
