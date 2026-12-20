"""Single-user HTML login page (/login) with CSRF protection, IP lockout, and optional TOTP."""

from __future__ import annotations

import hmac
import html
import logging

from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from meta_stats.mcp.auth import SingleUserOAuthProvider, verify_password, verify_totp

logger = logging.getLogger(__name__)


_INVALID_REQUEST = (
    "<h1>Sign-in request invalid or expired · 授权请求无效或已过期</h1>"
    "<p>Go back to Claude and connect again. · 请返回 Claude 重新发起连接。</p>"
)
_LOCKED = (
    "<h1>Sign-in temporarily locked · 登录已暂时锁定</h1>"
    "<p>Too many failed attempts. Try again in 15 minutes. · 错误次数过多，请 15 分钟后再试。</p>"
)
_LOCKED_NOW = (
    "<h1>Sign-in temporarily locked · 登录已暂时锁定</h1>"
    "<p>5 failed attempts in a row. Try again in 15 minutes. · 连续失败 5 次，请 15 分钟后再试。</p>"
)
_CSRF_FAILED = (
    "<h1>Form check failed (CSRF) · CSRF 校验失败</h1>"
    "<p>Reload the page and try again. · 请刷新页面后重试。</p>"
)


def _client_ip(request: Request) -> str:
    """Return client IP resolved by uvicorn's proxy_headers (never trust raw first XFF)."""
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _render_login_html(
    *,
    req_id: str,
    csrf_token: str,
    require_totp: bool,
    error_message: str = "",
) -> str:
    err_block = (
        f'<p class="err">{html.escape(error_message)}</p>' if error_message else ""
    )
    totp_field = (
        """
        <label for="totp">6-digit code (TOTP) · 6 位验证码</label>
        <input id="totp" name="totp" type="text" inputmode="numeric" pattern="[0-9]{6}" autocomplete="one-time-code" required />
        """
        if require_totp
        else ""
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>meta-stats sign-in · 授权登录</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, sans-serif; max-width: 400px; margin: 48px auto; padding: 0 16px; color: #1f2937; }}
    h1 {{ font-size: 1.25rem; margin-bottom: 8px; }}
    .notice {{ background: #f3f4f6; border-radius: 6px; padding: 12px; font-size: 0.95rem; margin-bottom: 16px; }}
    .err {{ background: #fee2e2; color: #991b1b; border-radius: 6px; padding: 10px; font-size: 0.9rem; }}
    label {{ display: block; font-size: 0.9rem; margin: 12px 0 4px; }}
    input[type=password], input[type=text] {{ width: 100%; box-sizing: border-box; padding: 10px; border: 1px solid #d1d5db; border-radius: 6px; font-size: 1rem; }}
    button {{ width: 100%; margin-top: 18px; padding: 10px; background: #111827; color: #fff; border: 0; border-radius: 6px; font-size: 1rem; cursor: pointer; }}
  </style>
</head>
<body>
  <h1>meta-stats read-only access · 只读授权</h1>
  <div class="notice">claude.ai wants to read your meta-stats data (read-only, scope <code>stats:read</code>).<br />claude.ai 要读取你的 meta-stats 数据（仅只读访问，权限范围：<code>stats:read</code>）。</div>
  {err_block}
  <form method="post" action="/login">
    <input type="hidden" name="req" value="{html.escape(req_id)}" />
    <input type="hidden" name="csrf_token" value="{html.escape(csrf_token)}" />
    <label for="password">Password · 密码</label>
    <input id="password" name="password" type="password" autocomplete="current-password" required autofocus />
    {totp_field}
    <button type="submit">Allow and continue · 允许并继续</button>
  </form>
</body>
</html>
"""


def make_login_handler(provider: SingleUserOAuthProvider):
    """Create Starlette route handler for GET/POST /login."""

    async def login_endpoint(request: Request) -> Response:
        ip = _client_ip(request)
        require_totp = bool(provider.totp_secret)

        if request.method == "GET":
            req_id = request.query_params.get("req", "").strip()
            pending = provider.get_pending_auth(req_id) if req_id else None
            if pending is None:
                return HTMLResponse(
                    _INVALID_REQUEST,
                    status_code=400,
                )
            if provider.is_ip_locked(ip):
                return HTMLResponse(
                    _LOCKED,
                    status_code=429,
                )
            return HTMLResponse(
                _render_login_html(
                    req_id=req_id,
                    csrf_token=str(pending["csrf_token"]),
                    require_totp=require_totp,
                )
            )

        # POST /login
        if provider.is_ip_locked(ip):
            logger.warning("Login rejected: IP is locked")
            return HTMLResponse(
                _LOCKED,
                status_code=429,
            )

        form = await request.form()
        req_id = str(form.get("req") or "").strip()
        csrf_token = str(form.get("csrf_token") or "").strip()
        password = str(form.get("password") or "")
        totp_code = str(form.get("totp") or "")

        pending = provider.get_pending_auth(req_id) if req_id else None
        if pending is None:
            return HTMLResponse(
                _INVALID_REQUEST,
                status_code=400,
            )

        expected_csrf = str(pending["csrf_token"])
        if not csrf_token or not hmac.compare_digest(csrf_token, expected_csrf):
            return HTMLResponse(
                _CSRF_FAILED,
                status_code=403,
            )

        pw_ok = verify_password(password, provider.password_hash)
        totp_ok = verify_totp(totp_code, provider.totp_secret) if require_totp else True

        if not (pw_ok and totp_ok):
            locked_now = provider.record_login_failure(ip)
            logger.warning("Failed login attempt (locked=%s)", locked_now)
            if locked_now:
                return HTMLResponse(
                    _LOCKED_NOW,
                    status_code=429,
                )
            return HTMLResponse(
                _render_login_html(
                    req_id=req_id,
                    csrf_token=expected_csrf,
                    require_totp=require_totp,
                    error_message="Wrong password or code. Try again. · 密码或验证码错误，请重试。",
                ),
                status_code=401,
            )

        provider.clear_login_failures(ip)
        redirect_url = provider.complete_login_and_issue_code(req_id)
        logger.info("Login succeeded; issuing authorization code")
        return RedirectResponse(url=redirect_url, status_code=302)

    return login_endpoint
