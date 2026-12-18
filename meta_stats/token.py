"""Meta token inspection (debug_token), auto-refresh, and Page/IG resolution."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from meta_stats.config import Config, update_env_file
from meta_stats.meta_client import MetaAPIError, MetaClient

logger = logging.getLogger(__name__)

EXPIRY_ALERT_DAYS = 14
REFRESH_INTERVAL_DAYS = 30


@dataclass
class TokenStatus:
    is_valid: bool
    expires_at: int
    data_access_expires_at: int
    days_until_expiry: float | None
    days_until_data_access_expiry: float | None
    scopes: list[str]
    token_type: str
    alerts: list[str]


def _days_remaining(epoch_ts: int, now: datetime) -> float | None:
    if not epoch_ts or epoch_ts <= 0:
        return None
    expires_dt = datetime.fromtimestamp(epoch_ts, tz=timezone.utc)
    return (expires_dt - now).total_seconds() / 86400.0


def check_token(
    client: MetaClient,
    config: Config,
    now: datetime | None = None,
) -> TokenStatus:
    """Call GET /debug_token and evaluate validity & 14-day expiry threshold."""
    now = now or datetime.now(timezone.utc)
    app_access_token = f"{config.meta_app_id}|{config.meta_app_secret}"
    payload = client.get(
        "debug_token",
        params={"input_token": config.meta_token},
        access_token=app_access_token,
        include_proof=True,
    )
    data = payload.get("data", {})
    is_valid = bool(data.get("is_valid", False))
    expires_at = int(data.get("expires_at") or 0)
    data_access_expires_at = int(data.get("data_access_expires_at") or 0)
    scopes = list(data.get("scopes") or [])
    token_type = str(data.get("type") or "")

    days_exp = _days_remaining(expires_at, now)
    days_data_exp = _days_remaining(data_access_expires_at, now)

    alerts: list[str] = []
    if not is_valid:
        err_msg = (data.get("error") or {}).get("message", "unknown reason")
        alerts.append(f"Meta token is invalid (debug_token is_valid=false): {err_msg}")
    if days_exp is not None and days_exp < EXPIRY_ALERT_DAYS:
        alerts.append(
            f"Meta token expires in {days_exp:.1f} days (< {EXPIRY_ALERT_DAYS} days)"
        )
    if days_data_exp is not None and days_data_exp < EXPIRY_ALERT_DAYS:
        alerts.append(
            f"Meta data access expires in {days_data_exp:.1f} days (< {EXPIRY_ALERT_DAYS} days)"
        )

    return TokenStatus(
        is_valid=is_valid,
        expires_at=expires_at,
        data_access_expires_at=data_access_expires_at,
        days_until_expiry=days_exp,
        days_until_data_access_expiry=days_data_exp,
        scopes=scopes,
        token_type=token_type,
        alerts=alerts,
    )


def _parse_iso_dt(value: str) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def should_refresh_token(
    config: Config,
    token_status: TokenStatus | None = None,
    now: datetime | None = None,
) -> bool:
    """Return True if the token should be refreshed.

    - Non-expiring system user token (expires_at == 0): never refresh.
    - If META_TOKEN_REFRESHED_AT is set: refresh once age >= 30 days.
    - If META_TOKEN_REFRESHED_AT is empty/unparseable:
      use debug_token's days_until_expiry <= 30 when available, otherwise treat as due.
    """
    if token_status is not None and token_status.expires_at == 0:
        return False

    refreshed_dt = _parse_iso_dt(config.meta_token_refreshed_at)
    if refreshed_dt is None:
        if token_status is not None and token_status.days_until_expiry is not None:
            return token_status.days_until_expiry <= REFRESH_INTERVAL_DAYS
        return True

    now = now or datetime.now(timezone.utc)
    age_days = (now - refreshed_dt).total_seconds() / 86400.0
    return age_days >= REFRESH_INTERVAL_DAYS


def refresh_token(
    client: MetaClient,
    config: Config,
    now: datetime | None = None,
) -> str:
    """Exchange current token for a fresh 60-day token and write back to config.env."""
    now = now or datetime.now(timezone.utc)
    payload = client.get(
        "oauth/access_token",
        params={
            "grant_type": "fb_exchange_token",
            "client_id": config.meta_app_id,
            "client_secret": config.meta_app_secret,
            "fb_exchange_token": config.meta_token,
            "set_token_expires_in_60_days": "true",
        },
        access_token="",
        include_proof=False,
    )
    new_token = str(payload.get("access_token") or "").strip()
    if not new_token:
        raise MetaAPIError("Token refresh succeeded without returning access_token")

    refreshed_at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    config.meta_token = new_token
    config.meta_token_refreshed_at = refreshed_at
    client.default_token = new_token

    if config.config_path is not None:
        update_env_file(
            config.config_path,
            {
                "META_TOKEN": new_token,
                "META_TOKEN_REFRESHED_AT": refreshed_at,
            },
        )
        logger.info("Refreshed Meta token and updated %s", config.config_path)
    else:
        logger.info("Refreshed Meta token in memory (no config_path set)")

    return new_token


def resolve_page_and_ig(
    client: MetaClient,
    config: Config,
) -> tuple[str, str | None]:
    """Fetch Page access token and linked IG Business Account ID via Plan A."""
    payload: dict[str, Any] = client.get(
        config.fb_page_id,
        params={"fields": "access_token,instagram_business_account"},
        access_token=config.meta_token,
    )
    page_token = str(payload.get("access_token") or "").strip() or config.meta_token
    ig_block = payload.get("instagram_business_account") or {}
    ig_user_id = config.ig_user_id or str(ig_block.get("id") or "").strip() or None
    return page_token, ig_user_id
