"""MCP_TRUSTED_PROXIES: which reverse proxy's X-Forwarded-For is trusted."""

from __future__ import annotations

from pathlib import Path

import pytest

from meta_stats.config import ConfigError
from meta_stats.mcp.auth import hash_password
from meta_stats.mcp.server import load_mcp_config


def _cfg(tmp_path: Path, extra: str = "") -> Path:
    path = tmp_path / "config.env"
    path.write_text(
        f"MCP_DOMAIN=mcp.example.com\nMCP_PASSWORD_HASH={hash_password('x' * 12)}\n{extra}",
        encoding="utf-8",
    )
    path.chmod(0o600)
    return path


def test_default_trusts_loopback_only(tmp_path: Path) -> None:
    cfg = load_mcp_config(_cfg(tmp_path))
    assert cfg.trusted_proxies == "127.0.0.1"
    assert cfg.host == "127.0.0.1"


def test_docker_gateway_and_subnet(tmp_path: Path) -> None:
    cfg = load_mcp_config(_cfg(tmp_path, "MCP_HOST=172.18.0.1\nMCP_TRUSTED_PROXIES=172.18.0.0/16, 127.0.0.1\n"))
    assert cfg.host == "172.18.0.1"
    assert cfg.trusted_proxies == "172.18.0.0/16,127.0.0.1"


@pytest.mark.parametrize("value", ["*", "not-an-ip", "172.18.0.0/99"])
def test_rejects_wildcard_and_bad_values(tmp_path: Path, value: str) -> None:
    with pytest.raises(ConfigError):
        load_mcp_config(_cfg(tmp_path, f"MCP_TRUSTED_PROXIES={value}\n"))


def test_cidr_with_host_bits_is_normalized_for_uvicorn(tmp_path: Path) -> None:
    from uvicorn.middleware.proxy_headers import _TrustedHosts

    cfg = load_mcp_config(_cfg(tmp_path, "MCP_TRUSTED_PROXIES=172.18.0.1/16\n"))
    assert cfg.trusted_proxies == "172.18.0.0/16"
    trusted = _TrustedHosts(cfg.trusted_proxies)
    assert "172.18.0.5" in trusted
    assert "8.8.8.8" not in trusted
