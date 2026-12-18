"""Tests for MetaClient: appsecret_proof, error codes 190/80001, usage headers, retries, log redaction."""

from __future__ import annotations

import logging
from typing import Any

import pytest

from meta_stats.logging_utils import RedactingFilter, redact_text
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


def test_usage_header_over_80_stops_collection() -> None:
    header_val = '{"biz_1": [{"type": "pages", "call_count": 85, "total_cputime": 12, "total_time": 10}]}'
    session = FakeSession(
        [FakeResponse({"data": []}, headers={"X-Business-Use-Case-Usage": header_val})]
    )
    client = MetaClient(
        app_secret="sec",
        default_token="tok",
        session=session,  # type: ignore[arg-type]
        request_interval=0.0,
    )
    with pytest.raises(MetaRateLimitError):
        client.get("page_1/video_reels")
    assert client.rate_limit_stopped is True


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

    assert fake_tok not in caplog.text
    assert fake_secret not in caplog.text
    assert "access_token=***" in caplog.text
