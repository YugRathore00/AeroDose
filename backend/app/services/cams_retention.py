"""Safe, lock-coordinated retention pruning for stored CAMS NetCDF cycles (Milestone 7C.1).

Rules:
- Never deletes the newest ``ready`` cycle regardless of age.
- Never deletes ``pending`` cycles or any file not indexed as an expired ``ready`` cycle.
- Always coordinates with ``CamsIngestionLock`` so pruning never races active ingestion.
- Updates SQLite metadata to ``status='pruned'`` BEFORE deleting the file on disk so
  a file is never removed while its database record still reports ``ready``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path

from app.cams_db import (
    DEFAULT_CAMS_DATASET_ID,
    _normalize_utc_iso,
    list_cams_cycles,
    update_cams_cycle_status,
)
from app.services.cams_ingestion import CamsIngestionLock, LOCK_FILENAME
from app.services.cams_storage import CamsStorageManager, UnsafeCamsPathError

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class RetentionReport:
    """Summary returned by ``prune_expired_cams_cycles``."""

    status: str  # "completed" | "disabled"
    retention_days: int | None
    cutoff_utc: str | None
    cycles_inspected: int = 0
    cycles_kept: int = 0
    cycles_pruned: int = 0
    bytes_freed: int = 0
    missing_files: tuple[str, ...] = field(default_factory=tuple)
    errors: tuple[str, ...] = field(default_factory=tuple)


def _parse_utc(raw_ts: str) -> datetime:
    iso = _normalize_utc_iso(raw_ts, field_name="forecast_reference_time_utc")
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def _prune_expired_cams_cycles_unlocked(
    db_path: Path | str,
    storage: CamsStorageManager,
    *,
    retention_days: int,
    cutoff_dt: datetime,
    cutoff_iso: str,
    dataset_id: str,
) -> RetentionReport:
    """Execute retention pruning assuming the caller already holds ``CamsIngestionLock``."""
    # list_cams_cycles orders newest forecast_reference_time_utc DESC, cycle_id DESC.
    ready_cycles = [
        c
        for c in list_cams_cycles(db_path, status="ready")
        if c.get("dataset_id") == dataset_id
    ]

    if not ready_cycles:
        return RetentionReport(
            status="completed",
            retention_days=retention_days,
            cutoff_utc=cutoff_iso,
        )

    # Always keep index 0 (the newest ready cycle), regardless of age.
    kept = 1
    pruned = 0
    bytes_freed = 0
    missing_files: list[str] = []
    errors: list[str] = []

    for cycle in ready_cycles[1:]:
        cycle_id = int(cycle["cycle_id"])
        ref_dt = _parse_utc(cycle["forecast_reference_time_utc"])
        if ref_dt >= cutoff_dt:
            kept += 1
            continue

        rel_path = str(cycle["file_path"])
        try:
            target_path = storage.resolve_safe_path(rel_path)
        except UnsafeCamsPathError as exc:
            errors.append(f"Cycle {cycle_id}: unsafe path skipped ({exc}).")
            kept += 1
            continue

        # Update DB metadata BEFORE deleting file so API never sees a deleted 'ready' cycle.
        try:
            update_cams_cycle_status(
                db_path,
                cycle_id,
                status="pruned",
                error_message=f"Expired by retention policy ({retention_days}d, cutoff={cutoff_iso}).",
            )
        except Exception as exc:
            errors.append(f"Cycle {cycle_id}: failed to mark pruned in DB ({exc}); file kept.")
            kept += 1
            continue

        if not target_path.exists():
            missing_files.append(rel_path)
            pruned += 1
            LOGGER.warning("Pruned cycle %d metadata; file was already missing (%s).", cycle_id, rel_path)
            continue

        try:
            file_size = target_path.stat().st_size
            target_path.unlink()
            bytes_freed += file_size
            pruned += 1
        except OSError as exc:
            errors.append(f"Cycle {cycle_id}: DB marked pruned, but failed to delete {rel_path} ({exc}).")
            update_cams_cycle_status(
                db_path,
                cycle_id,
                status="pruned",
                error_message=(
                    f"Expired by retention policy ({retention_days}d); "
                    f"manual file deletion required for {rel_path}: {exc}"
                ),
            )

    return RetentionReport(
        status="completed",
        retention_days=retention_days,
        cutoff_utc=cutoff_iso,
        cycles_inspected=len(ready_cycles),
        cycles_kept=kept,
        cycles_pruned=pruned,
        bytes_freed=bytes_freed,
        missing_files=tuple(missing_files),
        errors=tuple(errors),
    )


def prune_expired_cams_cycles(
    db_path: Path | str,
    data_dir: Path | str,
    *,
    retention_days: int | None,
    now_utc: datetime | None = None,
    dataset_id: str = DEFAULT_CAMS_DATASET_ID,
    _lock_held: bool = False,
) -> RetentionReport:
    """Prune expired older ``ready`` CAMS cycles under the ingestion lock.

    Passing ``retention_days=None`` or ``retention_days <= 0`` disables pruning cleanly.
    When called from inside ``ingest_cams_cycle()`` (which already holds
    ``CamsIngestionLock``), pass ``_lock_held=True`` to avoid deadlocking.
    """
    if retention_days is None or retention_days <= 0:
        return RetentionReport(
            status="disabled",
            retention_days=retention_days,
            cutoff_utc=None,
        )

    reference_now = now_utc or datetime.now(timezone.utc)
    if reference_now.tzinfo is None or reference_now.utcoffset() is None:
        raise ValueError("now_utc must be a timezone-aware datetime.")
    reference_now = reference_now.astimezone(timezone.utc)
    cutoff_dt = reference_now - timedelta(days=retention_days)
    cutoff_iso = cutoff_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    storage = CamsStorageManager(data_dir)
    if _lock_held:
        return _prune_expired_cams_cycles_unlocked(
            db_path,
            storage,
            retention_days=retention_days,
            cutoff_dt=cutoff_dt,
            cutoff_iso=cutoff_iso,
            dataset_id=dataset_id,
        )

    lock_path = storage.base_dir / LOCK_FILENAME
    with CamsIngestionLock(lock_path, purpose="cams_retention"):
        return _prune_expired_cams_cycles_unlocked(
            db_path,
            storage,
            retention_days=retention_days,
            cutoff_dt=cutoff_dt,
            cutoff_iso=cutoff_iso,
            dataset_id=dataset_id,
        )
