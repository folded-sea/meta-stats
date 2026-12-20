# meta-stats

English | [简体中文](README.zh-CN.md)

Self-hosted daily stats for each of your **Facebook Page Reels** and **Instagram Reels**, straight from the Meta Graph API. A small Python tool runs once a day from cron, keeps every snapshot in SQLite and writes one CSV row per Reel. No paid service or dashboard is needed.

## What you get

- **One row per Reel per day** in `reports/video_report_YYYY-MM-DD.csv` (plus `latest.csv`): plays (including replays, matching Meta's Views), first plays without replays (Facebook), plays added since yesterday, viewers and reach (Instagram), average and total watch time, 3-second retention, retention at the end and biggest drop-off point (Facebook), skip rate (Instagram), interactions, reactions/likes, comments, shares, saves and follows. Facebook offers no unique viewers, reach or impressions for Reels through the API, so those stay blank.
- **Blank, never zero**, when a metric is not available; the `note` column says why. Column definitions are written to `reports/README.md` on every run.
- **History in SQLite** (`meta_stats/schema.sql`), so you can query trends yourself. Re-running the same day updates rows instead of duplicating them.
- **Token care**: alerts when the token is invalid or expires within 14 days, and automatic renewal of expiring tokens after 30 days.
- **Optional read-only MCP server**, so Claude can answer questions about your numbers without ever seeing your Meta token.

Today it covers Reels. Other post types are not collected yet.

## How it works

- Meta Graph API **v27.0**, pinned in the code.
  - Facebook: `/{page-id}/video_reels` and `video_insights` (lifetime metrics).
  - Instagram: `/{ig-user-id}/media` (Reels only) and media `insights`. Instagram data can lag up to 48 hours.
- Requests are signed with `appsecret_proof`. The tool logs Meta's usage headers and stops collecting once usage passes 80%. Tokens and secrets are masked in logs, the database and emails.
- Days are counted in US Pacific time (`America/Los_Angeles`).

## Requirements

- Debian or Ubuntu server with Python 3.10+ (the installer adds `python3-venv` and `cron` if missing)
- A Meta app and a system user token (or a Page token) with `pages_show_list`, `pages_read_engagement`, `read_insights`, `instagram_basic`, `instagram_manage_insights`: see [docs/meta-setup.md](docs/meta-setup.md)
- A Facebook Page; an Instagram professional account linked to it (for Instagram data)

## Quick start

```bash
sudo git clone https://github.com/folded-sea/meta-stats /opt/meta-stats
sudo bash /opt/meta-stats/deploy/install.sh
```

Then fill in `sudoedit /etc/meta-stats/config.env` and run the script again to check the token. The full guide, including the MCP server, updates, uninstall and backup, is [docs/install.md](docs/install.md).

To update later, run one command: `sudo bash /opt/meta-stats/deploy/update.sh`. It pulls, reinstalls, runs a health check and tells you whether anything is left to do ([section 6](docs/install.md#6-update-the-only-command-you-need-each-time)).

Keep real credentials only in `/etc/meta-stats/config.env` on the server. Never commit them.

## Configuration

All settings live in `/etc/meta-stats/config.env` (see [config.env.example](config.env.example)):

| Key | Meaning |
| --- | --- |
| `META_APP_ID`, `META_APP_SECRET` | Your Meta app |
| `META_TOKEN` | System user token or Page token |
| `META_TOKEN_REFRESHED_AT` | UTC time the token was last issued, e.g. `2026-01-01T00:00:00Z`. Expiring tokens are renewed after 30 days and this value is updated. |
| `FB_PAGE_ID` | Facebook Page ID |
| `IG_USER_ID` | Instagram account ID; leave empty to read it from the Page |
| `UTM_MAP_PATH` | Optional: path to `utm_map.csv` (default `/etc/meta-stats/utm_map.csv`) |
| `META_STATS_LANG` | Optional: `zh` for Chinese output from `deploy/update.sh` (default English) |
| `UMAMI_URL`, `UMAMI_API_KEY`, `UMAMI_WEBSITE_IDS` | Optional: see [Optional integrations](#optional-integrations) |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `MAIL_FROM`, `MAIL_TO`, `REPORT_EMAIL` | Optional: see [Optional integrations](#optional-integrations) |

## Usage

```bash
meta-stats --once          # collect everything and write today's report
meta-stats --report        # rebuild the CSV from SQLite only, no API calls
meta-stats --check-token   # show token status and expiry
```

On a server installed with the script, run them as `sudo -u metastats /opt/meta-stats/.venv/bin/meta-stats ...`. `python -m meta_stats` works too.

Options: `--config`, `--db`, `--reports-dir`, `--utm-map`, `--log-file`, `--date YYYY-MM-DD`. Defaults point to `/etc/meta-stats`, `/var/lib/meta-stats` and `/var/log/meta-stats`.

## Optional integrations

### Website visits from Umami

If you run [Umami](https://umami.is/), meta-stats can add `site_visitors`, `site_visits` and `visit_rate` columns per Reel, matched by `utm_content`.

- Set all three of `UMAMI_URL`, `UMAMI_API_KEY` (a read-only account's key) and `UMAMI_WEBSITE_IDS` (comma-separated). Leave all three blank to skip Umami; setting only some is a config error.
- Add one row per Reel to `/etc/meta-stats/utm_map.csv`: `platform,video_id_or_permalink,utm_content`, and use the same `utm_content` in the link you post with the Reel.
- meta-stats calls `POST /api/reports/breakdown` grouped by `utmContent`. Cumulative visitors are queried over the whole range from the publish date to the report date, so returning visitors are not counted twice. An alert is raised if Umami fails two runs in a row.

### Email

Set `SMTP_HOST`, `MAIL_FROM` and `MAIL_TO` (plus `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` as needed; STARTTLS, or SSL on port 465) to receive alerts by email. `REPORT_EMAIL=on` also emails the daily CSV. Without SMTP, alerts are written to the log only.

## Optional: read-only MCP server

`meta-stats-mcp` is a standalone read-only remote MCP server with built-in single-user OAuth 2.0 + DCR + PKCE. Claude can query your local `stats.db` through it; it never touches the Meta token.

```bash
sudo bash /opt/meta-stats/deploy/install.sh --with-mcp
```

Setup, HTTPS, the Claude connector and `revoke-all` are in [docs/install.md](docs/install.md#5-optional-read-only-mcp-server). Read [SECURITY.md](SECURITY.md) before exposing it to the internet.

## Development

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
ruff check .
python -m pytest
```

Tests use recorded fixtures and make no network calls.

Before you open or update a pull request, run every check with one command and paste its **full output** into the PR description. GitHub Actions runs the same checks on every pull request:

```bash
scripts/check.sh
```

It runs ruff and pytest (with Python 3.10 and 3.12 when both are installed, else your default `python3`), shellcheck, and the install smoke test (`tests/install_smoke.sh`) in `debian:12` and `ubuntu:24.04` containers. Any failure exits non-zero. Without Docker the smoke test does not run, which counts as a failure.

## Contributing

Issues and pull requests are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md) and the [Code of Conduct](CODE_OF_CONDUCT.md). Report security problems privately as described in [SECURITY.md](SECURITY.md).

## Author

Maintained by Miles Li (X: [@LeoZaiye](https://x.com/LeoZaiye)).

## License

[MIT](LICENSE)
