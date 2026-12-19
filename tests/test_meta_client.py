"""Tests for MetaClient: appsecret_proof, error codes 190/80001, usage headers, retries, log redaction."""

from __future__ import annotations

import logging
from typing import Any

import pytest
import requests

from meta_stats.logging_utils import RedactingFilter, RedactingFormatter, redact_text
from meta_stats.meta_client import (
    MetaAPIError,
    MetaClient,
    MetaPermissionError,
    MetaRateLimitError,
    MetaTokenError,
    compute_appsecret_proof,
)


class FakeResponse:
    def __init__(
        self,
        json_data: Any,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
    ) -> None:
        self._json_data = json_data
        self.status_code = status_code
        self.headers = headers or {}
        self.text = str(json_data)

    def json(self) -> Any:
        return self._json_data


class FakeSession:
    def __init__(self, responses: list[FakeResponse]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def get(self, url: str, params: dict[str, Any] | None = None, timeout: float = 30.0) -> FakeResponse:
        self.calls.append({"url": url, "params": dict(params or {}), "timeout": timeout})
        return self.responses.pop(0)


def test_appsecret_proof_attached() -> None:
    session = FakeSession([FakeResponse({"data": []})])
    client = MetaClient(
        app_secret="test_app_secret_123",
        default_token="test_token_xyz",
        session=session,  # type: ignore[arg-type]
        request_interval=0.0,
    )
    client.get("12345/video_reels")

    assert len(session.calls) == 1
    sent_params = session.calls[0]["params"]
    assert sent_params["access_token"] == "test_token_xyz"
    assert sent_params["appsecret_proof"] == compute_appsecret_proof(
        "test_token_xyz", "test_app_secret_123"
    )
    assert session.calls[0]["url"].startswith("https://graph.facebook.com/v27.0/")


def test_error_code_190_raises_token_error() -> None:
    session = FakeSession(
        [
            FakeResponse(
                {"error": {"message": "Invalid OAuth access token.", "code": 190, "error_subcode": 463}},
                status_code=400,
            )
        ]
    )
    client = MetaClient(
        app_secret="sec",
        default_token="tok",
        session=session,  # type: ignore[arg-type]
        request_interval=0.0,
    )
    with pytest.raises(MetaTokenError) as exc_info:
        client.get("me")
    assert exc_info.value.code == 190


def test_error_code_200_raises_permission_error() -> None:
    session = FakeSession(
        [FakeResponse({"error": {"message": "Permissions error", "code": 200}}, status_code=403)]
    )
    client = MetaClient(
        app_secret="sec",
        default_token="tok",
        session=session,  # type: ignore[arg-type]
        request_interval=0.0,
    )
    with pytest.raises(MetaPermissionError) as exc_info:
        client.get("me")
    assert exc_info.value.code == 200


def test_rate_limit_80001_no_retry() -> None:
    session = FakeSession(
        [
            FakeResponse(
                {"error": {"message": "Too many calls to this Page", "code": 80001}},
                status_code=400,
            )
        ]
    )
    client = MetaClient(
        app_secret="sec",
        default_token="tok",
        session=session,  # type: ignore[arg-type]
        request_interval=0.0,
        retry_delays=(0.0, 0.0),
    )
    with pytest.raises(MetaRateLimitError) as exc_info:
        client.get("page_1/video_reels")
    assert exc_info.value.code == 80001
    assert client.rate_limit_stopped is True
    assert len(session.calls) == 1  # Must not retry on 80001


def test_usage_header_over_80_keeps_response_and_stops_next_call() -> None:
    header_val = '{"biz_1": [{"type": "pages", "call_count": 85, "total_cputime": 12, "total_time": 10}]}'
    session = FakeSession(
        [
            FakeResponse({"data": [{"id": "saved"}]}, headers={"X-Business-Use-Case-Usage": header_val}),
            FakeResponse({"data": []}),
        ]
    )
    client = MetaClient(
        app_secret="sec",
        default_token="tok",
        session=session,  # type: ignore[arg-type]
        request_interval=0.0,
    )
    res = client.get("page_1/video_reels")
    assert res == {"data": [{"id": "saved"}]}
    assert client.rate_limit_stopped is True

    with pytest.raises(MetaRateLimitError):
        client.get("page_1/video_reels")
    assert len(session.calls) == 1


def test_network_error_redacts_access_token() -> None:
    class FailingSession:
        def get(self, url: str, params: dict[str, Any] | None = None, timeout: float = 30.0) -> Any:
            raise requests.ConnectionError(
                f"Failed to connect to {url}?access_token=SECRET_NET_TOK_999"
            )

    client = MetaClient(
        app_secret="sec",
        default_token="SECRET_NET_TOK_999",
        session=FailingSession(),  # type: ignore[arg-type]
        request_interval=0.0,
        retry_delays=(),
    )
    with pytest.raises(MetaAPIError) as exc_info:
        client.get("me")
    assert "SECRET_NET_TOK_999" not in str(exc_info.value)
    assert "access_token=***" in str(exc_info.value)


def test_http_5xx_retries_twice_then_succeeds() -> None:
    session = FakeSession(
        [
            FakeResponse({"error": "upstream"}, status_code=503),
            FakeResponse({"error": "upstream"}, status_code=502),
            FakeResponse({"data": [{"id": "ok"}]}, status_code=200),
        ]
    )
    client = MetaClient(
        app_secret="sec",
        default_token="tok",
        session=session,  # type: ignore[arg-type]
        request_interval=0.0,
        retry_delays=(0.0, 0.0),
    )
    res = client.get("page_1/video_reels")
    assert res == {"data": [{"id": "ok"}]}
    assert len(session.calls) == 3


def test_http_5xx_without_retry_fails_at_once() -> None:
    session = FakeSession([FakeResponse({"error": "upstream"}, status_code=500)])
    client = MetaClient(
        app_secret="sec",
        default_token="tok",
        session=session,  # type: ignore[arg-type]
        request_interval=0.0,
        retry_delays=(30.0, 30.0),
    )
    with pytest.raises(MetaAPIError) as exc_info:
        client.get("vid_1/video_insights", retry=False)
    assert exc_info.value.http_status == 500
    assert len(session.calls) == 1


def test_log_redacts_tokens_and_secrets(caplog: pytest.LogCaptureFixture) -> None:
    fake_tok = "FAKE_TOK_9876543210"
    fake_secret = "FAKE_SECRET_ABCDEF"
    raw_url = f"https://graph.facebook.com/v27.0/me?access_token={fake_tok}&client_secret={fake_secret}"
    masked = redact_text(raw_url, secrets=[fake_tok, fake_secret])
    assert fake_tok not in masked
    assert fake_secret not in masked
    assert "access_token=***" in masked
    assert "client_secret=***" in masked

    # Also test RedactingFilter attached to logger
    test_logger = logging.getLogger("test_redaction")
    redactor = RedactingFilter(secrets=[fake_tok, fake_secret])
    caplog.handler.addFilter(redactor)
    try:
        with caplog.at_level(logging.INFO, logger="test_redaction"):
            test_logger.info("Calling %s", raw_url)
    finally:
        caplog.handler.removeFilter(redactor)

    # Also test RedactingFormatter redacting exception tracebacks
    formatter = RedactingFormatter(redactor=redactor, fmt="%(levelname)s %(message)s")
    try:
        raise RuntimeError(f"boom {raw_url}")
    except RuntimeError:
        import sys

        record = test_logger.makeRecord(
            name="test_redaction",
            level=logging.ERROR,
            fn=__file__,
            lno=1,
            msg="Unhandled failure",
            args=(),
            exc_info=sys.exc_info(),
        )
    formatted_tb = formatter.format(record)
    assert fake_tok not in formatted_tb
    assert fake_secret not in formatted_tb
    assert "access_token=***" in formatted_tb


def test_redaction_preserves_meta_error_codes_but_masks_url_code_and_password() -> None:
    err_line = "Meta token error (code=190, subcode=463) and error_code=4"
    assert redact_text(err_line) == err_line

    cb_url = "https://claude.ai/api/mcp/auth_callback?code=secret_auth_code_123&state=xyz"
    masked_cb = redact_text(cb_url)
    assert "secret_auth_code_123" not in masked_cb
    assert "?code=***&state=xyz" in masked_cb

    pw_url = "https://example.invalid/login?user=a&password=my_secret_pw"
    masked_pw = redact_text(pw_url)
    assert "my_secret_pw" not in masked_pw
    assert "&password=***" in masked_pw


def test_low_usage_logged_at_debug_high_usage_at_info(caplog: pytest.LogCaptureFixture) -> None:
    low = '{"biz_1": [{"type": "pages", "call_count": 1, "total_cputime": 1, "total_time": 1}]}'
    high = '{"biz_1": [{"type": "pages", "call_count": 60, "total_cputime": 1, "total_time": 1}]}'
    session = FakeSession(
        [
            FakeResponse({"data": []}, headers={"X-Business-Use-Case-Usage": low}),
            FakeResponse({"data": []}, headers={"X-Business-Use-Case-Usage": high}),
        ]
    )
    client = MetaClient(
        app_secret="sec",
        default_token="tok",
        session=session,  # type: ignore[arg-type]
        request_interval=0.0,
    )
    with caplog.at_level(logging.INFO, logger="meta_stats.meta_client"):
        client.get("page_1/video_reels")
        assert not [r for r in caplog.records if "Usage" in r.getMessage()]
        client.get("page_1/video_reels")
    usage = [r for r in caplog.records if "Usage" in r.getMessage()]
    assert len(usage) == 1 and usage[0].levelno == logging.INFO
    assert client.rate_limit_stopped is False
