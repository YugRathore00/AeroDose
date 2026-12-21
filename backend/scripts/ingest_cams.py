"""Manual CLI entrypoint for ingesting one CAMS Global forecast cycle.

Usage examples (from ``backend/``):
    python scripts/ingest_cams.py --auto-latest --dry-run
    python scripts/ingest_cams.py --auto-latest
    python scripts/ingest_cams.py --reference-time 2026-12-18T00:00:00Z --dry-run
    python scripts/ingest_cams.py --reference-time 2026-12-18T00:00:00Z

Exit codes:
    0  Success, skipped (already ready & verified), or dry-run OK
    1  Upstream / ADS / unexpected error
    2  Lock contention, invalid arguments, or missing credentials
    3  Archive, NetCDF structural validation, or integrity failure

Do NOT schedule automatically from this script; scheduling belongs to a later milestone.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import sys

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings
from app.services.cams_ingestion import (
    CamsArchiveError,
    CamsCredentialsError,
    CamsLockError,
    CamsValidationError,
    ingest_cams_cycle,
    select_latest_eligible_cycle,
)
from app.services.cams_storage import CamsStorageError


def _default_reference_time_utc() -> str:
    """Return yesterday's 00:00 UTC cycle (conservative default for NRT latency)."""
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return yesterday.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    settings = get_settings()
    parser = argparse.ArgumentParser(
        description="Manually ingest one full-global CAMS Global PM2.5 forecast cycle into cams_meta.db."
    )
    parser.add_argument(
        "--reference-time",
        default=None,
        help="Explicit forecast reference time in ISO-8601 UTC (00:00 or 12:00 UTC). "
        "Mutually exclusive with --auto-latest.",
    )
    parser.add_argument(
        "--auto-latest",
        action="store_true",
        help="Deterministically select the newest 00Z/12Z cycle past the publication-delay buffer.",
    )
    parser.add_argument(
        "--publication-delay-hours",
        type=int,
        default=settings.cams_publication_delay_hours,
        help="Minimum hours after cycle initialization before --auto-latest selects it "
        f"(default: {settings.cams_publication_delay_hours}).",
    )
    parser.add_argument(
        "--min-reference-time",
        default=None,
        help="Optional ISO-8601 UTC lower bound for --auto-latest; exits without ADS request "
        "if no eligible cycle meets it.",
    )
    parser.add_argument("--lead-hours-min", type=int, default=0, help="Minimum lead hour (default: 0).")
    parser.add_argument(
        "--lead-hours-max",
        type=int,
        default=settings.cams_lead_hours_max,
        help=f"Maximum lead hour inclusive (default: {settings.cams_lead_hours_max}).",
    )
    parser.add_argument("--lead-step-hours", type=int, default=1, help="Lead-time step in hours (default: 1).")
    parser.add_argument(
        "--db-path",
        type=Path,
        default=settings.cams_db_path,
        help=f"Path to CAMS metadata SQLite DB (default: {settings.cams_db_path}).",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=settings.cams_data_dir,
        help=f"Directory for immutable NetCDF files (default: {settings.cams_data_dir}).",
    )
    parser.add_argument(
        "--retention-days",
        type=int,
        default=settings.cams_retention_days,
        help=f"Days to retain older ready cycles after success/skip (0 disables; default: {settings.cams_retention_days}).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate arguments, request schema, and ADS credential presence without calling ADS.",
    )
    return parser.parse_args(argv)


def resolve_target_reference_time(
    args: argparse.Namespace,
    *,
    now_utc: datetime | None = None,
) -> str:
    """Resolve explicit ``--reference-time`` or deterministic ``--auto-latest`` cycle."""
    if args.auto_latest and args.reference_time is not None:
        raise ValueError("--auto-latest and --reference-time cannot be used together.")

    if args.auto_latest:
        selected = select_latest_eligible_cycle(
            now_utc or datetime.now(timezone.utc),
            publication_delay_hours=args.publication_delay_hours,
            min_reference_time_utc=args.min_reference_time,
        )
        if selected is None:
            raise ValueError(
                "No eligible CAMS forecast cycle satisfies the configured publication-delay "
                f"buffer ({args.publication_delay_hours}h) and minimum reference time."
            )
        return selected

    if args.reference_time is not None:
        return args.reference_time

    return _default_reference_time_utc()


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    args = parse_args(argv)

    try:
        target_ref_time = resolve_target_reference_time(args)
        result = ingest_cams_cycle(
            forecast_reference_time_utc=target_ref_time,
            db_path=args.db_path,
            data_dir=args.data_dir,
            lead_hours_min=args.lead_hours_min,
            lead_hours_max=args.lead_hours_max,
            lead_step_hours=args.lead_step_hours,
            dry_run=args.dry_run,
            retention_days=args.retention_days,
        )
    except (ValueError, CamsCredentialsError, CamsLockError) as exc:
        logging.error("Configuration / lock / credential error: %s", exc)
        return 2
    except (CamsArchiveError, CamsValidationError, CamsStorageError) as exc:
        logging.error("Archive / validation / storage error: %s", exc)
        return 3
    except Exception as exc:
        logging.error("CAMS ingestion failed: %s", exc)
        return 1

    print(
        json.dumps(
            {
                "status": result.status,
                "cycle_id": result.cycle_id,
                "run_id": result.run_id,
                "forecast_reference_time_utc": result.forecast_reference_time_utc,
                "relative_path": result.relative_path,
                "ads_request_id": result.ads_request_id,
                "file_bytes": result.file_bytes,
                "file_sha256": result.file_sha256,
                "duration_seconds": result.duration_seconds,
                "warnings": list(result.warnings),
                "message": result.message,
                "retention": result.retention_report,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
