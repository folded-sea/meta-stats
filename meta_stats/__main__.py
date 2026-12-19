"""CLI entrypoint: python -m meta_stats [--once | --report | --check-token]."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from meta_stats.collect_fb import collect_fb_reels
from meta_stats.collect_ig import collect_ig_reels
from meta_stats.config import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_DB_PATH,
    DEFAULT_LOG_FILE,
    DEFAULT_REPORTS_DIR,
    DEFAULT_UTM_MAP_PATH,
    REQUIRED_FOR_CHECK_TOKEN,
    REQUIRED_FOR_ONCE,
    ConfigError,
    load_config,
)
from meta_stats.logging_utils import redact_text, setup_logging
from meta_stats.mailer import send_alert_email, send_daily_report_email
from meta_stats.meta_client import (
    MetaAPIError,
    MetaClient,
    MetaPermissionError,
    MetaRateLimitError,
    MetaTokenError,
)
from meta_stats.report import generate_report
from meta_stats.store import Store
from meta_stats.token import (
    check_token,
    refresh_token,
    resolve_page_and_ig,
    should_refresh_token,
)
from meta_stats.umami import UmamiError, collect_umami_cumulative, collect_umami_daily

logger = logging.getLogger(__name__)
PACIFIC_TZ = ZoneInfo("America/Los_Angeles")


def _pacific_today() -> str:
    return datetime.now(PACIFIC_TZ).strftime("%Y-%m-%d")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="meta-stats",
        description="Collect daily stats for each of your Facebook Page and Instagram Reels into SQLite and write one CSV row per Reel. Website visits from Umami are an optional add-on.",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true", help="Run full collection and generate report")
    mode.add_argument("--report", action="store_true", help="Generate CSV report from SQLite only")
    mode.add_argument("--check-token", action="store_true", help="Inspect Meta token status")

    parser.add_argument("--config", type=Path, default=None, help=f"Path to config.env (default: {DEFAULT_CONFIG_PATH})")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help=f"Path to SQLite DB (default: {DEFAULT_DB_PATH})")
    parser.add_argument("--reports-dir", type=Path, default=DEFAULT_REPORTS_DIR, help=f"Reports output dir (default: {DEFAULT_REPORTS_DIR})")
    parser.add_argument(
        "--utm-map",
        type=Path,
        default=None,
        help=f"Path to utm_map.csv (default: UTM_MAP_PATH from config, else {DEFAULT_UTM_MAP_PATH})",
    )
    parser.add_argument("--log-file", type=Path, default=DEFAULT_LOG_FILE, help=f"Path to rotating log file (default: {DEFAULT_LOG_FILE})")
    parser.add_argument("--date", type=str, default=None, help="Override snapshot date (YYYY-MM-DD in Pacific time)")
    return parser


def cmd_check_token(args: argparse.Namespace) -> int:
    config = load_config(args.config, required_keys=REQUIRED_FOR_CHECK_TOKEN)
    setup_logging(log_file=None, secrets=config.secret_values())
    client = MetaClient(
        app_secret=config.meta_app_secret,
        default_token=config.meta_token,
        request_interval=0.0,
    )
    status = check_token(client, config)
    exp_str = (
        datetime.fromtimestamp(status.expires_at, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if status.expires_at > 0
        else "never"
    )
    data_exp_str = (
        datetime.fromtimestamp(status.data_access_expires_at, tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        if status.data_access_expires_at > 0
        else "never"
    )
    print(f"is_valid: {status.is_valid}")
    print(f"type: {status.token_type or 'unknown'}")
    print(f"expires_at: {exp_str}")
    if status.days_until_expiry is not None:
        print(f"days_until_expiry: {status.days_until_expiry:.1f}")
    print(f"data_access_expires_at: {data_exp_str}")
    if status.days_until_data_access_expiry is not None:
        print(f"days_until_data_access_expiry: {status.days_until_data_access_expiry:.1f}")
    print(f"scopes: {', '.join(status.scopes)}")
    if status.alerts:
        for alert in status.alerts:
            print(f"ALERT: {alert}")
        return 1
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    setup_logging(log_file=None)
    snapshot_date = args.date or _pacific_today()
    website_ids: list[str] | None = None
    utm_map = args.utm_map or DEFAULT_UTM_MAP_PATH
    if args.config and args.config.exists():
        cfg = load_config(args.config, required_keys=())
        website_ids = cfg.umami_website_ids or None
        utm_map = args.utm_map or cfg.utm_map_path
    with Store(args.db) as store:
        if utm_map.exists():
            store.import_utm_map(utm_map)
        summary = generate_report(
            store,
            snapshot_date=snapshot_date,
            reports_dir=args.reports_dir,
            website_ids=website_ids,
        )
    logger.info(
        "Generated report %s (%d videos: FB=%d, IG=%d)",
        summary.csv_path,
        summary.total_videos,
        summary.fb_videos,
        summary.ig_videos,
    )
    return 0


def cmd_once(args: argparse.Namespace) -> int:
    config = load_config(args.config, required_keys=REQUIRED_FOR_ONCE)
    redactor = setup_logging(log_file=args.log_file, secrets=config.secret_values())
    snapshot_date = args.date or _pacific_today()
    now_utc = datetime.now(timezone.utc)

    alerts: list[str] = []
    errors: list[str] = []
    extra_notes: dict[tuple[str, str], list[str]] = {}
    videos_ok = 0
    videos_failed = 0
    umami_failed = False

    client = MetaClient(
        app_secret=config.meta_app_secret,
        default_token=config.meta_token,
    )

    with Store(args.db) as store:
        # Alert #5: > 26 hours since last successful run
        last_ok = store.last_successful_run_time()
        if last_ok is not None:
            gap_hours = (now_utc - last_ok).total_seconds() / 3600.0
            if gap_hours > 26.0:
                alerts.append(
                    f"No successful run for {gap_hours:.1f} hours (last success: {last_ok.strftime('%Y-%m-%dT%H:%M:%SZ')})"
                )

        run_id = store.start_run()
        fatal_error = False

        try:
            # Alert #1: debug_token validity & 14-day expiry check
            token_status = check_token(client, config, now=now_utc)
            if token_status.alerts:
                alerts.extend(token_status.alerts)

            # Auto-refresh every 30 days (Alert #3 on failure)
            if should_refresh_token(config, token_status=token_status, now=now_utc):
                try:
                    new_token = refresh_token(client, config, now=now_utc)
                    redactor.add_secrets([new_token])
                except MetaAPIError as exc:
                    msg = f"Meta token auto-refresh failed: {exc}"
                    logger.error(msg)
                    alerts.append(msg)
                    errors.append(msg)

            # Resolve Page token & IG user ID (Plan A)
            page_token, ig_user_id = resolve_page_and_ig(client, config)
            redactor.add_secrets([page_token])

            # Collect Facebook Page Reels
            fb_res = collect_fb_reels(
                client,
                store,
                page_id=config.fb_page_id,
                page_token=page_token,
                snapshot_date=snapshot_date,
                now=now_utc,
            )
            videos_ok += fb_res.videos_ok
            videos_failed += fb_res.videos_failed
            errors.extend(fb_res.errors)
            for vid, notes in fb_res.video_notes.items():
                extra_notes[("fb", vid)] = notes

            # Alert #4: FB returned 0 videos when previous snapshot had videos
            if fb_res.videos_found == 0 and not fb_res.rate_limited:
                prev_fb = store.previous_platform_video_count("fb", snapshot_date)
                if prev_fb > 0:
                    alerts.append(
                        f"Facebook returned 0 videos today (previous snapshot had {prev_fb})"
                    )

            # Collect Instagram Reels
            if ig_user_id and not client.rate_limit_stopped:
                ig_res = collect_ig_reels(
                    client,
                    store,
                    ig_user_id=ig_user_id,
                    access_token=config.meta_token,
                    snapshot_date=snapshot_date,
                    now=now_utc,
                )
                videos_ok += ig_res.videos_ok
                videos_failed += ig_res.videos_failed
                errors.extend(ig_res.errors)
                for vid, notes in ig_res.video_notes.items():
                    extra_notes[("ig", vid)] = notes

                # Alert #4: IG returned 0 videos when previous snapshot had videos
                if ig_res.videos_found == 0 and not ig_res.rate_limited:
                    prev_ig = store.previous_platform_video_count("ig", snapshot_date)
                    if prev_ig > 0:
                        alerts.append(
                            f"Instagram returned 0 videos today (previous snapshot had {prev_ig})"
                        )
            elif not ig_user_id:
                logger.warning("IG_USER_ID not configured and not returned by page lookup; skipping IG")

        except (MetaTokenError, MetaPermissionError) as exc:
            # Alert #2: error code 190 (invalid token) or 10/200 (permission)
            fatal_error = True
            msg = str(exc)
            logger.error("Fatal Meta auth/permission error: %s", msg)
            alerts.append(msg)
            errors.append(msg)
        except MetaRateLimitError as exc:
            msg = f"Meta rate limit reached; stopping collection: {exc}"
            logger.warning(msg)
            errors.append(msg)
        except Exception as exc:
            fatal_error = True
            safe_exc = redact_text(str(exc), secrets=redactor.secrets)
            msg = f"Unexpected error during Meta collection: {safe_exc}"
            logger.exception("Unexpected error during Meta collection")
            errors.append(msg)

        # Import UTM mapping (best-effort)
        utm_map = args.utm_map or config.utm_map_path
        if utm_map.exists():
            store.import_utm_map(utm_map)

        # Collect Umami daily snapshots + cumulative publish->report ranges (optional; never blocks Meta data)
        if not fatal_error and config.umami_enabled:
            try:
                umami_rows = collect_umami_daily(
                    store,
                    umami_url=config.umami_url,
                    api_key=config.umami_api_key,
                    website_ids=config.umami_website_ids,
                    snapshot_date=snapshot_date,
                )
                utm_start_dates: set[str] = set()
                for video in store.get_all_videos():
                    if not video["utm_content"]:
                        continue
                    pub_raw = video["published_at"]
                    if pub_raw:
                        text = str(pub_raw).strip()
                        if text.endswith("Z"):
                            text = text[:-1] + "+00:00"
                        try:
                            pub_pac = datetime.fromisoformat(text).astimezone(PACIFIC_TZ)
                            utm_start_dates.add(pub_pac.date().isoformat())
                            continue
                        except ValueError:
                            pass
                    utm_start_dates.add(snapshot_date)

                range_rows = 0
                if utm_start_dates:
                    range_rows = collect_umami_cumulative(
                        store,
                        umami_url=config.umami_url,
                        api_key=config.umami_api_key,
                        website_ids=config.umami_website_ids,
                        start_dates=utm_start_dates,
                        snapshot_date=snapshot_date,
                    )
                logger.info(
                    "Collected %d Umami daily rows and %d cumulative range rows",
                    umami_rows,
                    range_rows,
                )
            except UmamiError as exc:
                umami_failed = True
                safe_exc = redact_text(str(exc), secrets=redactor.secrets)
                msg = f"umami_error: {safe_exc}"
                logger.error("Umami collection failed: %s", safe_exc)
                errors.append(msg)
                # Alert #6: Umami failed 2 consecutive days
                if store.previous_run_had_umami_failure(run_id):
                    alerts.append(f"Umami API failed for 2 consecutive runs: {safe_exc}")
        elif not fatal_error:
            logger.info("Umami not configured; skipping Umami collection")

        # Always generate report if we didn't crash fatally before collecting
        summary = None
        if not fatal_error:
            summary = generate_report(
                store,
                snapshot_date=snapshot_date,
                reports_dir=args.reports_dir,
                extra_notes=extra_notes,
                website_ids=config.umami_website_ids or None,
            )

        status = "failed" if fatal_error else "success"
        safe_errors = [redact_text(e, secrets=redactor.secrets) for e in errors]
        error_summary = "; ".join(safe_errors)[:1000] if safe_errors else None
        store.finish_run(
            run_id,
            status=status,
            videos_ok=videos_ok,
            videos_failed=videos_failed,
            error_summary=error_summary,
        )

        logger.info(
            "Run %d finished: status=%s videos_ok=%d videos_failed=%d meta_requests=%d umami_failed=%s",
            run_id,
            status,
            videos_ok,
            videos_failed,
            client.request_count,
            umami_failed,
        )

    if alerts:
        send_alert_email(
            config,
            subject=f"[meta-stats] Alert ({snapshot_date})",
            alerts=alerts,
            reports_dir=args.reports_dir,
        )

    if not fatal_error and summary is not None:
        send_daily_report_email(
            config,
            summary=summary,
            errors=errors,
            reports_dir=args.reports_dir,
        )

    return 1 if fatal_error else 0


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.check_token:
            return cmd_check_token(args)
        if args.report:
            return cmd_report(args)
        if args.once:
            return cmd_once(args)
        return 2
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
