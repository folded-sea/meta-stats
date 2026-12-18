"""Umami analytics collector (daily utm_content breakdown)."""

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


def _pacific_day_utc_bounds(day: date) -> tuple[str, str]:
    """Return ISO-8601 UTC start/end timestamps for a calendar day in Pacific Time."""
    start_local = datetime.combine(day, time.min, tzinfo=PACIFIC_TZ)
    end_local = datetime.combine(day, time(23, 59, 59, 999000), tzinfo=PACIFIC_TZ)
    start_utc = start_local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    end_utc = end_local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.999Z")
    return start_utc, end_utc


def fetch_umami_breakdown(
    *,
    umami_url: str,
    api_key: str,
    website_id: str,
    day: date,
    session: requests.Session | None = None,
    timeout: float = 30.0,
) -> list[dict[str, Any]]:
    """Call POST /api/reports/breakdown for utmContent on a single Pacific calendar day."""
    sess = session or requests.Session()
    start_utc, end_utc = _pacific_day_utc_bounds(day)
    url = f"{umami_url.rstrip('/')}/api/reports/breakdown"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    payload = {
        "websiteId": website_id,
        "dateRange": {
            "startDate": start_utc,
            "endDate": end_utc,
        },
        "parameters": {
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
    """Collect daily utm_content stats for all configured Umami websites."""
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
                day=day,
                session=session,
            )
            for item in entries:
                utm_content = str(
                    item.get("utmContent")
                    or item.get("utm_content")
                    or item.get("x")
                    or ""
                ).strip()
                if not utm_content:
                    continue

                visitors = item.get("visitors")
                visits = item.get("visits")
                views = item.get("views")
                store.upsert_umami_daily(
                    website_id=website_id,
                    date=day_str,
                    utm_content=utm_content,
                    visitors=int(visitors) if visitors is not None else None,
                    visits=int(visits) if visits is not None else None,
                    views=int(views) if views is not None else None,
                )
                rows_saved += 1

    return rows_saved
