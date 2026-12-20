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

Put it behind HTTPS with Nginx and a free Let's Encrypt certificate. Before you start: the MCP host's DNS A record points to this server (grey cloud on Cloudflare, see below), and ports 80 and 443 are free or already Nginx's (`sudo ss -ltnp | grep -E ':80|:443'`).

**Required**: set your host once, then run the commands in order:

```bash
MCP_HOST=mcp.example.com    # your MCP host name, no https://
sudo apt-get install -y nginx certbot python3-certbot-nginx
sed "s/mcp\.example\.com/${MCP_HOST}/g" /opt/meta-stats/deploy/nginx-mcp.conf.example | sudo tee /etc/nginx/sites-available/meta-stats-mcp >/dev/null
sudo ln -sf /etc/nginx/sites-available/meta-stats-mcp /etc/nginx/sites-enabled/meta-stats-mcp
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d "${MCP_HOST}"
```

What they do: install Nginx and certbot (skip packages you already have); write the site with your host name, passing only the MCP paths (everything else gets 404) and streaming MCP answers without buffering; enable it, check the config and reload Nginx; then get the certificate and switch the site to HTTPS. certbot renews it by itself.

**Optional**: only if ufw is active (`sudo ufw status`), open ports 80 and 443: `sudo ufw allow 'Nginx Full'`.

The MCP server keeps listening on `127.0.0.1:8787` and trusts the client address Nginx sends from there (the default `MCP_TRUSTED_PROXIES=127.0.0.1`), so the login lockout sees real visitors. Nothing to change in `/etc/meta-stats-mcp/config.env`.

**Optional**: if Nginx runs in a Docker container, it cannot reach the host's 127.0.0.1. Set `MCP_HOST` in `/etc/meta-stats-mcp/config.env` to the Docker network's gateway and `MCP_TRUSTED_PROXIES` to its subnet (see `config.mcp.env.example`), point `proxy_pass` at that gateway, and run `sudo systemctl restart meta-stats-mcp`.

Check it from outside:

```bash
curl -si https://<YOUR_MCP_HOST>/mcp | head -8      # 401 with a resource_metadata header
curl -s https://<YOUR_MCP_HOST>/.well-known/oauth-protected-resource/mcp
curl -s https://<YOUR_MCP_HOST>/.well-known/oauth-authorization-server
```

Add it in Claude: **Customize → Connectors → Add custom connector**, URL `https://<YOUR_MCP_HOST>/mcp`, Authentication **Sign in now**, OAuth client **Register automatically**, then **Connect** and sign in with your password (and TOTP code). Only type your password on the login page right after you pressed **Connect** yourself; never on a link someone sent you.

### DNS on Cloudflare

**Required**: make the MCP host **DNS only** (grey cloud). In the Cloudflare dashboard: your domain → **DNS** → **Records** → the MCP host's A record → **Edit** → switch **Proxy status** from the orange cloud to the grey one (**DNS only**) → **Save**.

certbot can then get the certificate and Nginx sees real client addresses, which the login lockout relies on. Skip this if your DNS is not on Cloudflare.

If you must proxy it (orange cloud): set SSL/TLS to **Full (strict)**, and every visitor then shows up with a Cloudflare address, so the login lockout treats everyone as one client. Not recommended.

### Sign out every client

To sign out every client immediately:

```bash
sudo -u mcpstats /opt/meta-stats/.venv-mcp/bin/meta-stats-mcp revoke-all
```

Refresh tokens rotate strictly, with no grace period: if the network drops during a refresh, sign in again. See [SECURITY.md](../SECURITY.md) before you expose the server to the internet.

## 6. Update (the only command you need each time)

```bash
sudo bash /opt/meta-stats/deploy/update.sh
```

**Required**: just this one command. It:

1. pulls the latest code (if someone changed tracked files on the server, it stops and says what to do instead of overwriting them);
2. reinstalls, adding `--with-mcp` by itself when the MCP server is already installed, and keeps your config, data and cron job;
3. runs a health check: the command starts, the Meta token is valid, the cron job is there, when the database was last written; with MCP, whether the service is running and its local endpoint answers 401 (sign-in required, which is correct);
4. prints what is OK, what you must do, and what is optional. If "Must do" says "Nothing", you are done. For Chinese output, add `META_STATS_LANG=zh` to `/etc/meta-stats/config.env`.

**Optional** (each can be skipped):

| Command | What it does | Skip it when |
| --- | --- | --- |
| `sudo -u metastats /opt/meta-stats/.venv/bin/meta-stats --once` | Collects now and refreshes the database and CSV | You can wait: cron collects daily at 15:00 UTC (07:00 Pacific) |
| `sudo bash /opt/meta-stats/deploy/update.sh --with-mcp` | Adds the MCP server for the first time | MCP is already installed, or you don't use it |

If you get `deploy/update.sh: No such file or directory`, the code on the server predates this script. Just this once, run:

```bash
sudo -u metastats git -C /opt/meta-stats pull && sudo bash /opt/meta-stats/deploy/update.sh
```

The installer's full output goes to `/var/log/meta-stats/update-install.log`; on failure the script shows its last 40 lines.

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
