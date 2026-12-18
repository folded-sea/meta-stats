"""Tests for config validation, config.env.example hygiene, and token check/refresh."""

from __future__ import annotations

import os
import re
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from meta_stats.config import ConfigError, load_config, parse_env_file
from meta_stats.meta_client import MetaClient
from meta_stats.token import check_token, refresh_token, should_refresh_token

REPO_ROOT = Path(__file__).resolve().parent.parent


class StubMetaClient(MetaClient):
    def __init__(self, response: dict[str, Any]) -> None:
        super().__init__(app_secret="app_sec", default_token="old_tok", request_interval=0.0)
        self._response = response
        self.last_call: tuple[str, dict[str, Any]] | None = None

    def get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        access_token: str | None = None,
        include_proof: bool = True,
    ) -> dict[str, Any]:
        self.last_call = (path, dict(params or {}))
        return self._response


def test_config_env_example_has_empty_values_and_no_emails() -> None:
    example_path = REPO_ROOT / "config.env.example"
    parsed = parse_env_file(example_path)
    assert len(parsed) >= 15
    for key, val in parsed.items():
        assert val == "", f"config.env.example key {key} must have an empty value"

    raw_text = example_path.read_text(encoding="utf-8")
    assert re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", raw_text) is None


def test_missing_config_keys_raises_clear_error(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.env"
    cfg_file.write_text("META_APP_ID=123\nMETA_TOKEN=abc\n", encoding="utf-8")

    with pytest.raises(ConfigError) as exc_info:
        load_config(cfg_file)
    msg = str(exc_info.value)
    assert "META_APP_SECRET" in msg
    assert "FB_PAGE_ID" in msg
    assert "MAIL_TO" in msg


def test_check_token_alerts_on_invalid_and_expiring_soon() -> None:
    now = datetime(2026, 12, 17, 0, 0, tzinfo=timezone.utc)
    exp_in_5_days = int((now + timedelta(days=5)).timestamp())
    client = StubMetaClient(
        {
            "data": {
                "is_valid": False,
                "expires_at": exp_in_5_days,
                "data_access_expires_at": exp_in_5_days,
                "scopes": ["read_insights"],
                "type": "SYSTEM_USER",
                "error": {"message": "Session expired"},
            }
        }
    )
    cfg = load_config_minimal()
    status = check_token(client, cfg, now=now)
    assert status.is_valid is False
    assert len(status.alerts) == 3  # invalid + token <14d + data_access <14d


def test_refresh_token_updates_env_file_preserving_mode_600(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.env"
    cfg_file.write_text(
        "\n".join(
            [
                "META_APP_ID=app1",
                "META_APP_SECRET=sec1",
                "META_TOKEN=old_tok_val",
                "META_TOKEN_REFRESHED_AT=2026-11-01T00:00:00Z",
                "FB_PAGE_ID=page1",
                "UMAMI_URL=https://umami.example.invalid",
                "UMAMI_API_KEY=key1",
                "UMAMI_WEBSITE_IDS=w1",
                "SMTP_HOST=smtp.example.invalid",
                "SMTP_PORT=587",
                "SMTP_USER=user1",
                "SMTP_PASSWORD=pass1",
                "MAIL_FROM=from@example.invalid",
                "MAIL_TO=to@example.invalid",
                "REPORT_EMAIL=on",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    os.chmod(cfg_file, 0o600)

    cfg = load_config(cfg_file)
    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
    assert should_refresh_token(cfg, now=now) is True

    client = StubMetaClient({"access_token": "new_refreshed_tok_val", "expires_in": 5184000})
    new_tok = refresh_token(client, cfg, now=now)
    assert new_tok == "new_refreshed_tok_val"

    mode = stat.S_IMODE(cfg_file.stat().st_mode)
    assert mode == 0o600

    reloaded = parse_env_file(cfg_file)
    assert reloaded["META_TOKEN"] == "new_refreshed_tok_val"
    assert reloaded["META_TOKEN_REFRESHED_AT"] == "2026-12-17T12:00:00Z"


def test_should_refresh_when_refreshed_at_empty() -> None:
    from meta_stats.token import TokenStatus

    cfg = load_config_minimal()
    cfg.meta_token_refreshed_at = ""

    # No token_status -> treat empty META_TOKEN_REFRESHED_AT as due
    assert should_refresh_token(cfg) is True

    # Expiring in 20 days (<= 30) -> due
    status_soon = TokenStatus(
        is_valid=True,
        expires_at=1800000000,
        data_access_expires_at=0,
        days_until_expiry=20.0,
        days_until_data_access_expiry=None,
        scopes=[],
        token_type="SYSTEM_USER",
        alerts=[],
    )
    assert should_refresh_token(cfg, token_status=status_soon) is True

    # Expiring in 50 days (> 30) -> not yet due
    status_fresh = TokenStatus(
        is_valid=True,
        expires_at=1800000000,
        data_access_expires_at=0,
        days_until_expiry=50.0,
        days_until_data_access_expiry=None,
        scopes=[],
        token_type="SYSTEM_USER",
        alerts=[],
    )
    assert should_refresh_token(cfg, token_status=status_fresh) is False

    # Non-expiring token (expires_at == 0) -> never refresh
    status_never = TokenStatus(
        is_valid=True,
        expires_at=0,
        data_access_expires_at=0,
        days_until_expiry=None,
        days_until_data_access_expiry=None,
        scopes=[],
        token_type="SYSTEM_USER",
        alerts=[],
    )
    assert should_refresh_token(cfg, token_status=status_never) is False


def load_config_minimal() -> Any:
    from meta_stats.config import Config

    return Config(
        meta_app_id="app1",
        meta_app_secret="sec1",
        meta_token="tok1",
    )
