# Install meta-stats

English | [简体中文](install.zh-CN.md)

This guide installs meta-stats on a Debian or Ubuntu server with one script, then optionally adds the read-only MCP server. You need a Meta app and token first: see [meta-setup.md](meta-setup.md).

## 1. Requirements

- Debian or Ubuntu with Python 3.10 or newer and `sudo`.
- Outbound HTTPS to `graph.facebook.com` (and to your Umami server, if you use it).
- A Meta app, a token, your Facebook Page ID: [meta-setup.md](meta-setup.md).

The script installs `python3.X-venv`, `cron` and `ca-certificates` itself when they are missing.

## 2. Install

```bash
sudo git clone https://github.com/lishuai9584/meta-stats /opt/meta-stats
sudo bash /opt/meta-stats/deploy/install.sh
```

The checkout the script lives in is the install directory; `/opt/meta-stats` is recommended. The script:

- creates the system user `metastats` (no login shell, no home directory) and runs everything as it;
- sets up this layout:

  | Path | Contents | Owner | Mode |
  | --- | --- | --- | --- |
  | `/opt/meta-stats` | code and `.venv` | `metastats:metastats` | 755 |
  | `/etc/meta-stats` | `config.env` (600), `utm_map.csv` | `metastats:metastats` | 750 |
  | `/var/lib/meta-stats` | `stats.db`, `reports/` | `metastats:metastats` | 750 |
  | `/var/log/meta-stats` | logs | `metastats:metastats` | 750 |

- installs meta-stats (not editable) into `/opt/meta-stats/.venv`, which provides the `meta-stats` command;
- copies `config.env.example` and `utm_map.csv.example` to `/etc/meta-stats/` only if they are missing;
- installs a daily cron job for `metastats` (15:00 UTC, converted to the server's time zone: 07:00 PST / 08:00 PDT);
- runs `meta-stats --check-token` at the end if the Meta keys are already filled in, and otherwise tells you what to fill in.

It never clones or pulls code, never asks for or writes any token, key or password, and is safe to run again.

Notes:

- `META_STATS_USER=<existing user>` runs everything as another existing user (advanced). `root` is refused.
- If the checkout is under `/home` or `/root`, the script warns you: the MCP service uses `ProtectHome=yes` and cannot see it.
- On other Linux distributions, do the same steps by hand: user, directories, `python3 -m venv /opt/meta-stats/.venv`, `pip install /opt/meta-stats`, config, cron.

## 3. Configure

```bash
sudoedit /etc/meta-stats/config.env
```

Fill in `META_APP_ID`, `META_APP_SECRET`, `META_TOKEN`, `META_TOKEN_REFRESHED_AT` and `FB_PAGE_ID` ([meta-setup.md](meta-setup.md) explains each). `IG_USER_ID` can stay empty: it is read from the Page. Everything else is optional; see the configuration table in the [README](../README.md#configuration).

To match videos with website visits (optional, needs Umami), edit `/etc/meta-stats/utm_map.csv`: one row per video, `platform,video_id_or_permalink,utm_content`. Set `UTM_MAP_PATH` in `config.env` to keep the file somewhere else.

## 4. First run

```bash
sudo -u metastats /opt/meta-stats/.venv/bin/meta-stats --check-token   # token status and expiry
sudo -u metastats /opt/meta-stats/.venv/bin/meta-stats --once          # one full collection now
ls /var/lib/meta-stats/reports/
sudo tail -n 50 /var/log/meta-stats/run.log
```

Running the install script again also runs `--check-token` once the config is filled in. After that, cron collects every day: `sudo crontab -l -u metastats`.

## 5. Optional: read-only MCP server

The MCP server lets Claude (as a custom connector) read `stats.db`. It runs as its own user `mcpstats`, reads the database only, and cannot read `/etc/meta-stats/config.env`, so it never sees your Meta token.

```bash
sudo bash /opt/meta-stats/deploy/install.sh --with-mcp
```

This adds the `mcpstats` system user (whose only extra group is `metastats`), a root-owned `/opt/meta-stats/.venv-mcp`, `/etc/meta-stats-mcp/config.env` (600, copied only if missing), `/var/lib/meta-stats-mcp`, `/var/log/meta-stats-mcp`, and the systemd unit `meta-stats-mcp`, which is enabled. The service starts only once its config is filled in:

```bash
sudo /opt/meta-stats/.venv-mcp/bin/meta-stats-mcp hash-password                  # prints MCP_PASSWORD_HASH
/opt/meta-stats/.venv-mcp/bin/python -c 'import pyotp; print(pyotp.random_base32())'   # optional MCP_TOTP_SECRET
sudoedit /etc/meta-stats-mcp/config.env     # MCP_DOMAIN (host name only), MCP_PASSWORD_HASH, MCP_TOTP_SECRET
sudo systemctl start meta-stats-mcp
sudo ss -ltnp | grep 8787                   # should listen on 127.0.0.1:8787 only
```

Put it behind HTTPS (check first which program owns ports 80/443: `sudo ss -ltnp | grep -E ':80|:443'`):

- nginx + certbot: start from `deploy/nginx-mcp.conf.example`, then `sudo certbot --nginx -d <YOUR_MCP_HOST>`.
- Caddy: start from `deploy/Caddyfile.example`; Caddy issues and renews certificates itself.

Check it from outside:

```bash
curl -si https://<YOUR_MCP_HOST>/mcp | head -8      # 401 with a resource_metadata header
curl -s https://<YOUR_MCP_HOST>/.well-known/oauth-protected-resource/mcp
curl -s https://<YOUR_MCP_HOST>/.well-known/oauth-authorization-server
```

Add it in Claude: **Customize → Connectors → Add custom connector**, URL `https://<YOUR_MCP_HOST>/mcp`, Authentication **Sign in now**, OAuth client **Register automatically**, then **Connect** and sign in with your password (and TOTP code). Only type your password on the login page right after you pressed **Connect** yourself; never on a link someone sent you.

To sign out every client immediately:

```bash
sudo -u mcpstats /opt/meta-stats/.venv-mcp/bin/meta-stats-mcp revoke-all
```

Refresh tokens rotate strictly, with no grace period: if the network drops during a refresh, sign in again. See [SECURITY.md](../SECURITY.md) before you expose the server to the internet.

## 6. Upgrade

```bash
sudo -u metastats git -C /opt/meta-stats pull && sudo bash /opt/meta-stats/deploy/install.sh
```

Add `--with-mcp` to the second command if you use the MCP server. The script reinstalls the package and keeps your config, data and cron settings.

## 7. Uninstall

```bash
sudo systemctl disable --now meta-stats-mcp 2>/dev/null; sudo rm -f /etc/systemd/system/meta-stats-mcp.service; sudo systemctl daemon-reload
sudo crontab -r -u metastats
sudo userdel mcpstats 2>/dev/null; sudo userdel metastats
sudo rm -rf /opt/meta-stats
```

Data and config are kept by default. Remove them by hand once you are sure:

```bash
sudo rm -rf /etc/meta-stats /var/lib/meta-stats /var/log/meta-stats
sudo rm -rf /etc/meta-stats-mcp /var/lib/meta-stats-mcp /var/log/meta-stats-mcp
```

## 8. Back up

Use SQLite's `.backup` command; it gives a consistent copy even while a collection is running:

```bash
sudo apt-get install -y sqlite3
sudo -u metastats sqlite3 /var/lib/meta-stats/stats.db ".backup '/var/lib/meta-stats/stats-$(date +%F).db'"
```

Also keep a copy of `/etc/meta-stats/config.env` somewhere safe; it holds your token.

## Troubleshooting

- **The cron job runs at the wrong hour.** Debian/Ubuntu cron ignores `CRON_TZ` and uses the server's time zone. The script converts 15:00 UTC to server time when it installs the job; run it again after changing the server's time zone.
- **`pip` is missing in the venv.** The `python3.X-venv` package was missing when the venv was created. Run the script again: it installs the package and rebuilds the venv.
- **`Permission denied` on `/etc/meta-stats/config.env`.** Run commands as `metastats` (`sudo -u metastats ...`) and edit with `sudoedit`.
