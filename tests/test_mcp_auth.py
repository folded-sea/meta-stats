"""OAuth 2.0 + DCR + PKCE + login lockout + end-to-end MCP tool tests."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pyotp
from starlette.testclient import TestClient

from meta_stats.mcp.auth import (
    CLAUDE_CALLBACK_URI,
    SingleUserOAuthProvider,
    hash_password,
    sha256_hex,
)
from meta_stats.mcp.server import MCPConfig, create_mcp_app
from tests.test_mcp_queries import _build_fixture_db

TEST_DOMAIN = "mcp.example.invalid"
TEST_PASSWORD = "correct-horse-battery-staple"


def _pkce_pair(verifier: str = "test_pkce_verifier_string_with_sufficient_entropy_12345") -> tuple[str, str]:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _make_app(tmp_path: Path, *, totp_secret: str = ""):
    stats_db = _build_fixture_db(tmp_path / "stats.db")
    auth_db = tmp_path / "auth.db"
    cfg = MCPConfig(
        domain=TEST_DOMAIN,
        password_hash=hash_password(TEST_PASSWORD),
        totp_secret=totp_secret,
        stats_db_path=stats_db,
        auth_db_path=auth_db,
        log_file=None,
        extra_allowed_hosts=("testserver",),
    )
    return create_mcp_app(cfg), cfg


def _register_claude_client(client: TestClient) -> dict:
    resp = client.post(
        "/register",
        json={
            "client_name": "Claude",
            "redirect_uris": [CLAUDE_CALLBACK_URI],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        },
        headers={"Host": TEST_DOMAIN},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _complete_authorize_and_login(
    client: TestClient,
    client_id: str,
    code_challenge: str,
    *,
    password: str = TEST_PASSWORD,
    totp_code: str = "",
    state: str = "st123",
    ip: str = "198.51.100.10",
) -> str:
    auth_resp = client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": CLAUDE_CALLBACK_URI,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "scope": "stats:read",
            "state": state,
            "resource": f"https://{TEST_DOMAIN}/mcp",
        },
        headers={"Host": TEST_DOMAIN},
        follow_redirects=False,
    )
    assert auth_resp.status_code == 302, auth_resp.text
    login_url = auth_resp.headers["location"]
    parsed_login = urlparse(login_url)
    req_id = parse_qs(parsed_login.query)["req"][0]

    login_get = client.get(
        f"/login?req={req_id}",
        headers={"Host": TEST_DOMAIN, "X-Forwarded-For": ip},
    )
    assert login_get.status_code == 200
    assert "claude.ai 要读取你的 meta-stats 数据" in login_get.text
    assert "claude.ai wants to read your meta-stats data" in login_get.text
    m = re.search(r'name="csrf_token" value="([^"]+)"', login_get.text)
    assert m is not None
    csrf = m.group(1)

    login_post = client.post(
        "/login",
        data={"req": req_id, "csrf_token": csrf, "password": password, "totp": totp_code},
        headers={"Host": TEST_DOMAIN, "X-Forwarded-For": ip},
        follow_redirects=False,
    )
    assert login_post.status_code == 302, login_post.text
    cb = urlparse(login_post.headers["location"])
    qs = parse_qs(cb.query)
    assert qs["state"][0] == state
    return qs["code"][0]


def test_401_and_well_known_metadata(tmp_path: Path) -> None:
    (app, _, _), _ = _make_app(tmp_path)
    with TestClient(app, base_url=f"https://{TEST_DOMAIN}") as client:
        # 1. Unauthenticated /mcp returns 401 with resource_metadata
        r401 = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        assert r401.status_code == 401
        www_auth = r401.headers.get("www-authenticate", "")
        assert f'resource_metadata="https://{TEST_DOMAIN}/.well-known/oauth-protected-resource/mcp"' in www_auth

        # 2. Protected resource metadata
        prm = client.get("/.well-known/oauth-protected-resource/mcp")
        assert prm.status_code == 200
        prm_json = prm.json()
        assert prm_json["resource"] == f"https://{TEST_DOMAIN}/mcp"
        assert prm_json["authorization_servers"][0].rstrip("/") == f"https://{TEST_DOMAIN}"

        # 3. Authorization server metadata
        asm = client.get("/.well-known/oauth-authorization-server")
        assert asm.status_code == 200
        asm_json = asm.json()
        assert "S256" in asm_json["code_challenge_methods_supported"]
        assert asm_json["registration_endpoint"].endswith("/register")


def test_register_rejects_non_whitelisted_callback(tmp_path: Path) -> None:
    (app, _, _), _ = _make_app(tmp_path)
    with TestClient(app, base_url=f"https://{TEST_DOMAIN}") as client:
        bad = client.post(
            "/register",
            json={
                "client_name": "Evil",
                "redirect_uris": ["https://evil.example.invalid/cb"],
                "token_endpoint_auth_method": "none",
            },
        )
        assert bad.status_code == 400
        assert bad.json()["error"] == "invalid_redirect_uri"

        # Localhost callback also rejected by default
        local_bad = client.post(
            "/register",
            json={
                "client_name": "Local",
                "redirect_uris": ["http://localhost:9999/callback"],
                "token_endpoint_auth_method": "none",
            },
        )
        assert local_bad.status_code == 400


def test_pkce_expiry_reuse_refresh_rotation_and_revoke(tmp_path: Path) -> None:
    totp_secret = pyotp.random_base32()
    (app, _, provider), cfg = _make_app(tmp_path, totp_secret=totp_secret)

    with TestClient(app, base_url=f"https://{TEST_DOMAIN}") as client:
        reg = _register_claude_client(client)
        client_id = reg["client_id"]

        # 1. Wrong PKCE verifier rejected
        verifier, challenge = _pkce_pair("verifier_one_1234567890_abcdefghij")
        totp_now = pyotp.TOTP(totp_secret).now()
        code1 = _complete_authorize_and_login(
            client, client_id, challenge, totp_code=totp_now
        )
        bad_pkce = client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code1,
                "redirect_uri": CLAUDE_CALLBACK_URI,
                "client_id": client_id,
                "code_verifier": "completely_wrong_verifier_value_000000",
                "resource": f"https://{TEST_DOMAIN}/mcp",
            },
        )
        assert bad_pkce.status_code == 400

        # 2. Valid PKCE succeeds
        tok_resp = client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code1,
                "redirect_uri": CLAUDE_CALLBACK_URI,
                "client_id": client_id,
                "code_verifier": verifier,
                "resource": f"https://{TEST_DOMAIN}/mcp",
            },
        )
        assert tok_resp.status_code == 200, tok_resp.text
        tok_data = tok_resp.json()
        access_tok = tok_data["access_token"]
        refresh_tok_1 = tok_data["refresh_token"]

        # Verify plaintext tokens are NOT stored in auth.db
        raw_db_bytes = cfg.auth_db_path.read_bytes()
        assert access_tok.encode() not in raw_db_bytes
        assert refresh_tok_1.encode() not in raw_db_bytes

        # 3. Reusing already-used authorization code rejected
        reuse_resp = client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code1,
                "redirect_uri": CLAUDE_CALLBACK_URI,
                "client_id": client_id,
                "code_verifier": verifier,
                "resource": f"https://{TEST_DOMAIN}/mcp",
            },
        )
        assert reuse_resp.status_code == 400

        # 4. Expired authorization code rejected
        verifier2, challenge2 = _pkce_pair("verifier_two_1234567890_abcdefghij")
        code2 = _complete_authorize_and_login(
            client, client_id, challenge2, totp_code=pyotp.TOTP(totp_secret).now()
        )
        with provider._connect() as conn:
            conn.execute(
                "UPDATE auth_codes SET expires_at = ? WHERE code_hash = ?",
                (time.time() - 60, sha256_hex(code2)),
            )
        exp_resp = client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code2,
                "redirect_uri": CLAUDE_CALLBACK_URI,
                "client_id": client_id,
                "code_verifier": verifier2,
                "resource": f"https://{TEST_DOMAIN}/mcp",
            },
        )
        assert exp_resp.status_code == 400

        # 5. Refresh token rotation: succeeds once, then old refresh token returns invalid_grant
        ref_resp = client.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_tok_1,
                "client_id": client_id,
                "resource": f"https://{TEST_DOMAIN}/mcp",
            },
        )
        assert ref_resp.status_code == 200, ref_resp.text
        refresh_tok_2 = ref_resp.json()["refresh_token"]
        assert refresh_tok_2 != refresh_tok_1

        old_ref_resp = client.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_tok_1,
                "client_id": client_id,
                "resource": f"https://{TEST_DOMAIN}/mcp",
            },
        )
        assert old_ref_resp.status_code == 400
        assert old_ref_resp.json()["error"] == "invalid_grant"

        # 6. Persistence across restart: fresh provider instance still recognizes token
        restarted_provider = SingleUserOAuthProvider(
            auth_db_path=cfg.auth_db_path,
            issuer_url=cfg.issuer_url,
            resource_url=cfg.resource_url,
            password_hash=cfg.password_hash,
        )
        import asyncio

        assert asyncio.run(restarted_provider.load_access_token(access_tok)) is not None

        # 7. revoke_all invalidates everything
        revoked_count = restarted_provider.revoke_all()
        assert revoked_count >= 2
        assert asyncio.run(restarted_provider.load_access_token(access_tok)) is None


def test_login_lockout_after_5_failures(tmp_path: Path) -> None:
    (app, _, _), _ = _make_app(tmp_path)
    with TestClient(app, base_url=f"https://{TEST_DOMAIN}") as client:
        reg = _register_claude_client(client)
        _, challenge = _pkce_pair("verifier_lock_1234567890_abcdefghij")
        auth_resp = client.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": reg["client_id"],
                "redirect_uri": CLAUDE_CALLBACK_URI,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "scope": "stats:read",
            },
            follow_redirects=False,
        )
        req_id = parse_qs(urlparse(auth_resp.headers["location"]).query)["req"][0]
        login_get = client.get(
            f"/login?req={req_id}",
            headers={"X-Forwarded-For": "203.0.113.55"},
        )
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', login_get.text).group(1)  # type: ignore[union-attr]

        for attempt in range(5):
            # Spoof a different first X-Forwarded-For value on every attempt;
            # lockout must still trigger on the 5th failure from the same client.
            r = client.post(
                "/login",
                data={"req": req_id, "csrf_token": csrf, "password": "wrong-password"},
                headers={"X-Forwarded-For": f"198.51.100.{attempt + 1}, 203.0.113.55"},
                follow_redirects=False,
            )
            expected_status = 429 if attempt == 4 else 401
            assert r.status_code == expected_status

        # Even with the CORRECT password and another spoofed XFF, locked client gets 429
        locked_resp = client.post(
            "/login",
            data={"req": req_id, "csrf_token": csrf, "password": TEST_PASSWORD},
            headers={"X-Forwarded-For": "198.51.100.99, 203.0.113.55"},
            follow_redirects=False,
        )
        assert locked_resp.status_code == 429


def test_login_global_lockout_across_different_ips(tmp_path: Path) -> None:
    (_, _, provider), _ = _make_app(tmp_path)
    now = time.time()
    for i in range(20):
        provider.record_login_failure(f"198.51.100.{i + 1}", now=now)
    # Even a completely new IP is locked once global hourly cap (20) is reached
    assert provider.is_ip_locked("203.0.113.250", now=now) is True


def test_e2e_oauth_and_all_six_mcp_tools(tmp_path: Path) -> None:
    (app, _, _), _ = _make_app(tmp_path)
    with TestClient(app, base_url=f"https://{TEST_DOMAIN}") as client:
        reg = _register_claude_client(client)
        verifier, challenge = _pkce_pair("verifier_e2e_1234567890_abcdefghij")
        code = _complete_authorize_and_login(client, reg["client_id"], challenge)
        tok = client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": CLAUDE_CALLBACK_URI,
                "client_id": reg["client_id"],
                "code_verifier": verifier,
                "resource": f"https://{TEST_DOMAIN}/mcp",
            },
        ).json()["access_token"]

        headers = {
            "Authorization": f"Bearer {tok}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }

        def _parse_mcp_body(resp) -> dict:
            ct = resp.headers.get("content-type", "")
            if "text/event-stream" in ct:
                for line in resp.text.splitlines():
                    if line.startswith("data: "):
                        return json.loads(line[6:])
            return resp.json()

        # Initialize MCP session
        init_resp = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "test-client", "version": "1.0"},
                },
            },
        )
        assert init_resp.status_code == 200, init_resp.text
        session_id = init_resp.headers.get("mcp-session-id")
        if session_id:
            headers["mcp-session-id"] = session_id

        # List tools: exactly 6 tools, all with readOnlyHint=True
        list_resp = client.post(
            "/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        assert list_resp.status_code == 200, list_resp.text
        tools = _parse_mcp_body(list_resp)["result"]["tools"]
        tool_names = {t["name"] for t in tools}
        assert tool_names == {
            "list_posts",
            "get_post",
            "get_post_history",
            "day_summary",
            "top_posts",
            "collection_status",
        }
        for t in tools:
            assert t.get("annotations", {}).get("readOnlyHint") is True

        # Call all 6 tools over authenticated MCP HTTP transport
        tool_calls = [
            ("list_posts", {"platform": "all", "limit": 5}),
            ("get_post", {"platform": "fb", "post_id": "fb_1"}),
            ("get_post_history", {"platform": "fb", "post_id": "fb_1", "since": "2026-12-09", "until": "2026-12-18"}),
            ("day_summary", {"date": "2026-12-18"}),
            ("top_posts", {"metric": "plays", "limit": 3}),
            ("collection_status", {}),
        ]
        for idx, (name, arguments) in enumerate(tool_calls, start=10):
            r = client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": idx,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                },
            )
            assert r.status_code == 200, f"{name} failed: {r.text}"
            payload = _parse_mcp_body(r)
            assert "error" not in payload, f"{name} returned JSON-RPC error: {payload}"
            assert payload["result"].get("isError") is not True
