"""CLI for meta-stats MCP server: serve, hash-password, revoke-all."""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

import uvicorn

from meta_stats.config import ConfigError
from meta_stats.logging_utils import setup_logging
from meta_stats.mcp.auth import SingleUserOAuthProvider, hash_password
from meta_stats.mcp.server import (
    DEFAULT_MCP_CONFIG_PATH,
    create_mcp_app,
    load_mcp_config,
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="meta-stats-mcp",
        description="Read-only MCP server for your meta-stats data (per-Reel stats), with single-user OAuth.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="Run the MCP HTTP server")
    p_serve.add_argument(
        "--config",
        type=Path,
        default=None,
        help=f"Path to MCP config.env (default: {DEFAULT_MCP_CONFIG_PATH})",
    )

    sub.add_parser("hash-password", help="Generate an scrypt password hash for MCP_PASSWORD_HASH")

    p_revoke = sub.add_parser("revoke-all", help="Revoke all issued OAuth tokens immediately")
    p_revoke.add_argument(
        "--config",
        type=Path,
        default=None,
        help=f"Path to MCP config.env (default: {DEFAULT_MCP_CONFIG_PATH})",
    )
    return parser


def cmd_hash_password() -> int:
    pw1 = getpass.getpass("Enter password: ")
    pw2 = getpass.getpass("Confirm password: ")
    if pw1 != pw2:
        print("Error: passwords do not match.", file=sys.stderr)
        return 1
    if len(pw1) < 12:
        print("Error: password must be at least 12 characters.", file=sys.stderr)
        return 1
    print(hash_password(pw1))
    return 0


def cmd_revoke_all(config_path: Path | None) -> int:
    cfg = load_mcp_config(config_path)
    provider = SingleUserOAuthProvider(
        auth_db_path=cfg.auth_db_path,
        issuer_url=cfg.issuer_url,
        resource_url=cfg.resource_url,
        password_hash=cfg.password_hash,
        totp_secret=cfg.totp_secret,
    )
    revoked = provider.revoke_all()
    print(f"Revoked {revoked} active token(s). All clients must sign in again.")
    return 0


def cmd_serve(config_path: Path | None) -> int:
    cfg = load_mcp_config(config_path)
    setup_logging(log_file=cfg.log_file, secrets=cfg.secret_values())
    app, _, _ = create_mcp_app(cfg)
    uvicorn.run(
        app,
        host=cfg.host,
        port=cfg.port,
        proxy_headers=True,
        forwarded_allow_ips=cfg.trusted_proxies,
        access_log=False,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "hash-password":
            return cmd_hash_password()
        if args.command == "revoke-all":
            return cmd_revoke_all(args.config)
        if args.command == "serve":
            return cmd_serve(args.config)
        return 2
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
