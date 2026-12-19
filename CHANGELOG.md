# Changelog

All notable changes to this project are listed here. Versions follow [Semantic Versioning](https://semver.org/).

## Unreleased

### Added

- `MCP_TRUSTED_PROXIES` (IPs or CIDRs, default `127.0.0.1`): the reverse proxies whose `X-Forwarded-For` the MCP server trusts, so the login lockout sees real client addresses behind a proxy that is not on loopback. `*` is refused.
- Docs and `deploy/meta-stats-mcp.caddy.example` for running the MCP server behind Caddy in a Docker container: listen on the Docker network gateway, trust its subnet, pass only the MCP paths.
- The MCP systemd unit starts after `docker.service` when Docker is installed.

## 0.1.0 - 2026-12-19

First public release.

### Added

- Daily collection of Facebook Page Reels and Instagram Reels metrics from the Meta Graph API v27.0 into SQLite, with one CSV row per Reel per day (`video_report_YYYY-MM-DD.csv` and `latest.csv`).
- Token checks (`meta-stats --check-token`), alerts for invalid or expiring tokens, and automatic renewal of expiring tokens after 30 days.
- Optional integrations: Umami website visits matched by `utm_content`, and email alerts and daily report emails over SMTP.
- Optional read-only MCP server (`meta-stats-mcp`) with single-user OAuth 2.0, dynamic client registration, PKCE, optional TOTP, login lockout and `revoke-all`.
- `deploy/install.sh` for Debian/Ubuntu: dedicated `metastats` system user, standard directory layout, daily cron job, and `--with-mcp` for the MCP server with its own `mcpstats` user and systemd unit.
- Packaging as `meta-stats` with the `meta-stats` and `meta-stats-mcp` commands.
- English and Chinese guides: `docs/install.md`, `docs/meta-setup.md`.
