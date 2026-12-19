"""Configuration loading, validation, and atomic env-file updates."""

from __future__ import annotations

import os
import stat
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_CONFIG_PATH = Path("/etc/meta-stats/config.env")
DEFAULT_DB_PATH = Path("/var/lib/meta-stats/stats.db")
DEFAULT_REPORTS_DIR = Path("/var/lib/meta-stats/reports")
DEFAULT_LOG_FILE = Path("/var/log/meta-stats/run.log")
# User data, kept next to config.env (not in the repo). Override with UTM_MAP_PATH.
DEFAULT_UTM_MAP_PATH = Path("/etc/meta-stats/utm_map.csv")

REQUIRED_FOR_ONCE = (
    "META_APP_ID",
    "META_APP_SECRET",
    "META_TOKEN",
    "FB_PAGE_ID",
)

UMAMI_KEYS = ("UMAMI_URL", "UMAMI_API_KEY", "UMAMI_WEBSITE_IDS")
SMTP_REQUIRED_KEYS = ("SMTP_HOST", "MAIL_FROM", "MAIL_TO")
SMTP_ANY_KEYS = ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "MAIL_FROM", "MAIL_TO")

REQUIRED_FOR_CHECK_TOKEN = (
    "META_APP_ID",
    "META_APP_SECRET",
    "META_TOKEN",
)


class ConfigError(ValueError):
    """Raised when configuration is missing or invalid."""


@dataclass
class Config:
    meta_app_id: str = ""
    meta_app_secret: str = ""
    meta_token: str = ""
    meta_token_refreshed_at: str = ""
    fb_page_id: str = ""
    ig_user_id: str = ""
    umami_url: str = ""
    umami_api_key: str = ""
    umami_website_ids: list[str] = field(default_factory=list)
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    mail_from: str = ""
    mail_to: str = ""
    report_email: bool = False
    umami_enabled: bool = False
    smtp_enabled: bool = False
    utm_map_path: Path = DEFAULT_UTM_MAP_PATH
    config_path: Path | None = None

    def secret_values(self) -> list[str]:
        """Return non-empty secret strings that must never appear in logs or emails."""
        return [
            val
            for val in (
                self.meta_app_secret,
                self.meta_token,
                self.umami_api_key,
                self.smtp_password,
            )
            if val
        ]


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse a simple KEY=VALUE env file (supports # comments and optional quotes)."""
    if not path.exists():
        raise ConfigError(f"Configuration file not found: {path}")

    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        values[key] = val
    return values


def load_config(
    config_path: str | Path | None = None,
    required_keys: Iterable[str] = REQUIRED_FOR_ONCE,
) -> Config:
    """Load and validate configuration from an env file."""
    path = Path(config_path) if config_path else Path(
        os.environ.get("META_STATS_CONFIG", str(DEFAULT_CONFIG_PATH))
    )
    raw = parse_env_file(path)

    missing = [key for key in required_keys if not raw.get(key, "").strip()]
    if missing:
        raise ConfigError(
            f"Missing required configuration keys in {path}: {', '.join(missing)}"
        )

    # Umami is optional: either all 3 keys are set, or all 3 are empty.
    umami_present = [key for key in UMAMI_KEYS if raw.get(key, "").strip()]
    if 0 < len(umami_present) < len(UMAMI_KEYS):
        umami_missing = [key for key in UMAMI_KEYS if key not in umami_present]
        raise ConfigError(
            f"Incomplete Umami configuration in {path}; missing: {', '.join(umami_missing)}"
        )
    umami_enabled = len(umami_present) == len(UMAMI_KEYS)

    # SMTP is optional: if any SMTP/MAIL key is set, require SMTP_HOST, MAIL_FROM, MAIL_TO.
    smtp_present = [key for key in SMTP_ANY_KEYS if raw.get(key, "").strip()]
    if smtp_present:
        smtp_missing = [key for key in SMTP_REQUIRED_KEYS if not raw.get(key, "").strip()]
        if smtp_missing:
            raise ConfigError(
                f"Incomplete SMTP configuration in {path}; missing: {', '.join(smtp_missing)}"
            )
    smtp_enabled = bool(smtp_present)

    smtp_port_str = raw.get("SMTP_PORT", "").strip()
    smtp_port = 587
    if smtp_port_str:
        try:
            smtp_port = int(smtp_port_str)
        except ValueError as exc:
            raise ConfigError(f"Invalid SMTP_PORT value: {smtp_port_str!r}") from exc

    report_email_raw = raw.get("REPORT_EMAIL", "off").strip().lower()
    if report_email_raw not in ("on", "off", ""):
        raise ConfigError(
            f"Invalid REPORT_EMAIL value: {report_email_raw!r} (expected 'on' or 'off')"
        )

    website_ids = [
        item.strip()
        for item in raw.get("UMAMI_WEBSITE_IDS", "").split(",")
        if item.strip()
    ]

    return Config(
        meta_app_id=raw.get("META_APP_ID", "").strip(),
        meta_app_secret=raw.get("META_APP_SECRET", "").strip(),
        meta_token=raw.get("META_TOKEN", "").strip(),
        meta_token_refreshed_at=raw.get("META_TOKEN_REFRESHED_AT", "").strip(),
        fb_page_id=raw.get("FB_PAGE_ID", "").strip(),
        ig_user_id=raw.get("IG_USER_ID", "").strip(),
        umami_url=raw.get("UMAMI_URL", "").strip().rstrip("/"),
        umami_api_key=raw.get("UMAMI_API_KEY", "").strip(),
        umami_website_ids=website_ids,
        smtp_host=raw.get("SMTP_HOST", "").strip(),
        smtp_port=smtp_port,
        smtp_user=raw.get("SMTP_USER", "").strip(),
        smtp_password=raw.get("SMTP_PASSWORD", "").strip(),
        mail_from=raw.get("MAIL_FROM", "").strip(),
        mail_to=raw.get("MAIL_TO", "").strip(),
        report_email=(smtp_enabled and report_email_raw == "on"),
        umami_enabled=umami_enabled,
        smtp_enabled=smtp_enabled,
        utm_map_path=Path(raw.get("UTM_MAP_PATH", "").strip() or DEFAULT_UTM_MAP_PATH),
        config_path=path,
    )


def update_env_file(path: Path, updates: dict[str, str]) -> None:
    """Update specific KEY=VALUE pairs in an env file atomically, preserving mode 600."""
    existing_lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    original_mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600

    remaining = dict(updates)
    new_lines: list[str] = []
    for line in existing_lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in remaining:
                new_lines.append(f"{key}={remaining.pop(key)}")
                continue
        new_lines.append(line)

    for key, value in remaining.items():
        new_lines.append(f"{key}={value}")

    content = "\n".join(new_lines) + "\n"

    fd, tmp_name = tempfile.mkstemp(prefix=".config.env.", dir=str(path.parent))
    try:
        os.fchmod(fd, original_mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
