"""Meta Graph API v27.0 client with appsecret_proof, rate-limit guards, and retries."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from typing import Any
from urllib.parse import urlencode

import requests

from meta_stats.logging_utils import redact_text

logger = logging.getLogger(__name__)

GRAPH_API_VERSION = "v27.0"
GRAPH_BASE_URL = f"https://graph.facebook.com/{GRAPH_API_VERSION}"

RATE_LIMIT_ERROR_CODES = frozenset({4, 17, 32, 613, 80001, 80002})
TOKEN_ERROR_CODES = frozenset({190})
PERMISSION_ERROR_CODES = frozenset({10, 200})


class MetaAPIError(Exception):
    """Generic Meta Graph API error."""

    def __init__(
        self,
        message: str,
        code: int | None = None,
        subcode: int | None = None,
        http_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.subcode = subcode
        self.http_status = http_status


class MetaRateLimitError(MetaAPIError):
    """Raised when Meta returns a rate-limit error code or usage header > 80%."""


class MetaTokenError(MetaAPIError):
    """Raised when Meta returns error code 190 (invalid/expired token)."""


class MetaPermissionError(MetaAPIError):
    """Raised when Meta returns error code 10 or 200 (missing permission)."""


def compute_appsecret_proof(access_token: str, app_secret: str) -> str:
    """Compute HMAC-SHA256 appsecret_proof required by Meta App Secret enforcement."""
    return hmac.new(
        app_secret.encode("utf-8"),
        access_token.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def parse_usage_header(raw_header: str | None) -> float:
    """Parse X-App-Usage or X-Business-Use-Case-Usage and return max percentage."""
    if not raw_header:
        return 0.0
    try:
        parsed = json.loads(raw_header)
    except (ValueError, TypeError):
        return 0.0

    max_pct = 0.0
    if isinstance(parsed, dict):
        for key, value in parsed.items():
            if key in ("call_count", "total_cputime", "total_time") and isinstance(
                value, (int, float)
            ):
                max_pct = max(max_pct, float(value))
            elif isinstance(value, list):
                for entry in value:
                    if isinstance(entry, dict):
                        for metric_key in ("call_count", "total_cputime", "total_time"):
                            val = entry.get(metric_key)
                            if isinstance(val, (int, float)):
                                max_pct = max(max_pct, float(val))
    return max_pct


class MetaClient:
    """HTTP client for Meta Graph API v27.0."""

    def __init__(
        self,
        app_secret: str,
        default_token: str,
        session: requests.Session | None = None,
        request_interval: float = 1.0,
        retry_delays: tuple[float, ...] = (10.0, 60.0),
        timeout: float = 30.0,
        usage_stop_threshold: float = 80.0,
        usage_notice_threshold: float = 50.0,
    ) -> None:
        self.app_secret = app_secret
        self.default_token = default_token
        self.session = session or requests.Session()
        self.request_interval = request_interval
        self.retry_delays = retry_delays
        self.timeout = timeout
        self.usage_stop_threshold = usage_stop_threshold
        # Usage below this is logged at DEBUG only; at or above it, INFO; above the stop threshold, WARNING.
        self.usage_notice_threshold = usage_notice_threshold

        self.request_count = 0
        self.rate_limit_stopped = False
        self.last_business_usage: str | None = None
        self.last_app_usage: str | None = None
        self._last_request_ts: float | None = None

    def _throttle(self) -> None:
        if self.request_interval <= 0 or self._last_request_ts is None:
            return
        elapsed = time.monotonic() - self._last_request_ts
        remaining = self.request_interval - elapsed
        if remaining > 0:
            time.sleep(remaining)

    def _check_usage_headers(self, headers: Any) -> None:
        buc_header = headers.get("X-Business-Use-Case-Usage")
        app_header = headers.get("X-App-Usage")

        if buc_header:
            self.last_business_usage = buc_header
            buc_pct = parse_usage_header(buc_header)
            logger.log(
                logging.INFO if buc_pct >= self.usage_notice_threshold else logging.DEBUG,
                "Meta X-Business-Use-Case-Usage max=%.1f%% raw=%s",
                buc_pct,
                buc_header,
            )
            if buc_pct > self.usage_stop_threshold:
                self.rate_limit_stopped = True
                logger.warning(
                    "X-Business-Use-Case-Usage reached %.1f%% (> %.1f%%); will stop before next request",
                    buc_pct,
                    self.usage_stop_threshold,
                )

        if app_header:
            self.last_app_usage = app_header
            app_pct = parse_usage_header(app_header)
            logger.log(
                logging.INFO if app_pct >= self.usage_notice_threshold else logging.DEBUG,
                "Meta X-App-Usage max=%.1f%% raw=%s",
                app_pct,
                app_header,
            )
            if app_pct > self.usage_stop_threshold:
                self.rate_limit_stopped = True
                logger.warning(
                    "X-App-Usage reached %.1f%% (> %.1f%%); will stop before next request",
                    app_pct,
                    self.usage_stop_threshold,
                )

    def get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        access_token: str | None = None,
        include_proof: bool = True,
        retry: bool = True,
    ) -> dict[str, Any]:
        """Perform a GET request against Graph API v27.0.

        With retry=False, a network error or an HTTP 5xx fails at once instead of
        waiting through retry_delays: for optional metrics that are not worth the wait.
        """
        if self.rate_limit_stopped:
            raise MetaRateLimitError("Rate limit threshold already exceeded for this run")

        if path.startswith(("http://", "https://")):
            url = path
        else:
            url = f"{GRAPH_BASE_URL}/{path.lstrip('/')}"

        req_params: dict[str, Any] = dict(params or {})
        token = access_token if access_token is not None else self.default_token
        if token and "access_token" not in req_params:
            req_params["access_token"] = token
        if include_proof and req_params.get("access_token") and self.app_secret:
            req_params["appsecret_proof"] = compute_appsecret_proof(
                str(req_params["access_token"]), self.app_secret
            )

        retry_delays = self.retry_delays if retry else ()
        max_attempts = 1 + len(retry_delays)
        for attempt in range(max_attempts):
            self._throttle()
            self._last_request_ts = time.monotonic()
            self.request_count += 1

            logged_url = redact_text(
                f"{url}?{urlencode(req_params)}" if req_params else url,
                secrets=[self.app_secret, self.default_token, token or ""],
            )
            logger.debug("Meta GET %s", logged_url)

            try:
                response = self.session.get(url, params=req_params, timeout=self.timeout)
            except (requests.Timeout, requests.ConnectionError) as exc:
                if attempt < len(retry_delays):
                    delay = retry_delays[attempt]
                    logger.warning(
                        "Meta network error (%s) on %s; retrying in %.0fs",
                        exc.__class__.__name__,
                        logged_url,
                        delay,
                    )
                    time.sleep(delay)
                    continue
                safe_exc = redact_text(
                    str(exc),
                    secrets=[self.app_secret, self.default_token, token or ""],
                )
                raise MetaAPIError(f"Network error after retries: {safe_exc}") from None

            if response.status_code >= 500:
                if attempt < len(retry_delays):
                    delay = retry_delays[attempt]
                    logger.warning(
                        "Meta HTTP %d on %s; retrying in %.0fs",
                        response.status_code,
                        logged_url,
                        delay,
                    )
                    time.sleep(delay)
                    continue
                raise MetaAPIError(
                    f"Meta server error HTTP {response.status_code}",
                    http_status=response.status_code,
                )

            try:
                payload = response.json()
            except ValueError as exc:
                raise MetaAPIError(
                    f"Non-JSON response (HTTP {response.status_code})",
                    http_status=response.status_code,
                ) from exc

            if isinstance(payload, dict) and "error" in payload:
                err = payload["error"]
                code = err.get("code")
                subcode = err.get("error_subcode")
                msg = redact_text(
                    str(err.get("message", "Unknown Meta API error")),
                    secrets=[self.app_secret, self.default_token, token or ""],
                )
                if code in TOKEN_ERROR_CODES:
                    raise MetaTokenError(
                        f"Meta token error (code={code}, subcode={subcode}): {msg}",
                        code=code,
                        subcode=subcode,
                        http_status=response.status_code,
                    )
                if code in PERMISSION_ERROR_CODES:
                    raise MetaPermissionError(
                        f"Meta permission error (code={code}): {msg}",
                        code=code,
                        subcode=subcode,
                        http_status=response.status_code,
                    )
                if code in RATE_LIMIT_ERROR_CODES:
                    self.rate_limit_stopped = True
                    raise MetaRateLimitError(
                        f"Meta rate limit error (code={code}): {msg}",
                        code=code,
                        subcode=subcode,
                        http_status=response.status_code,
                    )
                raise MetaAPIError(
                    f"Meta API error (code={code}, subcode={subcode}): {msg}",
                    code=code,
                    subcode=subcode,
                    http_status=response.status_code,
                )

            self._check_usage_headers(response.headers)
            return payload

        raise MetaAPIError("Unexpected retry loop termination")
