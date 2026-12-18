"""Single-user OAuth 2.0 + DCR + PKCE authorization provider backed by SQLite auth.db."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any

import pyotp
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl

STATS_READ_SCOPE = "stats:read"
CLAUDE_CALLBACK_URI = "https://claude.ai/api/mcp/auth_callback"
_LOCALHOST_CALLBACK_RE = re.compile(r"^http://(?:localhost|127\.0\.0\.1):\d{1,5}/callback$")

AUTH_CODE_TTL_SECONDS = 300  # 5 minutes
PENDING_AUTH_TTL_SECONDS = 300  # 5 minutes
ACCESS_TOKEN_TTL_SECONDS = 3600  # 1 hour
REFRESH_TOKEN_TTL_SECONDS = 30 * 86400  # 30 days

LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_SECONDS = 15 * 60  # 15 minutes
LOGIN_LOCK_SECONDS = 15 * 60  # 15 minutes

LOGIN_GLOBAL_MAX_FAILURES = 20
LOGIN_GLOBAL_WINDOW_SECONDS = 60 * 60  # 1 hour
LOGIN_GLOBAL_LOCK_SECONDS = 60 * 60  # 1 hour

REGISTER_MAX_CLIENTS = 20
REGISTER_RATE_LIMIT_COUNT = 10
REGISTER_RATE_LIMIT_WINDOW = 3600  # 1 hour

_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32


def sha256_hex(raw: str) -> str:
    """Return lowercase SHA-256 hex digest of a token or authorization code."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def hash_password(password: str) -> str:
    """Hash a password using stdlib hashlib.scrypt."""
    if not password:
        raise ValueError("Password must not be empty.")
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${derived.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a password against a stored scrypt hash using constant-time comparison."""
    if not password or not stored_hash:
        return False
    parts = stored_hash.strip().split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False
    try:
        n = int(parts[1])
        r = int(parts[2])
        p = int(parts[3])
        salt = bytes.fromhex(parts[4])
        expected = bytes.fromhex(parts[5])
    except ValueError:
        return False
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        dklen=len(expected),
    )
    return hmac.compare_digest(derived, expected)


def verify_totp(code: str, totp_secret: str) -> bool:
    """Verify a 6-digit TOTP code against a base32 secret."""
    if not totp_secret:
        return True
    cleaned = re.sub(r"\s+", "", code or "")
    if not cleaned.isdigit() or len(cleaned) != 6:
        return False
    totp = pyotp.TOTP(totp_secret.strip())
    return bool(totp.verify(cleaned, valid_window=1))


def is_allowed_redirect_uri(uri: str, *, allow_localhost: bool = False) -> bool:
    """Allow only Claude's exact callback URI (and optional localhost callback if enabled)."""
    if uri == CLAUDE_CALLBACK_URI:
        return True
    return bool(allow_localhost and _LOCALHOST_CALLBACK_RE.match(uri))


_AUTH_SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    client_id TEXT PRIMARY KEY,
    client_json TEXT NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS pending_auth (
    req_id TEXT PRIMARY KEY,
    csrf_token TEXT NOT NULL,
    client_id TEXT NOT NULL,
    client_name TEXT,
    redirect_uri TEXT NOT NULL,
    redirect_uri_provided_explicitly INTEGER NOT NULL,
    state TEXT,
    scopes_json TEXT NOT NULL,
    code_challenge TEXT NOT NULL,
    resource TEXT,
    expires_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS auth_codes (
    code_hash TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    redirect_uri TEXT NOT NULL,
    redirect_uri_provided_explicitly INTEGER NOT NULL,
    scopes_json TEXT NOT NULL,
    code_challenge TEXT NOT NULL,
    resource TEXT,
    expires_at REAL NOT NULL,
    used INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS access_tokens (
    token_hash TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    scopes_json TEXT NOT NULL,
    resource TEXT,
    expires_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS refresh_tokens (
    token_hash TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    scopes_json TEXT NOT NULL,
    resource TEXT,
    expires_at REAL NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS login_failures (
    ip TEXT NOT NULL,
    failed_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_login_failures_ip_time
    ON login_failures (ip, failed_at);

CREATE TABLE IF NOT EXISTS register_events (
    created_at REAL NOT NULL
);
"""


class SingleUserOAuthProvider(
    OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]
):
    """Single-user OAuth 2.0 provider storing hashed tokens & clients in auth.db (0600)."""

    def __init__(
        self,
        *,
        auth_db_path: str | Path,
        issuer_url: str,
        resource_url: str,
        password_hash: str,
        totp_secret: str = "",
        allow_localhost_callback: bool = False,
        max_clients: int = REGISTER_MAX_CLIENTS,
        register_rate_limit: int = REGISTER_RATE_LIMIT_COUNT,
    ) -> None:
        self.auth_db_path = Path(auth_db_path)
        self.issuer_url = issuer_url.rstrip("/")
        self.resource_url = resource_url.rstrip("/")
        self.password_hash = password_hash
        self.totp_secret = totp_secret.strip()
        self.allow_localhost_callback = allow_localhost_callback
        self.max_clients = max_clients
        self.register_rate_limit = register_rate_limit

        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.auth_db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000;")
        return conn

    def _init_db(self) -> None:
        self.auth_db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(_AUTH_SCHEMA)
        try:
            os.chmod(self.auth_db_path, 0o600)
        except OSError:
            pass

    # --- Client management (DCR) ---

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT client_json FROM clients WHERE client_id = ?",
                (client_id,),
            ).fetchone()
        if row is None:
            return None
        return OAuthClientInformationFull.model_validate_json(str(row["client_json"]))

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        now = time.time()
        uris = [str(u) for u in (client_info.redirect_uris or [])]
        if not uris:
            raise RegistrationError(
                error="invalid_redirect_uri",
                error_description="At least one redirect_uri is required.",
            )
        for uri in uris:
            if not is_allowed_redirect_uri(uri, allow_localhost=self.allow_localhost_callback):
                raise RegistrationError(
                    error="invalid_redirect_uri",
                    error_description="Redirect URI is not in the allowed callback whitelist.",
                )

        with self._connect() as conn:
            cutoff = now - REGISTER_RATE_LIMIT_WINDOW
            conn.execute("DELETE FROM register_events WHERE created_at < ?", (cutoff,))
            recent = conn.execute("SELECT COUNT(*) FROM register_events").fetchone()[0]
            if recent >= self.register_rate_limit:
                raise RegistrationError(
                    error="invalid_client_metadata",
                    error_description="Client registration rate limit exceeded.",
                )

            existing_count = conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0]
            if existing_count >= self.max_clients:
                raise RegistrationError(
                    error="invalid_client_metadata",
                    error_description="Maximum number of registered clients reached.",
                )

            conn.execute(
                "INSERT INTO register_events (created_at) VALUES (?)",
                (now,),
            )
            conn.execute(
                """
                INSERT INTO clients (client_id, client_json, created_at)
                VALUES (?, ?, ?)
                ON CONFLICT(client_id) DO UPDATE SET client_json = excluded.client_json
                """,
                (client_info.client_id, client_info.model_dump_json(), now),
            )

    # --- Authorization & login session helpers ---

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        redirect_str = str(params.redirect_uri)
        if not is_allowed_redirect_uri(
            redirect_str, allow_localhost=self.allow_localhost_callback
        ):
            raise AuthorizeError(
                error="invalid_request",
                error_description="Redirect URI is not allowed.",
            )

        requested_scopes = list(params.scopes or [STATS_READ_SCOPE])
        if any(s != STATS_READ_SCOPE for s in requested_scopes):
            raise AuthorizeError(
                error="invalid_scope",
                error_description=f"Only scope '{STATS_READ_SCOPE}' is supported.",
            )

        req_id = secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(32)
        expires_at = time.time() + PENDING_AUTH_TTL_SECONDS
        resource = params.resource or self.resource_url

        with self._connect() as conn:
            conn.execute("DELETE FROM pending_auth WHERE expires_at < ?", (time.time(),))
            conn.execute(
                """
                INSERT INTO pending_auth (
                    req_id, csrf_token, client_id, client_name, redirect_uri,
                    redirect_uri_provided_explicitly, state, scopes_json,
                    code_challenge, resource, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    req_id,
                    csrf_token,
                    client.client_id,
                    client.client_name or "claude.ai",
                    redirect_str,
                    1 if params.redirect_uri_provided_explicitly else 0,
                    params.state,
                    json.dumps([STATS_READ_SCOPE]),
                    params.code_challenge,
                    resource,
                    expires_at,
                ),
            )

        return f"{self.issuer_url}/login?req={req_id}"

    def get_pending_auth(self, req_id: str) -> dict[str, Any] | None:
        now = time.time()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM pending_auth WHERE req_id = ? AND expires_at >= ?",
                (req_id, now),
            ).fetchone()
        return dict(row) if row is not None else None

    def complete_login_and_issue_code(self, req_id: str) -> str:
        """Consume pending_auth and mint a 5-minute single-use authorization code."""
        now = time.time()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM pending_auth WHERE req_id = ? AND expires_at >= ?",
                (req_id, now),
            ).fetchone()
            if row is None:
                raise ValueError("Authorization request expired or invalid.")
            conn.execute("DELETE FROM pending_auth WHERE req_id = ?", (req_id,))

            raw_code = secrets.token_urlsafe(32)
            code_hash = sha256_hex(raw_code)
            conn.execute(
                """
                INSERT INTO auth_codes (
                    code_hash, client_id, redirect_uri, redirect_uri_provided_explicitly,
                    scopes_json, code_challenge, resource, expires_at, used
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    code_hash,
                    row["client_id"],
                    row["redirect_uri"],
                    row["redirect_uri_provided_explicitly"],
                    row["scopes_json"],
                    row["code_challenge"],
                    row["resource"],
                    now + AUTH_CODE_TTL_SECONDS,
                ),
            )

        return construct_redirect_uri(
            str(row["redirect_uri"]),
            code=raw_code,
            state=row["state"],
        )

    # --- Login lockout helpers ---

    def is_ip_locked(self, ip: str, now: float | None = None) -> bool:
        now_ts = now if now is not None else time.time()
        ip_cutoff = now_ts - LOGIN_WINDOW_SECONDS
        global_cutoff = now_ts - LOGIN_GLOBAL_WINDOW_SECONDS
        with self._connect() as conn:
            ip_rows = conn.execute(
                """
                SELECT failed_at FROM login_failures
                WHERE ip = ? AND failed_at >= ?
                ORDER BY failed_at DESC
                """,
                (ip, ip_cutoff),
            ).fetchall()
            if len(ip_rows) >= LOGIN_MAX_FAILURES:
                latest_ip_fail = float(ip_rows[0]["failed_at"])
                if (now_ts - latest_ip_fail) < LOGIN_LOCK_SECONDS:
                    return True

            global_rows = conn.execute(
                """
                SELECT failed_at FROM login_failures
                WHERE failed_at >= ?
                ORDER BY failed_at DESC
                """,
                (global_cutoff,),
            ).fetchall()
            if len(global_rows) >= LOGIN_GLOBAL_MAX_FAILURES:
                latest_global_fail = float(global_rows[0]["failed_at"])
                if (now_ts - latest_global_fail) < LOGIN_GLOBAL_LOCK_SECONDS:
                    return True
        return False

    def record_login_failure(self, ip: str, now: float | None = None) -> bool:
        """Record a failed login attempt; returns True if IP or global lock is now active."""
        now_ts = now if now is not None else time.time()
        ip_cutoff = now_ts - LOGIN_WINDOW_SECONDS
        global_cutoff = now_ts - LOGIN_GLOBAL_WINDOW_SECONDS
        with self._connect() as conn:
            conn.execute("DELETE FROM login_failures WHERE failed_at < ?", (global_cutoff,))
            conn.execute(
                "INSERT INTO login_failures (ip, failed_at) VALUES (?, ?)",
                (ip, now_ts),
            )
            ip_count = conn.execute(
                "SELECT COUNT(*) FROM login_failures WHERE ip = ? AND failed_at >= ?",
                (ip, ip_cutoff),
            ).fetchone()[0]
            global_count = conn.execute(
                "SELECT COUNT(*) FROM login_failures WHERE failed_at >= ?",
                (global_cutoff,),
            ).fetchone()[0]
        return ip_count >= LOGIN_MAX_FAILURES or global_count >= LOGIN_GLOBAL_MAX_FAILURES

    def cleanup_expired(self, now: float | None = None) -> None:
        """Prune expired auth codes, access tokens, refresh tokens, and pending auth rows."""
        now_ts = now if now is not None else time.time()
        with self._connect() as conn:
            conn.execute("DELETE FROM pending_auth WHERE expires_at < ?", (now_ts,))
            conn.execute("DELETE FROM auth_codes WHERE expires_at < ? OR used = 1", (now_ts,))
            conn.execute("DELETE FROM access_tokens WHERE expires_at < ?", (now_ts,))
            conn.execute(
                "DELETE FROM refresh_tokens WHERE expires_at < ? OR revoked = 1",
                (now_ts,),
            )

    def clear_login_failures(self, ip: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM login_failures WHERE ip = ?", (ip,))

    # --- Authorization code exchange ---

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        code_hash = sha256_hex(authorization_code)
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM auth_codes
                WHERE code_hash = ? AND client_id = ? AND used = 0
                """,
                (code_hash, client.client_id),
            ).fetchone()
        if row is None:
            return None
        return AuthorizationCode(
            code=authorization_code,
            scopes=json.loads(str(row["scopes_json"])),
            expires_at=float(row["expires_at"]),
            client_id=str(row["client_id"]),
            code_challenge=str(row["code_challenge"]),
            redirect_uri=AnyUrl(str(row["redirect_uri"])),
            redirect_uri_provided_explicitly=bool(row["redirect_uri_provided_explicitly"]),
            resource=row["resource"],
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        now = time.time()
        code_hash = sha256_hex(authorization_code.code)
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE auth_codes
                SET used = 1
                WHERE code_hash = ? AND client_id = ? AND used = 0 AND expires_at >= ?
                """,
                (code_hash, client.client_id, now),
            )
            if cur.rowcount != 1:
                raise TokenError(
                    error="invalid_grant",
                    error_description="Authorization code is invalid, expired, or already used.",
                )

            raw_access = secrets.token_urlsafe(32)
            raw_refresh = secrets.token_urlsafe(32)
            scopes = [STATS_READ_SCOPE]
            resource = authorization_code.resource or self.resource_url

            conn.execute(
                """
                INSERT INTO access_tokens (token_hash, client_id, scopes_json, resource, expires_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    sha256_hex(raw_access),
                    client.client_id,
                    json.dumps(scopes),
                    resource,
                    now + ACCESS_TOKEN_TTL_SECONDS,
                ),
            )
            conn.execute(
                """
                INSERT INTO refresh_tokens (
                    token_hash, client_id, scopes_json, resource, expires_at, revoked
                ) VALUES (?, ?, ?, ?, ?, 0)
                """,
                (
                    sha256_hex(raw_refresh),
                    client.client_id,
                    json.dumps(scopes),
                    resource,
                    now + REFRESH_TOKEN_TTL_SECONDS,
                ),
            )

        return OAuthToken(
            access_token=raw_access,
            token_type="Bearer",
            expires_in=ACCESS_TOKEN_TTL_SECONDS,
            scope=" ".join(scopes),
            refresh_token=raw_refresh,
        )

    # --- Refresh token rotation ---

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        token_hash = sha256_hex(refresh_token)
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM refresh_tokens
                WHERE token_hash = ? AND client_id = ? AND revoked = 0
                """,
                (token_hash, client.client_id),
            ).fetchone()
        if row is None:
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=str(row["client_id"]),
            scopes=json.loads(str(row["scopes_json"])),
            expires_at=int(float(row["expires_at"])),
            resource=row["resource"],
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        now = time.time()
        old_hash = sha256_hex(refresh_token.token)
        effective_scopes = [STATS_READ_SCOPE]
        if scopes and any(s != STATS_READ_SCOPE for s in scopes):
            raise TokenError(
                error="invalid_scope",
                error_description=f"Only scope '{STATS_READ_SCOPE}' is supported.",
            )

        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE refresh_tokens
                SET revoked = 1
                WHERE token_hash = ? AND client_id = ? AND revoked = 0 AND expires_at >= ?
                """,
                (old_hash, client.client_id, now),
            )
            if cur.rowcount != 1:
                raise TokenError(
                    error="invalid_grant",
                    error_description="Refresh token is invalid, expired, or already rotated.",
                )

            raw_access = secrets.token_urlsafe(32)
            raw_refresh = secrets.token_urlsafe(32)
            resource = refresh_token.resource or self.resource_url

            conn.execute(
                """
                INSERT INTO access_tokens (token_hash, client_id, scopes_json, resource, expires_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    sha256_hex(raw_access),
                    client.client_id,
                    json.dumps(effective_scopes),
                    resource,
                    now + ACCESS_TOKEN_TTL_SECONDS,
                ),
            )
            conn.execute(
                """
                INSERT INTO refresh_tokens (
                    token_hash, client_id, scopes_json, resource, expires_at, revoked
                ) VALUES (?, ?, ?, ?, ?, 0)
                """,
                (
                    sha256_hex(raw_refresh),
                    client.client_id,
                    json.dumps(effective_scopes),
                    resource,
                    now + REFRESH_TOKEN_TTL_SECONDS,
                ),
            )

        return OAuthToken(
            access_token=raw_access,
            token_type="Bearer",
            expires_in=ACCESS_TOKEN_TTL_SECONDS,
            scope=" ".join(effective_scopes),
            refresh_token=raw_refresh,
        )

    # --- Access token verification & revocation ---

    async def load_access_token(self, token: str) -> AccessToken | None:
        now = time.time()
        token_hash = sha256_hex(token)
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM access_tokens
                WHERE token_hash = ? AND expires_at >= ?
                """,
                (token_hash, now),
            ).fetchone()
        if row is None:
            return None
        return AccessToken(
            token=token,
            client_id=str(row["client_id"]),
            scopes=json.loads(str(row["scopes_json"])),
            expires_at=int(float(row["expires_at"])),
            resource=row["resource"],
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        token_hash = sha256_hex(token.token)
        with self._connect() as conn:
            conn.execute("DELETE FROM access_tokens WHERE token_hash = ?", (token_hash,))
            conn.execute(
                "UPDATE refresh_tokens SET revoked = 1 WHERE token_hash = ?",
                (token_hash,),
            )

    def revoke_all(self) -> int:
        """Immediately revoke all access tokens, refresh tokens, auth codes, and pending logins."""
        with self._connect() as conn:
            c1 = conn.execute("DELETE FROM access_tokens").rowcount
            c2 = conn.execute("DELETE FROM refresh_tokens").rowcount
            conn.execute("DELETE FROM auth_codes")
            conn.execute("DELETE FROM pending_auth")
        return int(c1 + c2)
