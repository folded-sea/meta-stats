"""Logging setup with weekly rotation and automatic token/secret redaction."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

_SENSITIVE_PARAM_RE = re.compile(
    r"\b((?:access_token|refresh_token|appsecret_proof|client_secret|input_token|fb_exchange_token)=)([^&\s\"']+)",
    re.IGNORECASE,
)
_URL_ONLY_SENSITIVE_PARAM_RE = re.compile(
    r"([?&](?:code|password)=)([^&\s\"']+)",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"(Bearer\s+)([A-Za-z0-9._\-]+)", re.IGNORECASE)
_META_TOKEN_RE = re.compile(r"\bEAA[A-Za-z0-9]{10,}\b")


def redact_text(text: str, secrets: Iterable[str] = ()) -> str:
    """Mask query-string tokens, Bearer headers, Meta EAA tokens, and explicit secrets."""
    result = _SENSITIVE_PARAM_RE.sub(r"\1***", text)
    result = _URL_ONLY_SENSITIVE_PARAM_RE.sub(r"\1***", result)
    result = _BEARER_RE.sub(r"\1***", result)
    result = _META_TOKEN_RE.sub("***", result)
    for secret in secrets:
        if secret and len(secret) >= 4:
            result = result.replace(secret, "***")
    return result


class RedactingFilter(logging.Filter):
    """Logging filter that redacts tokens and secrets from log records."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self.secrets: list[str] = [s for s in secrets if s]

    def add_secrets(self, secrets: Iterable[str]) -> None:
        for s in secrets:
            if s and s not in self.secrets:
                self.secrets.append(s)

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        redacted = redact_text(message, self.secrets)
        record.msg = redacted
        record.args = ()
        if record.exc_text:
            record.exc_text = redact_text(record.exc_text, self.secrets)
        return True


class RedactingFormatter(logging.Formatter):
    """Formatter that redacts the entire formatted output, including tracebacks."""

    def __init__(
        self,
        redactor: RedactingFilter,
        fmt: str | None = None,
        datefmt: str | None = None,
    ) -> None:
        super().__init__(fmt=fmt, datefmt=datefmt)
        self._redactor = redactor

    def format(self, record: logging.LogRecord) -> str:
        formatted = super().format(record)
        return redact_text(formatted, self._redactor.secrets)


def setup_logging(
    log_file: Path | None = None,
    secrets: Iterable[str] = (),
    level: int = logging.INFO,
) -> RedactingFilter:
    """Configure root logger with stderr handler and optional weekly rotating file handler."""
    root = logging.getLogger()
    root.setLevel(level)

    for handler in list(root.handlers):
        root.removeHandler(handler)

    redactor = RedactingFilter(secrets=secrets)
    formatter = RedactingFormatter(
        redactor=redactor,
        fmt="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
    )

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    stream_handler.addFilter(redactor)
    root.addHandler(stream_handler)

    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = TimedRotatingFileHandler(
            filename=str(log_file),
            when="W0",
            interval=1,
            backupCount=8,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        file_handler.addFilter(redactor)
        root.addHandler(file_handler)

    return redactor
