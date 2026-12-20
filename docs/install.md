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
- Caddy in a Docker container: see [Behind Caddy in a Docker container](#behind-caddy-in-a-docker-container) below.

Check it from outside:

```bash
curl -si https://<YOUR_MCP_HOST>/mcp | head -8      # 401 with a resource_metadata header
curl -s https://<YOUR_MCP_HOST>/.well-known/oauth-protected-resource/mcp
curl -s https://<YOUR_MCP_HOST>/.well-known/oauth-authorization-server
```

Add it in Claude: **Customize → Connectors → Add custom connector**, URL `https://<YOUR_MCP_HOST>/mcp`, Authentication **Sign in now**, OAuth client **Register automatically**, then **Connect** and sign in with your password (and TOTP code). Only type your password on the login page right after you pressed **Connect** yourself; never on a link someone sent you.

### Behind Caddy in a Docker container

If Caddy runs in a Docker container (for example a docker-compose stack that already serves your other sites), it cannot reach `127.0.0.1:8787` on the host: inside the container, 127.0.0.1 is the container itself. Let the MCP server listen on the gateway address of Caddy's Docker network instead. That address exists only on this server, so the port is still not reachable from the internet, and nothing about your other sites changes.

1. Find the network's gateway and subnet (replace `caddy` with your Caddy container's name, see `sudo docker ps`):

   ```bash
   sudo docker inspect caddy -f '{{range $n, $v := .NetworkSettings.Networks}}{{$n}} {{$v.Gateway}} {{$v.IPAddress}}{{end}}'
   sudo docker network inspect <network> -f '{{range .IPAM.Config}}{{.Subnet}} {{.Gateway}}{{end}}'
   ```

2. In `/etc/meta-stats-mcp/config.env`, set `MCP_HOST` to the gateway (for example `172.18.0.1`) and `MCP_TRUSTED_PROXIES` to the subnet (for example `172.18.0.0/16`). The second one lets the login lockout see each visitor's real address instead of Caddy's. Then `sudo systemctl restart meta-stats-mcp` and check `sudo ss -ltnp | grep 8787` shows only the gateway address.
3. Only when `sudo ufw status` shows `Status: active`: allow only that subnet to reach the port, `sudo ufw allow from 172.18.0.0/16 to 172.18.0.1 port 8787 proto tcp`. With ufw inactive, skip this step.
4. Add a site to Caddy, starting from `deploy/meta-stats-mcp.caddy.example` (it passes only the MCP paths and answers 404 for anything else). If your Caddyfile imports `/srv/sites/*.caddy`, save it there as `meta-stats-mcp.caddy`; otherwise add the block to your Caddyfile. Then reload Caddy, for a compose stack: `sudo docker compose ... exec caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile`.

After any `docker compose down` of Caddy's stack, the network is created again and can get another gateway and subnet. Run the two commands in step 1 again; if they changed, update `MCP_HOST`, `MCP_TRUSTED_PROXIES`, the ufw rule and the address in the Caddy site, then restart `meta-stats-mcp` and reload Caddy.

If your DNS is on Cloudflare, create the MCP host's A record as **DNS only** (grey cloud). Caddy then gets its certificate and the real client addresses directly, and Cloudflare's proxy timeouts and buffering stay out of the long-lived MCP responses. If you proxy it (orange cloud) instead, set SSL/TLS to **Full (strict)**, and note that every request then reaches Caddy from Cloudflare's addresses: the login lockout and any IP allowlist would need Cloudflare's `CF-Connecting-IP` header (or Cloudflare WAF rules) instead.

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
4. prints, in Chinese, what is OK, what you must do, and what is optional. If "必须做" (must do) says "无" (none), you are done.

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
