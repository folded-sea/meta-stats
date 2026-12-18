"""Umami analytics collector (daily and cumulative-range utm_content breakdown)."""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import requests

from meta_stats.store import Store

logger = logging.getLogger(__name__)

PACIFIC_TZ = ZoneInfo("America/Los_Angeles")


class UmamiError(Exception):
    """Raised when Umami API requests fail."""


def _pacific_range_utc_bounds(start_day: date, end_day: date) -> tuple[str, str]:
    """Return ISO-8601 UTC start/end timestamps for an inclusive Pacific date range."""
    start_local = datetime.combine(start_day, time.min, tzinfo=PACIFIC_TZ)
    end_local = datetime.combine(end_day, time(23, 59, 59, 999000), tzinfo=PACIFIC_TZ)
    start_utc = start_local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    end_utc = end_local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.999Z")
    return start_utc, end_utc


def fetch_umami_breakdown(
    *,
    umami_url: str,
    api_key: str,
    website_id: str,
    start_day: date,
    end_day: date | None = None,
    session: requests.Session | None = None,
    timeout: float = 30.0,
) -> list[dict[str, Any]]:
    """Call POST /api/reports/breakdown with startDate/endDate inside parameters."""
    sess = session or requests.Session()
    effective_end = end_day or start_day
    start_utc, end_utc = _pacific_range_utc_bounds(start_day, effective_end)
    url = f"{umami_url.rstrip('/')}/api/reports/breakdown"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    payload = {
        "websiteId": website_id,
        "type": "breakdown",
        "filters": {},
        "parameters": {
            "startDate": start_utc,
            "endDate": end_utc,
            "fields": ["utmContent"],
        },
    }

    try:
        response = sess.post(url, json=payload, headers=headers, timeout=timeout)
    except requests.RequestException as exc:
        raise UmamiError(f"Umami request error for website {website_id}: {exc}") from exc

    if response.status_code >= 400:
        raise UmamiError(
            f"Umami HTTP {response.status_code} for website {website_id}: {response.text[:200]}"
        )

    try:
        data = response.json()
    except ValueError as exc:
        raise UmamiError(f"Umami non-JSON response for website {website_id}") from exc

    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("data"), list):
        return data["data"]
    return []


def _extract_utm_row(item: dict[str, Any]) -> tuple[str, int | None, int | None, int | None] | None:
    utm_content = str(
        item.get("utmContent")
        or item.get("utm_content")
        or item.get("x")
        or ""
    ).strip()
    if not utm_content:
        return None
    visitors = item.get("visitors")
    visits = item.get("visits")
    views = item.get("views")
    return (
        utm_content,
        int(visitors) if visitors is not None else None,
        int(visits) if visits is not None else None,
        int(views) if views is not None else None,
    )


def collect_umami_daily(
    store: Store,
    *,
    umami_url: str,
    api_key: str,
    website_ids: list[str],
    snapshot_date: str,
    include_yesterday: bool = True,
    session: requests.Session | None = None,
) -> int:
    """Collect daily utm_content snapshots for all configured Umami websites."""
    target_day = date.fromisoformat(snapshot_date)
    days = [target_day - timedelta(days=1), target_day] if include_yesterday else [target_day]

    rows_saved = 0
    for website_id in website_ids:
        for day in days:
            day_str = day.isoformat()
            entries = fetch_umami_breakdown(
                umami_url=umami_url,
                api_key=api_key,
                website_id=website_id,
                start_day=day,
                end_day=day,
                session=session,
            )
            for item in entries:
                parsed = _extract_utm_row(item)
                if parsed is None:
                    continue
                utm_content, visitors, visits, views = parsed
                store.upsert_umami_daily(
                    website_id=website_id,
                    date=day_str,
                    utm_content=utm_content,
                    visitors=visitors,
                    visits=visits,
                    views=views,
                )
                rows_saved += 1

    return rows_saved


def collect_umami_cumulative(
    store: Store,
    *,
    umami_url: str,
    api_key: str,
    website_ids: list[str],
    start_dates: set[str],
    snapshot_date: str,
    session: requests.Session | None = None,
) -> int:
    """Query exact deduplicated breakdown over [start_date -> snapshot_date] per website."""
    end_day = date.fromisoformat(snapshot_date)
    rows_saved = 0

    for start_str in sorted(start_dates):
        start_day = date.fromisoformat(start_str)
        if start_day > end_day:
            start_day = end_day
        for website_id in website_ids:
            entries = fetch_umami_breakdown(
                umami_url=umami_url,
                api_key=api_key,
                website_id=website_id,
                start_day=start_day,
                end_day=end_day,
                session=session,
            )
            for item in entries:
                parsed = _extract_utm_row(item)
                if parsed is None:
                    continue
                utm_content, visitors, visits, views = parsed
                store.upsert_umami_range(
                    website_id=website_id,
                    start_date=start_day.isoformat(),
                    end_date=snapshot_date,
                    utm_content=utm_content,
                    visitors=visitors,
                    visits=visits,
                    views=views,
                )
                rows_saved += 1

    return rows_saved
