# meta-stats

English | [简体中文](README.zh-CN.md)

A small self-hosted Python script that collects daily performance data for your **Facebook Page Reels** and **Instagram Reels** from the Meta Graph API, joins it with website visits from a self-hosted **Umami** instance (matched by `utm_content`), and writes one CSV report per day.

It runs once a day from cron, stores every snapshot in SQLite, and can email you the daily CSV and alerts. No paid service or dashboard is needed.

## What you get

- **One row per video per day** in `reports/video_report_YYYY-MM-DD.csv` (plus `latest.csv`): plays, plays incl. replays, plays added since yesterday, viewers, average watch time, 3-second retention, biggest drop-off point, skip rate, reactions/likes, comments + shares, saves, follows, site visitors, site visits and visit rate.
- **Blank, never zero**, when a metric is not available; the `note` column says why. Column definitions are written to `reports/README.md` on every run.
- **History in SQLite** (`schema.sql`), so you can query trends yourself. Re-running the same day updates rows instead of duplicating them.
- **Email alerts** when the token is invalid or expires within 14 days, a permission is missing, token renewal fails, no run has succeeded for 26 hours, a platform suddenly returns zero videos, or Umami fails two runs in a row. An optional daily report email carries the CSV as an attachment.

## How it works

- Meta Graph API **v27.0**, pinned in the code.
  - Facebook: `/{page-id}/video_reels` and `video_insights` (lifetime metrics).
  - Instagram: `/{ig-user-id}/media` and media `insights`. Instagram data can lag up to 48 hours.
- Umami: `POST /api/reports/breakdown` grouped by `utmContent`. Cumulative visitors are queried over the whole range from the publish date to the report date, so returning visitors are not counted twice.
- Requests are signed with `appsecret_proof`. The script logs Meta's usage headers and stops collecting once usage passes 80%. Tokens and secrets are masked in logs, the database and emails.
- Days are counted in US Pacific time (`America/Los_Angeles`).

## Requirements

- Linux server with Python 3.10+, `python3-venv`, `git` and `cron`
- A Meta app, and a system user token (or a Page token) with `pages_show_list`, `pages_read_engagement`, `read_insights`, `instagram_basic`, `instagram_manage_insights`
- A Facebook Page; an Instagram professional account linked to it (optional, for Instagram data)
- Optional: a self-hosted Umami instance with an API key (for website visits), and an SMTP account (for email alerts and daily report emails)

Umami and SMTP are both optional — leave them blank to collect Meta data and generate local CSV reports only.

## Quick start

On Debian/Ubuntu, clone the repo yourself (any URL, any directory), then one command as your normal login user does the rest of sections 2-4 of the guide (safe to re-run, never touches secrets):

```bash
git clone <your repo URL> /opt/meta-stats   # needs a directory you can write to
cd /opt/meta-stats
sudo bash deploy/install.sh
```

The full step-by-step guide is [deploy/install.md](deploy/install.md) (in Chinese). The manual short version:

```bash
sudo useradd --system --create-home --shell /bin/bash metastats
sudo mkdir -p /opt/meta-stats /var/lib/meta-stats/reports /var/log/meta-stats /etc/meta-stats
sudo chown -R metastats:metastats /opt/meta-stats /var/lib/meta-stats /var/log/meta-stats /etc/meta-stats

sudo -u metastats git clone https://github.com/lishuai9584/meta-stats.git /opt/meta-stats
sudo -u metastats python3 -m venv /opt/meta-stats/.venv
sudo -u metastats /opt/meta-stats/.venv/bin/pip install -r /opt/meta-stats/requirements.txt

sudo -u metastats cp /opt/meta-stats/config.env.example /etc/meta-stats/config.env
sudo chmod 600 /etc/meta-stats/config.env
sudo -u metastats nano /etc/meta-stats/config.env    # fill in your own values

sudo -u metastats /opt/meta-stats/.venv/bin/python -m meta_stats --check-token
sudo -u metastats /opt/meta-stats/.venv/bin/python -m meta_stats --once
sudo crontab -u metastats /opt/meta-stats/deploy/crontab.example
```

Keep real credentials only in `/etc/meta-stats/config.env` on the server. Never commit them.

## Configuration

All settings live in `config.env` (see [config.env.example](config.env.example)):

| Key | Meaning |
| --- | --- |
| `META_APP_ID`, `META_APP_SECRET` | Your Meta app |
| `META_TOKEN` | System user token or Page token |
| `META_TOKEN_REFRESHED_AT` | UTC time the token was last issued, e.g. `2026-01-01T00:00:00Z`. Expiring tokens are renewed after 30 days and this value is updated. |
| `FB_PAGE_ID` | Facebook Page ID |
| `IG_USER_ID` | Instagram account ID; leave empty to read it from the Page |
| `UMAMI_URL`, `UMAMI_API_KEY`, `UMAMI_WEBSITE_IDS` | **Optional**: Umami address, API key, comma-separated website IDs (set all three to enable, or leave all blank to skip) |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `MAIL_FROM`, `MAIL_TO` | **Optional**: email settings (STARTTLS, or SSL on port 465); leave blank to log alerts only |
| `REPORT_EMAIL` | `on` to email the daily CSV (requires SMTP), `off` to keep it on the server only |

To link videos to site visits, add rows to `utm_map.csv`: `platform,video_id_or_permalink,utm_content`, and use the same `utm_content` in the link you post with the video.

## Usage

```bash
python -m meta_stats --once          # collect everything and write today's report
python -m meta_stats --report        # rebuild the CSV from SQLite only, no API calls
python -m meta_stats --check-token   # show token status and expiry
```

Options: `--config`, `--db`, `--reports-dir`, `--utm-map`, `--log-file`, `--date YYYY-MM-DD`. Defaults point to `/etc/meta-stats`, `/var/lib/meta-stats` and `/var/log/meta-stats`.

## Optional: Read-only MCP server

`meta_stats.mcp` provides a standalone read-only remote MCP server (with built-in single-user OAuth 2.0 + DCR + PKCE) so Claude can query your local `stats.db` snapshots directly without ever touching Meta tokens or Umami.

```bash
python -m meta_stats.mcp hash-password   # generate scrypt hash for /etc/meta-stats-mcp/config.env
python -m meta_stats.mcp serve           # run on 127.0.0.1:8787 behind nginx or Caddy
python -m meta_stats.mcp revoke-all      # immediately revoke all issued OAuth tokens
```

See [deploy/install.md](deploy/install.md) for systemd, reverse-proxy, and Claude custom connector setup. Note: refresh tokens strictly rotate without a grace period; if a network drop happens mid-refresh, simply sign in again.

## Development

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
ruff check .
python -m pytest
```

Tests use recorded fixtures and make no network calls.
