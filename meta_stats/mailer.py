"""SMTP email delivery for alerts and daily CSV reports."""

from __future__ import annotations

import logging
import smtplib
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

from meta_stats.config import Config
from meta_stats.logging_utils import redact_text
from meta_stats.report import ReportSummary

logger = logging.getLogger(__name__)


def _write_alert_fallback(reports_dir: Path, subject: str, body: str, error: str) -> None:
    """Write alert details to reports/ALERT.txt if SMTP delivery fails."""
    try:
        reports_dir.mkdir(parents=True, exist_ok=True)
        alert_file = reports_dir / "ALERT.txt"
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with alert_file.open("a", encoding="utf-8") as handle:
            handle.write(f"[{ts}] {subject}\n")
            handle.write(f"SMTP error: {error}\n")
            handle.write(f"{body}\n")
            handle.write("-" * 60 + "\n")
    except OSError as exc:
        logger.error("Failed writing fallback ALERT.txt: %s", exc)


def _send_smtp(config: Config, msg: EmailMessage) -> None:
    if config.smtp_port == 465:
        with smtplib.SMTP_SSL(config.smtp_host, config.smtp_port, timeout=30) as server:
            if config.smtp_user and config.smtp_password:
                server.login(config.smtp_user, config.smtp_password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=30) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            if config.smtp_user and config.smtp_password:
                server.login(config.smtp_user, config.smtp_password)
            server.send_message(msg)


def send_alert_email(
    config: Config,
    *,
    subject: str,
    alerts: list[str],
    reports_dir: Path,
) -> bool:
    """Send an alert email (secrets redacted). Falls back to ALERT.txt on SMTP failure."""
    if not alerts:
        return True

    secrets = config.secret_values()
    safe_subject = redact_text(subject, secrets=secrets)
    safe_lines = [f"- {redact_text(item, secrets=secrets)}" for item in alerts]
    body = "Meta Stats detected the following alert(s):\n\n" + "\n".join(safe_lines) + "\n"

    if not config.smtp_host or not config.mail_from or not config.mail_to:
        logger.warning("SMTP not configured; logging alert only: %s | %s", safe_subject, "; ".join(safe_lines))
        return False

    msg = EmailMessage()
    msg["Subject"] = safe_subject
    msg["From"] = config.mail_from
    msg["To"] = config.mail_to
    msg.set_content(body)

    try:
        _send_smtp(config, msg)
        logger.info("Sent alert email: %s", safe_subject)
        return True
    except (smtplib.SMTPException, OSError) as exc:
        err = redact_text(str(exc), secrets=secrets)
        logger.error("Failed sending alert email (%s): %s", safe_subject, err)
        _write_alert_fallback(reports_dir, safe_subject, body, err)
        return False


def format_daily_report_body(
    summary: ReportSummary,
    errors: list[str],
    secrets: list[str] | None = None,
) -> str:
    """Build a concise 3-4 line plain-text body for the daily report email."""
    secrets = secrets or []
    line1 = (
        f"Date: {summary.snapshot_date} | Videos: {summary.total_videos} "
        f"(FB: {summary.fb_videos}, IG: {summary.ig_videos})"
    )

    if summary.top_delta_videos:
        top_parts = [
            f"[{v['platform']}] {v['caption'] or v['video_id']} (+{v['plays_delta_1d']})"
            for v in summary.top_delta_videos
        ]
        line2 = "Top new plays today: " + " | ".join(top_parts)
    else:
        line2 = "Top new plays today: N/A (need at least 2 consecutive days of snapshots)"

    if errors:
        safe_errs = [redact_text(e, secrets=secrets) for e in errors[:3]]
        line3 = f"Errors ({len(errors)}): " + "; ".join(safe_errs)
    else:
        line3 = "Errors: None"

    return f"{line1}\n{line2}\n{line3}\n"


def send_daily_report_email(
    config: Config,
    *,
    summary: ReportSummary,
    errors: list[str],
    reports_dir: Path,
) -> bool:
    """Send daily CSV report as an email attachment when REPORT_EMAIL=on."""
    if not config.report_email or not config.smtp_host or not config.mail_from or not config.mail_to:
        logger.info("Daily report email disabled or SMTP not configured; skipping")
        return False

    secrets = config.secret_values()
    subject = f"[meta-stats] Daily Video Report ({summary.snapshot_date})"
    body = format_daily_report_body(summary, errors, secrets=secrets)

    if not config.smtp_host or not config.mail_from or not config.mail_to:
        err = "SMTP configuration incomplete"
        logger.error("Cannot send daily report email: %s", err)
        _write_alert_fallback(reports_dir, subject, body, err)
        return False

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = config.mail_from
    msg["To"] = config.mail_to
    msg.set_content(body)

    csv_bytes = summary.csv_path.read_bytes()
    msg.add_attachment(
        csv_bytes,
        maintype="text",
        subtype="csv",
        filename=summary.csv_path.name,
    )

    try:
        _send_smtp(config, msg)
        logger.info("Sent daily report email with attachment %s", summary.csv_path.name)
        return True
    except (smtplib.SMTPException, OSError) as exc:
        err = redact_text(str(exc), secrets=secrets)
        logger.error("Failed sending daily report email: %s", err)
        _write_alert_fallback(reports_dir, subject, body, err)
        return False
