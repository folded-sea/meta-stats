"""MCP server wiring: 6 read-only tools, OAuth 2.0 + DCR, rate limiting, and audit logging."""

from __future__ import annotations

import ipaddress
import logging
import os
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from mcp.server.auth.settings import (
    AuthSettings,
    ClientRegistrationOptions,
    RevocationOptions,
)
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import AnyHttpUrl
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from meta_stats.config import ConfigError, parse_env_file
from meta_stats.mcp import queries
from meta_stats.mcp.auth import (
    STATS_READ_SCOPE,
    SingleUserOAuthProvider,
    sha256_hex,
)
from meta_stats.mcp.login import make_login_handler

logger = logging.getLogger("meta_stats.mcp")

DEFAULT_MCP_CONFIG_PATH = Path("/etc/meta-stats-mcp/config.env")
DEFAULT_MCP_STATS_DB = Path("/var/lib/meta-stats/stats.db")
DEFAULT_MCP_AUTH_DB = Path("/var/lib/meta-stats-mcp/auth.db")
DEFAULT_MCP_LOG_FILE = Path("/var/log/meta-stats-mcp/server.log")

MCP_RATE_LIMIT_PER_MIN = 60

READ_ONLY_ANNOTATION = ToolAnnotations(read_only_hint=True)


@dataclass
class MCPConfig:
    domain: str
    password_hash: str
    totp_secret: str = ""
    stats_db_path: Path = DEFAULT_MCP_STATS_DB
    auth_db_path: Path = DEFAULT_MCP_AUTH_DB
    host: str = "127.0.0.1"
    port: int = 8787
    log_file: Path | None = DEFAULT_MCP_LOG_FILE
    allow_localhost_callback: bool = False
    extra_allowed_hosts: tuple[str, ...] = ()
    # Reverse proxies whose X-Forwarded-For is trusted (IPs or CIDRs). The login lockout
    # keys on the client address, so this must name the proxy that sits in front.
    trusted_proxies: str = "127.0.0.1"

    @property
    def issuer_url(self) -> str:
        return f"https://{self.domain}"

    @property
    def resource_url(self) -> str:
        return f"https://{self.domain}/mcp"

    def secret_values(self) -> list[str]:
        return [v for v in (self.password_hash, self.totp_secret) if v]


def _parse_trusted_proxies(value: str) -> str:
    """Validate and normalize MCP_TRUSTED_PROXIES (comma-separated IPs or CIDRs); default 127.0.0.1."""
    items = [item.strip() for item in value.split(",") if item.strip()]
    if not items:
        return "127.0.0.1"
    normalized: list[str] = []
    for item in items:
        if item == "*":
            raise ConfigError("MCP_TRUSTED_PROXIES must not be '*': name your reverse proxy's address or subnet.")
        try:
            network = ipaddress.ip_network(item, strict=False)
        except ValueError as exc:
            raise ConfigError(f"Invalid address in MCP_TRUSTED_PROXIES: {item!r}") from exc
        # uvicorn parses CIDRs strictly and silently treats one with host bits set
        # (172.18.0.1/16) as a literal string, so pass the canonical network on.
        normalized.append(str(network) if "/" in item else item)
    return ",".join(normalized)


def load_mcp_config(config_path: str | Path | None = None) -> MCPConfig:
    """Load and validate MCP server config from /etc/meta-stats-mcp/config.env."""
    path = Path(config_path) if config_path else Path(
        os.environ.get("META_STATS_MCP_CONFIG", str(DEFAULT_MCP_CONFIG_PATH))
    )
    raw = parse_env_file(path)

    missing = [k for k in ("MCP_DOMAIN", "MCP_PASSWORD_HASH") if not raw.get(k, "").strip()]
    if missing:
        raise ConfigError(
            f"Missing required MCP configuration keys in {path}: {', '.join(missing)}"
        )

    domain = raw["MCP_DOMAIN"].strip()
    for prefix in ("https://", "http://"):
        domain = domain.removeprefix(prefix)
    domain = domain.rstrip("/")

    port_str = raw.get("MCP_PORT", "8787").strip() or "8787"
    try:
        port = int(port_str)
    except ValueError as exc:
        raise ConfigError(f"Invalid MCP_PORT: {port_str!r}") from exc

    allow_local = raw.get("MCP_ALLOW_LOCALHOST_CALLBACK", "off").strip().lower() == "on"
    log_raw = raw.get("MCP_LOG_FILE", "").strip()
    log_file = Path(log_raw) if log_raw else DEFAULT_MCP_LOG_FILE

    return MCPConfig(
        domain=domain,
        password_hash=raw["MCP_PASSWORD_HASH"].strip(),
        totp_secret=raw.get("MCP_TOTP_SECRET", "").strip(),
        stats_db_path=Path(raw.get("MCP_STATS_DB", "").strip() or str(DEFAULT_MCP_STATS_DB)),
        auth_db_path=Path(raw.get("MCP_AUTH_DB", "").strip() or str(DEFAULT_MCP_AUTH_DB)),
        host=raw.get("MCP_HOST", "127.0.0.1").strip() or "127.0.0.1",
        trusted_proxies=_parse_trusted_proxies(raw.get("MCP_TRUSTED_PROXIES", "")),
        port=port,
        log_file=log_file,
        allow_localhost_callback=allow_local,
    )


class TokenRateLimitMiddleware:
    """ASGI middleware enforcing 60 requests/minute per Bearer token on /mcp."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        limit_per_minute: int = MCP_RATE_LIMIT_PER_MIN,
        protected_path: str = "/mcp",
    ) -> None:
        self.app = app
        self.limit_per_minute = limit_per_minute
        self.protected_path = protected_path
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") == "http" and scope.get("path") == self.protected_path:
            headers = dict(scope.get("headers") or [])
            auth_val = headers.get(b"authorization", b"").decode("latin-1").strip()
            if auth_val.lower().startswith("bearer "):
                token = auth_val[7:].strip()
                if token:
                    key = sha256_hex(token)
                    now = time.monotonic()
                    window = self._hits[key]
                    cutoff = now - 60.0
                    while window and window[0] < cutoff:
                        window.popleft()
                    if len(window) >= self.limit_per_minute:
                        resp = JSONResponse(
                            {"error": "rate_limit_exceeded", "detail": "Too many requests"},
                            status_code=429,
                        )
                        await resp(scope, receive, send)
                        return
                    window.append(now)
                    # Prune stale token buckets if dict grows
                    if len(self._hits) > 256:
                        stale = [k for k, dq in self._hits.items() if not dq or dq[-1] < cutoff]
                        for k in stale:
                            del self._hits[k]

        await self.app(scope, receive, send)


def _log_tool_call(
    tool_name: str, params: dict[str, Any], start_ts: float, row_count: int
) -> None:
    elapsed_ms = (time.monotonic() - start_ts) * 1000.0
    logger.info(
        "tool=%s params=%s elapsed_ms=%.1f rows=%d",
        tool_name,
        params,
        elapsed_ms,
        row_count,
    )


def create_mcp_app(
    config: MCPConfig,
    *,
    rate_limit_per_min: int = MCP_RATE_LIMIT_PER_MIN,
) -> tuple[ASGIApp, MCPServer, SingleUserOAuthProvider]:
    """Build the Starlette/ASGI app with MCPServer, 6 read-only tools, and OAuth."""
    provider = SingleUserOAuthProvider(
        auth_db_path=config.auth_db_path,
        issuer_url=config.issuer_url,
        resource_url=config.resource_url,
        password_hash=config.password_hash,
        totp_secret=config.totp_secret,
        allow_localhost_callback=config.allow_localhost_callback,
    )

    auth_settings = AuthSettings(
        issuer_url=AnyHttpUrl(config.issuer_url),
        resource_server_url=AnyHttpUrl(config.resource_url),
        required_scopes=[STATS_READ_SCOPE],
        validate_token_resource=True,
        client_registration_options=ClientRegistrationOptions(
            enabled=True,
            valid_scopes=[STATS_READ_SCOPE],
            default_scopes=[STATS_READ_SCOPE],
        ),
        revocation_options=RevocationOptions(enabled=True),
    )

    mcp_server = MCPServer(
        name="meta-stats",
        instructions=(
            "Read-only analytics for Facebook Page videos/Reels and Instagram Reels "
            "stored in local SQLite snapshots. Dates use US Pacific Time (YYYY-MM-DD). "
            "Missing metrics are null, never 0. "
            "plays is total plays including replays (Meta's Views) on both platforms; "
            "initial_plays (Facebook only) excludes replays; plays_delta_1d is the change in plays. "
            "Facebook offers no unique viewers, reach or impressions for Reels, so those stay null."
        ),
        auth_server_provider=provider,
        auth=auth_settings,
    )

    db_path = config.stats_db_path

    @mcp_server.tool(
        name="list_posts",
        description="List FB/IG posts ordered by publish date descending with latest summary metrics.",
        annotations=READ_ONLY_ANNOTATION,
    )
    def list_posts(
        platform: Literal["fb", "ig", "all"] = "all",
        published_since: str | None = None,
        published_until: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        start = time.monotonic()
        params = {
            "platform": platform,
            "published_since": published_since,
            "published_until": published_until,
            "limit": limit,
        }
        result = queries.list_posts(
            db_path,
            platform=platform,
            published_since=published_since,
            published_until=published_until,
            limit=limit,
        )
        _log_tool_call("list_posts", params, start, int(result.get("count", 0)))
        return result

    @mcp_server.tool(
        name="get_post",
        description="Get metadata and all latest-snapshot metrics for a single post by (platform + post_id) or permalink.",
        annotations=READ_ONLY_ANNOTATION,
    )
    def get_post(
        platform: Literal["fb", "ig"] | None = None,
        post_id: str | None = None,
        permalink: str | None = None,
    ) -> dict[str, Any]:
        start = time.monotonic()
        params = {"platform": platform, "post_id": post_id, "permalink": permalink}
        result = queries.get_post(
            db_path,
            platform=platform,
            post_id=post_id,
            permalink=permalink,
        )
        _log_tool_call("get_post", params, start, 1 if result.get("found") else 0)
        return result

    @mcp_server.tool(
        name="get_post_history",
        description="Get daily metric time series and daily plays delta for a post (max 400 days).",
        annotations=READ_ONLY_ANNOTATION,
    )
    def get_post_history(
        platform: Literal["fb", "ig"],
        post_id: str,
        since: str | None = None,
        until: str | None = None,
        metrics: list[str] | None = None,
    ) -> dict[str, Any]:
        start = time.monotonic()
        params = {
            "platform": platform,
            "post_id": post_id,
            "since": since,
            "until": until,
            "metrics": metrics,
        }
        result = queries.get_post_history(
            db_path,
            platform=platform,
            post_id=post_id,
            since=since,
            until=until,
            metrics=metrics,
        )
        _log_tool_call("get_post_history", params, start, int(result.get("count", 0)))
        return result

    @mcp_server.tool(
        name="day_summary",
        description="Get one row per post for a Pacific calendar date (default: latest snapshot date), plus total plays_delta_1d.",
        annotations=READ_ONLY_ANNOTATION,
    )
    def day_summary(date: str | None = None) -> dict[str, Any]:
        start = time.monotonic()
        params = {"date": date}
        result = queries.day_summary(db_path, snapshot_date=date)
        _log_tool_call("day_summary", params, start, int(result.get("post_count", 0)))
        return result

    @mcp_server.tool(
        name="top_posts",
        description="Rank posts descending by the latest value of a whitelisted metric.",
        annotations=READ_ONLY_ANNOTATION,
    )
    def top_posts(
        metric: Literal[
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
        ],
        platform: Literal["fb", "ig", "all"] = "all",
        published_since: str | None = None,
        published_until: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        start = time.monotonic()
        params = {
            "metric": metric,
            "platform": platform,
            "published_since": published_since,
            "published_until": published_until,
            "limit": limit,
        }
        result = queries.top_posts(
            db_path,
            metric=metric,
            platform=platform,
            published_since=published_since,
            published_until=published_until,
            limit=limit,
        )
        _log_tool_call("top_posts", params, start, int(result.get("count", 0)))
        return result

    @mcp_server.tool(
        name="collection_status",
        description="Check latest collector run status, latest snapshot date per platform, and 26h staleness.",
        annotations=READ_ONLY_ANNOTATION,
    )
    def collection_status() -> dict[str, Any]:
        start = time.monotonic()
        result = queries.collection_status(db_path)
        _log_tool_call("collection_status", {}, start, 1)
        return result

    # Register /login HTML endpoint
    mcp_server.custom_route("/login", methods=["GET", "POST"])(make_login_handler(provider))

    allowed_hosts = [config.domain, f"{config.domain}:443", *config.extra_allowed_hosts]
    transport_security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed_hosts,
    )

    starlette_app: Starlette = mcp_server.streamable_http_app(
        streamable_http_path="/mcp",
        transport_security=transport_security,
        host=config.host,
    )
    app: ASGIApp = TokenRateLimitMiddleware(
        starlette_app,
        limit_per_minute=rate_limit_per_min,
        protected_path="/mcp",
    )
    return app, mcp_server, provider
