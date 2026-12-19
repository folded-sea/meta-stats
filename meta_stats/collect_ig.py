"""Instagram Reels collector via Meta Graph API v27.0."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from meta_stats.collect_fb import CollectResult, _extract_insight_value, _parse_meta_time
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

IG_REEL_STABLE_METRICS = (
    "views",
    "reach",
    "likes",
    "comments",
    "saved",
    "shares",
    "total_interactions",
    "ig_reels_avg_watch_time",
    "ig_reels_video_view_total_time",
    "reels_skip_rate",
)

IG_REEL_RISKY_METRICS = (
    "viewers",
    "reposts",
)

# Only for media shared to Facebook. Meta's IG Media Insights reference says both
# metrics "throw if the media is not shared to Facebook":
# https://developers.facebook.com/documentation/instagram-platform/reference/instagram-media/insights
# Whether a reel is shared is per reel, so they are asked together in one request per
# reel (not skipped for the whole run); Meta answers subcode 2207086 when it is not.
IG_REEL_FACEBOOK_METRICS = (
    "facebook_views",
    "crossposted_views",
)
IG_NOT_SHARED_TO_FACEBOOK_SUBCODE = 2207086


def _fetch_ig_insights(
    client: MetaClient,
    media_id: str,
    access_token: str,
) -> tuple[dict[str, Any], list[str]]:
    """Fetch IG Reel insights: stable metrics in one batch, risky metrics individually."""
    all_metrics = IG_REEL_STABLE_METRICS + IG_REEL_RISKY_METRICS + IG_REEL_FACEBOOK_METRICS
    results: dict[str, Any] = {m: None for m in all_metrics}
    notes: list[str] = []

    # 1. Stable metrics batch (with per-metric fallback on non-fatal API error)
    try:
        payload = client.get(
            f"{media_id}/insights",
            params={"metric": ",".join(IG_REEL_STABLE_METRICS)},
            access_token=access_token,
        )
        for item in payload.get("data") or []:
            name = item.get("name")
            if name in results:
                results[name] = _extract_insight_value(item)
    except (MetaTokenError, MetaPermissionError, MetaRateLimitError):
        raise
    except MetaAPIError as exc:
        logger.warning(
            "IG stable batch failed for media %s (%s); falling back to per-metric requests",
            media_id,
            exc,
        )
        for metric in IG_REEL_STABLE_METRICS:
            try:
                payload = client.get(
                    f"{media_id}/insights",
                    params={"metric": metric},
                    access_token=access_token,
                )
                data = payload.get("data") or []
                results[metric] = _extract_insight_value(data[0]) if data else None
            except (MetaTokenError, MetaPermissionError, MetaRateLimitError):
                raise
            except MetaAPIError as metric_exc:
                logger.warning(
                    "IG metric %s failed for media %s: %s", metric, media_id, metric_exc
                )
                results[metric] = None
                notes.append(f"{metric} error(code={metric_exc.code})")

    # 2. Risky metrics requested individually so an error never affects other fields
    for metric in IG_REEL_RISKY_METRICS:
        try:
            payload = client.get(
                f"{media_id}/insights",
                params={"metric": metric},
                access_token=access_token,
            )
            data = payload.get("data") or []
            results[metric] = _extract_insight_value(data[0]) if data else None
        except (MetaTokenError, MetaPermissionError, MetaRateLimitError):
            raise
        except MetaAPIError as exc:
            logger.info("IG optional metric %s unavailable for media %s: %s", metric, media_id, exc)
            results[metric] = None
            notes.append(f"{metric} unavailable")

    # 3. Facebook-side views: one request for both; blank when the reel is not shared to Facebook
    try:
        payload = client.get(
            f"{media_id}/insights",
            params={"metric": ",".join(IG_REEL_FACEBOOK_METRICS)},
            access_token=access_token,
        )
        for item in payload.get("data") or []:
            name = item.get("name")
            if name in results:
                results[name] = _extract_insight_value(item)
    except (MetaTokenError, MetaPermissionError, MetaRateLimitError):
        raise
    except MetaAPIError as exc:
        if exc.subcode == IG_NOT_SHARED_TO_FACEBOOK_SUBCODE:
            logger.debug("IG media %s is not shared to Facebook; facebook_views/crossposted_views blank", media_id)
            notes.append("not shared to Facebook: facebook_views/crossposted_views blank")
        else:
            logger.info("IG Facebook-side views unavailable for media %s: %s", media_id, exc)
            notes.append("facebook_views/crossposted_views unavailable")

    return results, notes


def collect_ig_reels(
    client: MetaClient,
    store: Store,
    *,
    ig_user_id: str,
    access_token: str,
    snapshot_date: str,
    now: datetime | None = None,
    max_age_days: int = MAX_VIDEO_AGE_DAYS,
) -> CollectResult:
    """Collect Instagram Reels published within the last 90 days."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=max_age_days)
    result = CollectResult(platform="ig")

    raw_media: list[dict[str, Any]] = []
    next_path: str | None = f"{ig_user_id}/media"
    next_params: dict[str, Any] | None = {
        "fields": "id,caption,media_product_type,timestamp,permalink",
        "limit": 50,
    }

    while next_path:
        try:
            payload = client.get(next_path, params=next_params, access_token=access_token)
        except MetaRateLimitError as exc:
            logger.warning("IG media listing stopped due to rate limit: %s", exc)
            result.rate_limited = True
            result.errors.append(str(exc))
            return result

        items = payload.get("data") or []
        raw_media.extend(items)
        paging = payload.get("paging") or {}
        next_url = paging.get("next")
        if next_url and items:
            last_ts = _parse_meta_time(items[-1].get("timestamp"))
            if last_ts and last_ts < cutoff:
                break
            next_path = next_url
            next_params = None
        else:
            break

    for item in raw_media:
        if item.get("media_product_type") != "REELS":
            continue

        media_id = str(item.get("id") or "").strip()
        if not media_id:
            continue

        published_dt = _parse_meta_time(item.get("timestamp"))
        if published_dt and published_dt < cutoff:
            continue

        result.videos_found += 1
        published_iso = published_dt.strftime("%Y-%m-%dT%H:%M:%SZ") if published_dt else None

        try:
            store.upsert_video(
                platform="ig",
                video_id=media_id,
                account_id=ig_user_id,
                caption=item.get("caption"),
                permalink=item.get("permalink"),
                published_at=published_iso,
                length_sec=None,
            )

            metrics, notes = _fetch_ig_insights(client, media_id, access_token)
            store.upsert_metrics_batch(
                platform="ig",
                video_id=media_id,
                snapshot_date=snapshot_date,
                metrics=metrics,
            )
            if notes:
                result.video_notes[media_id] = notes
            result.videos_ok += 1

        except (MetaTokenError, MetaPermissionError):
            raise
        except MetaRateLimitError as exc:
            logger.warning("IG collection stopped on media %s due to rate limit: %s", media_id, exc)
            result.rate_limited = True
            result.errors.append(str(exc))
            break
        except MetaAPIError as exc:
            logger.error("Failed collecting IG media %s: %s", media_id, exc)
            result.videos_failed += 1
            result.errors.append(f"ig:{media_id}: {exc}")

    return result
