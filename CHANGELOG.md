# Changelog

All notable changes to this project are listed here. Versions follow [Semantic Versioning](https://semver.org/).

## Unreleased

### Added

- `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md` (Contributor Covenant 2.1), GitHub issue and pull request templates, and a GitHub Actions workflow that runs ruff, pytest (Python 3.10 and 3.12), shellcheck and the install smoke test (`debian:12`, `ubuntu:24.04`) on every pull request.
- `META_STATS_LANG` (optional, in `config.env`): `deploy/update.sh` now prints English by default, and Chinese with `META_STATS_LANG=zh` (or a `zh_*` locale).
- The MCP sign-in page and its error pages show English and Chinese side by side (they were Chinese only).
- `deploy/update.sh`: updating is one command, `sudo bash /opt/meta-stats/deploy/update.sh`. It pulls (refusing to overwrite local changes), reinstalls with `--with-mcp` when the MCP server is already installed, runs a health check (command, token, cron job, database time, MCP service and local endpoint) and prints what is OK, what must be done and what is optional. The install docs' update section is rewritten around it.
- `MCP_TRUSTED_PROXIES` (IPs or CIDRs, default `127.0.0.1`): the reverse proxies whose `X-Forwarded-For` the MCP server trusts, so the login lockout sees real client addresses behind a proxy that is not on loopback. `*` is refused. A CIDR with host bits set (`172.18.0.1/16`) is normalized to its network (`172.18.0.0/16`), because uvicorn would otherwise treat it as a literal and trust nothing.
- The MCP systemd unit starts after `docker.service` when Docker is installed.

### Fixed

- Facebook `retention_3s`, `retention_end` and `biggest_drop_sec` read the retention curve as Meta defines it: 40 equal intervals over the Reel's length, of which Meta returns only the points up to where viewers left. They were spread over the whole length before, so a 10.2 s Reel with an average watch of 1.59 s showed 80% at 3 s instead of Business Suite's 20%. `retention_end` is now blank unless Meta returns the end point.
- Facebook `comments` and `shares`: when Meta breaks `post_video_social_actions` down by type, a type it leaves out (for example `SHARE` when only `COMMENT` is present) is `0`, not blank.
- Facebook Reels: `post_total_media_view_unique` (the optional `viewers` metric) is asked without retries. Meta answered it with HTTP 500 for every Reel on a real Page, and the usual retries (10 s, then 60 s) added about 70 seconds per Reel. Now the first error of any kind, other than a token, permission or rate-limit error, stops it for the rest of the run, `viewers` stays blank for Facebook and the `note` says "FB viewers unavailable: Meta returns an error for this metric on reels". Retries for every other request are unchanged.
- Docs: Meta's deprecated-metrics table lists no replacement for Reels reach, so Facebook `viewers` is expected to stay blank. The 0.1.1 entry no longer gives a deprecation date that could not be confirmed.

### Changed

- The repository moved to `folded-sea/meta-stats`. Clone commands, the project homepage and the security advisory links use the new address; the old `lishuai9584/meta-stats` address redirects. Existing installs keep updating; optionally run `sudo -u metastats git -C /opt/meta-stats remote set-url origin https://github.com/folded-sea/meta-stats.git` once.
- The READMEs name the maintainer.
- The MCP server is documented behind Nginx only: `deploy/nginx-mcp.conf.example` now passes only the MCP paths (everything else 404), streams answers without buffering, keeps long-lived connections open and sets `X-Forwarded-For` to the real client address; `docs/install.md` has copy-paste commands for Nginx + certbot. The Caddy examples are removed.
- Facebook `plays` is now total plays including replays (`fb_reels_total_plays`), the figure Business Suite shows as Views, so it matches Meta's numbers and Instagram's `plays` (`views`). `plays_delta_1d` follows it. First plays without replays (`blue_reels_play_count`) move to a new `initial_plays` column in the CSV and the MCP tools. `plays_incl_replays` stays, now equal to `plays` for Facebook. Stored snapshots are unchanged, so older dates show the new meaning too.
- New CSV and MCP fields, all from metrics the collector already stores, so no extra API requests: `reach` (IG), `total_watch_sec` (FB and IG), `retention_end` (FB, last point of the retention curve), `interactions` (IG `total_interactions`; FB reactions + comments + shares, the way Business Suite counts them), and `comments` and `shares` on their own (IG; FB when Meta breaks `post_video_social_actions` down by type). `comments_shares` stays.

## 0.1.1 - 2026-12-19

### Fixed

- Facebook Reels: stop requesting `post_impressions_unique`. Meta deprecated it ([deprecated Page Insights metrics](https://developers.facebook.com/documentation/pages-api/platforminsights/page/deprecated-metrics)), and the API now rejects it with `(#100) The value must be a valid insights metric`, which made every batch insights request fail and fall back to one request per metric.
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
