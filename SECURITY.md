# Security policy

## Reporting a vulnerability

Please report security issues privately through GitHub's private vulnerability reporting: open the repository's **Security** tab and choose **Report a vulnerability**. Do not open a public issue for a security problem.

Include what you found, how to reproduce it, and which version or commit you used. You should get a first answer within a week.

Supported version: the latest release on `main`.

## What meta-stats protects

- Your Meta token and app secret live only in `/etc/meta-stats/config.env` (mode 600, owned by the `metastats` system user). They are masked in logs, the database and emails.
- The optional MCP server runs as a separate `mcpstats` user, opens `stats.db` read-only and cannot read `config.env`, so it never sees the Meta token.

## Running the MCP server on the internet

If you expose the read-only MCP server so Claude can reach it:

- **HTTPS only, through a reverse proxy.** The server listens on `127.0.0.1:8787`; put Nginx + certbot in front of it (`deploy/nginx-mcp.conf.example`, steps in `docs/install.md`). Never publish port 8787 directly.
- **Turn on TOTP.** Set `MCP_TOTP_SECRET` in `/etc/meta-stats-mcp/config.env` so sign-in needs your password and a one-time code. Use a password of at least 12 characters (`meta-stats-mcp hash-password` enforces this).
- **Sign in only from a flow you started.** Type your password on the login page only right after you pressed **Connect** in Claude yourself, never on a link someone sent you.
- **Revoke when in doubt.** To sign out every client and invalidate all issued tokens at once:

  ```bash
  sudo -u mcpstats /opt/meta-stats/.venv-mcp/bin/meta-stats-mcp revoke-all
  ```

  Then remove and re-add the connector in Claude. If you think the password leaked, also generate a new hash, update `MCP_PASSWORD_HASH`, and restart the service.
- Optional extra layer: restrict `/mcp`, `/token`, `/register` and `/.well-known/` to Anthropic's published IP ranges (see the commented block in `deploy/nginx-mcp.conf.example`). Those ranges are shared by all Anthropic customers, so this cannot replace the login.

The login page locks an address after 5 wrong attempts in 15 minutes, and locks all sign-ins for an hour after 20 failures in an hour. Existing connections keep working during a lock.
