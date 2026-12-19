# Changelog

All notable changes to this project are listed here. Versions follow [Semantic Versioning](https://semver.org/).

## Unreleased

### Added

- `MCP_TRUSTED_PROXIES` (IPs or CIDRs, default `127.0.0.1`): the reverse proxies whose `X-Forwarded-For` the MCP server trusts, so the login lockout sees real client addresses behind a proxy that is not on loopback. `*` is refused. A CIDR with host bits set (`172.18.0.1/16`) is normalized to its network (`172.18.0.0/16`), because uvicorn would otherwise treat it as a literal and trust nothing.
- Docs and `deploy/meta-stats-mcp.caddy.example` for running the MCP server behind Caddy in a Docker container: listen on the Docker network gateway, trust its subnet, pass only the MCP paths.
- The MCP systemd unit starts after `docker.service` when Docker is installed.

## 0.1.1 - 2026-12-19

### Fixed

- Facebook Reels: stop requesting `post_impressions_unique`. Meta deprecated it on 2025-06-15 ([deprecated Page Insights metrics](https://developers.facebook.com/documentation/pages-api/platforminsights/page/deprecated-metrics)), and the API now rejects it with `(#100) The value must be a valid insights metric`, which made every batch insights request fail and fall back to one request per metric.
- The `viewers` column for Facebook now uses `post_total_media_view_unique`, the alternative Meta names on that page. Meta's [video_insights reference](https://developers.facebook.com/docs/graph-api/reference/video/video_insights/) does not list it for Reels yet, so it is requested separately: if Meta rejects it, `viewers` stays blank for Facebook with a note, and it is not requested again in that run. Older snapshots that stored `post_impressions_unique` still show their value.

- Instagram Reels: `facebook_views` and `crossposted_views` are asked for in one request instead of two. Meta's [IG Media Insights reference](https://developers.facebook.com/documentation/instagram-platform/reference/instagram-media/insights) says both throw when the media is not shared to Facebook (the API answers subcode 2207086); that case is now logged at DEBUG, the two columns stay blank and the `note` says "not shared to Facebook". It is checked per reel, so reels that are shared still get their numbers.

### Changed

- Meta usage headers (`X-Business-Use-Case-Usage`, `X-App-Usage`) are logged at DEBUG below 50% usage, at INFO from 50%, and as a WARNING above the 80% stop threshold.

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
