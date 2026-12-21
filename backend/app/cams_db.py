"""SQLite metadata schema and persistence helpers for CAMS Global forecast files.

Stores cycle-level metadata, file integrity hashes, grid geometry, licensing,
and ingestion-run audit records ONLY. Individual grid-cell PM2.5 values are
never stored as SQLite rows; raw arrays remain in immutable NetCDF (.nc) files.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from app.db import get_connection

DEFAULT_CAMS_DATASET_ID = "cams-global-atmospheric-composition-forecasts"
DEFAULT_CAMS_LICENCE = "CC-BY-4.0"
DEFAULT_CAMS_ATTRIBUTION = (
    "Contains modified Copernicus Atmosphere Monitoring Service information [2026]. "
    "Neither the European Commission nor ECMWF is responsible for any use that may be "
    "made of the information it contains."
)


def _normalize_utc_iso(raw_ts: str, *, field_name: str) -> str:
    """Validate a timezone-aware ISO-8601 timestamp and normalize it to canonical UTC.

    Returns ``YYYY-MM-DDTHH:MM:SSZ``. Rejects naive, empty, or malformed values.
    """
    if not isinstance(raw_ts, str) or not raw_ts.strip():
        raise ValueError(f"{field_name} must be a non-empty timezone-aware ISO-8601 timestamp.")
    normalized = raw_ts.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(f"{field_name} is not a valid ISO-8601 timestamp: {raw_ts!r}") from exc
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{field_name} must include an explicit timezone offset: {raw_ts!r}")
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


CAMS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS cams_cycles (
    cycle_id INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_id TEXT NOT NULL CHECK (length(trim(dataset_id)) > 0),
    forecast_reference_time_utc TEXT NOT NULL,
    lead_hours_min INTEGER NOT NULL CHECK (lead_hours_min >= 0),
    lead_hours_max INTEGER NOT NULL CHECK (lead_hours_max >= lead_hours_min),
    lead_step_hours INTEGER NOT NULL CHECK (lead_step_hours >= 1),
    available_lead_hours_json TEXT NOT NULL CHECK (length(trim(available_lead_hours_json)) > 0),
    valid_time_min_utc TEXT NOT NULL,
    valid_time_max_utc TEXT NOT NULL,
    file_path TEXT NOT NULL UNIQUE CHECK (length(trim(file_path)) > 0),
    file_bytes INTEGER NOT NULL CHECK (file_bytes > 0),
    file_sha256 TEXT NOT NULL CHECK (length(file_sha256) = 64 AND file_sha256 NOT GLOB '*[^0-9a-fA-F]*'),
    variable_name TEXT NOT NULL CHECK (length(trim(variable_name)) > 0),
    raw_units TEXT NOT NULL CHECK (length(trim(raw_units)) > 0),
    conversion_factor REAL NOT NULL DEFAULT 1000000000.0 CHECK (conversion_factor > 0),
    lat_count INTEGER NOT NULL CHECK (lat_count > 0),
    lon_count INTEGER NOT NULL CHECK (lon_count > 0),
    resolution_deg REAL NOT NULL CHECK (resolution_deg > 0),
    lat_min REAL NOT NULL CHECK (lat_min >= -90.0 AND lat_min <= 90.0),
    lat_max REAL NOT NULL CHECK (lat_max >= lat_min AND lat_max <= 90.0),
    lat_ordering TEXT NOT NULL CHECK (lat_ordering IN ('ascending', 'descending')),
    lon_min REAL NOT NULL CHECK (lon_min >= -180.0 AND lon_min < 360.0),
    lon_max REAL NOT NULL CHECK (lon_max >= lon_min AND lon_max <= 360.0),
    lon_ordering TEXT NOT NULL CHECK (lon_ordering IN ('ascending', 'descending')),
    lon_convention TEXT NOT NULL CHECK (lon_convention IN ('[-180, 180)', '[0, 360)')),
    total_cells INTEGER NOT NULL CHECK (total_cells > 0),
    missing_cells INTEGER NOT NULL CHECK (missing_cells >= 0 AND missing_cells <= total_cells),
    min_ug_m3 REAL CHECK (min_ug_m3 IS NULL OR min_ug_m3 >= 0),
    max_ug_m3 REAL CHECK (max_ug_m3 IS NULL OR (max_ug_m3 >= 0 AND (min_ug_m3 IS NULL OR max_ug_m3 >= min_ug_m3))),
    licence TEXT NOT NULL CHECK (length(trim(licence)) > 0),
    attribution TEXT NOT NULL CHECK (length(trim(attribution)) > 0),
    retrieved_at_utc TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'ready', 'corrupt', 'pruned')),
    error_message TEXT,
    CHECK (valid_time_max_utc >= valid_time_min_utc),
    UNIQUE(dataset_id, forecast_reference_time_utc, lead_hours_min, lead_hours_max, lead_step_hours)
);

CREATE INDEX IF NOT EXISTS idx_cams_cycles_status_ref
    ON cams_cycles(status, forecast_reference_time_utc DESC, cycle_id DESC);

CREATE INDEX IF NOT EXISTS idx_cams_cycles_valid_range
    ON cams_cycles(status, valid_time_min_utc, valid_time_max_utc);

CREATE TABLE IF NOT EXISTS cams_ingestion_runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_id TEXT NOT NULL,
    target_reference_time_utc TEXT,
    started_at_utc TEXT NOT NULL,
    completed_at_utc TEXT,
    status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'skipped', 'failed')),
    ads_request_id TEXT,
    bytes_downloaded INTEGER NOT NULL DEFAULT 0 CHECK (bytes_downloaded >= 0),
    duration_seconds REAL CHECK (duration_seconds IS NULL OR duration_seconds >= 0),
    error_message TEXT
);

CREATE INDEX IF NOT EXISTS idx_cams_ingestion_runs_started
    ON cams_ingestion_runs(started_at_utc DESC, run_id DESC);
"""


@dataclass(frozen=True)
class CamsCycleRecord:
    """Metadata record describing a single stored CAMS NetCDF forecast file."""

    dataset_id: str
    forecast_reference_time_utc: str
    lead_hours_min: int
    lead_hours_max: int
    lead_step_hours: int
    available_lead_hours: tuple[int, ...]
    valid_time_min_utc: str
    valid_time_max_utc: str
    file_path: str
    file_bytes: int
    file_sha256: str
    variable_name: str
    raw_units: str
    lat_count: int
    lon_count: int
    resolution_deg: float
    lat_min: float
    lat_max: float
    lat_ordering: str
    lon_min: float
    lon_max: float
    lon_ordering: str
    lon_convention: str
    total_cells: int
    missing_cells: int
    retrieved_at_utc: str
    # Lifecycle: default 'pending'. Transition to 'ready' only after file storage,
    # metadata validation, and SHA-256 verification succeed.
    status: str = "pending"
    conversion_factor: float = 1e9
    min_ug_m3: float | None = None
    max_ug_m3: float | None = None
    licence: str = DEFAULT_CAMS_LICENCE
    attribution: str = DEFAULT_CAMS_ATTRIBUTION
    error_message: str | None = None


def init_cams_db(db_path: Path | str) -> None:
    """Create CAMS metadata tables and indexes idempotently.

    Safe to call on an existing AeroDose SQLite database; does not alter or drop
    any OpenAQ/Smog Olympics tables.
    """
    with get_connection(db_path) as conn:
        conn.executescript(CAMS_SCHEMA_SQL)


def _deserialize_cycle_row(row: Any) -> dict[str, Any]:
    data = dict(row)
    raw_leads = data.get("available_lead_hours_json")
    data["available_lead_hours"] = json.loads(raw_leads) if raw_leads else []
    return data


def upsert_cams_cycle(db_path: Path | str, record: CamsCycleRecord) -> int:
    """Insert or update metadata for a CAMS forecast file and return its cycle_id.

    All timestamps must be timezone-aware ISO-8601 strings and are normalized to
    canonical UTC (``YYYY-MM-DDTHH:MM:SSZ``).
    """
    if Path(record.file_path).is_absolute():
        raise ValueError(f"file_path must be relative to CAMS storage directory: {record.file_path!r}")

    ref_utc = _normalize_utc_iso(
        record.forecast_reference_time_utc,
        field_name="forecast_reference_time_utc",
    )
    valid_min_utc = _normalize_utc_iso(
        record.valid_time_min_utc,
        field_name="valid_time_min_utc",
    )
    valid_max_utc = _normalize_utc_iso(
        record.valid_time_max_utc,
        field_name="valid_time_max_utc",
    )
    retrieved_utc = _normalize_utc_iso(
        record.retrieved_at_utc,
        field_name="retrieved_at_utc",
    )

    leads_json = json.dumps(list(record.available_lead_hours))
    sha_hex = record.file_sha256.strip().lower()
    with get_connection(db_path) as conn:
        conn.executescript(CAMS_SCHEMA_SQL)
        conn.execute(
            """
            INSERT INTO cams_cycles (
                dataset_id, forecast_reference_time_utc,
                lead_hours_min, lead_hours_max, lead_step_hours,
                available_lead_hours_json,
                valid_time_min_utc, valid_time_max_utc,
                file_path, file_bytes, file_sha256,
                variable_name, raw_units, conversion_factor,
                lat_count, lon_count, resolution_deg,
                lat_min, lat_max, lat_ordering,
                lon_min, lon_max, lon_ordering, lon_convention,
                total_cells, missing_cells, min_ug_m3, max_ug_m3,
                licence, attribution, retrieved_at_utc, status, error_message
            )
            VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            )
            ON CONFLICT(
                dataset_id, forecast_reference_time_utc,
                lead_hours_min, lead_hours_max, lead_step_hours
            ) DO UPDATE SET
                available_lead_hours_json = excluded.available_lead_hours_json,
                valid_time_min_utc = excluded.valid_time_min_utc,
                valid_time_max_utc = excluded.valid_time_max_utc,
                file_path = excluded.file_path,
                file_bytes = excluded.file_bytes,
                file_sha256 = excluded.file_sha256,
                variable_name = excluded.variable_name,
                raw_units = excluded.raw_units,
                conversion_factor = excluded.conversion_factor,
                lat_count = excluded.lat_count,
                lon_count = excluded.lon_count,
                resolution_deg = excluded.resolution_deg,
                lat_min = excluded.lat_min,
                lat_max = excluded.lat_max,
                lat_ordering = excluded.lat_ordering,
                lon_min = excluded.lon_min,
                lon_max = excluded.lon_max,
                lon_ordering = excluded.lon_ordering,
                lon_convention = excluded.lon_convention,
                total_cells = excluded.total_cells,
                missing_cells = excluded.missing_cells,
                min_ug_m3 = excluded.min_ug_m3,
                max_ug_m3 = excluded.max_ug_m3,
                licence = excluded.licence,
                attribution = excluded.attribution,
                retrieved_at_utc = excluded.retrieved_at_utc,
                status = excluded.status,
                error_message = excluded.error_message
            """,
            (
                record.dataset_id,
                ref_utc,
                record.lead_hours_min,
                record.lead_hours_max,
                record.lead_step_hours,
                leads_json,
                valid_min_utc,
                valid_max_utc,
                record.file_path,
                record.file_bytes,
                sha_hex,
                record.variable_name,
                record.raw_units,
                record.conversion_factor,
                record.lat_count,
                record.lon_count,
                record.resolution_deg,
                record.lat_min,
                record.lat_max,
                record.lat_ordering,
                record.lon_min,
                record.lon_max,
                record.lon_ordering,
                record.lon_convention,
                record.total_cells,
                record.missing_cells,
                record.min_ug_m3,
                record.max_ug_m3,
                record.licence,
                record.attribution,
                retrieved_utc,
                record.status,
                record.error_message,
            ),
        )
        row = conn.execute(
            """
            SELECT cycle_id FROM cams_cycles
            WHERE dataset_id = ?
              AND forecast_reference_time_utc = ?
              AND lead_hours_min = ?
              AND lead_hours_max = ?
              AND lead_step_hours = ?
            """,
            (
                record.dataset_id,
                ref_utc,
                record.lead_hours_min,
                record.lead_hours_max,
                record.lead_step_hours,
            ),
        ).fetchone()
        return int(row["cycle_id"])


def get_cams_cycle_by_id(db_path: Path | str, cycle_id: int) -> dict[str, Any] | None:
    """Return a single CAMS cycle metadata record by primary key."""
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM cams_cycles WHERE cycle_id = ?",
            (cycle_id,),
        ).fetchone()
        return _deserialize_cycle_row(row) if row else None


def get_cams_cycle_by_key(
    db_path: Path | str,
    *,
    dataset_id: str,
    forecast_reference_time_utc: str,
    lead_hours_min: int,
    lead_hours_max: int,
    lead_step_hours: int,
) -> dict[str, Any] | None:
    """Look up a CAMS cycle record by its unique cycle key."""
    ref_utc = _normalize_utc_iso(
        forecast_reference_time_utc,
        field_name="forecast_reference_time_utc",
    )
    with get_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT * FROM cams_cycles
            WHERE dataset_id = ?
              AND forecast_reference_time_utc = ?
              AND lead_hours_min = ?
              AND lead_hours_max = ?
              AND lead_step_hours = ?
            """,
            (dataset_id, ref_utc, lead_hours_min, lead_hours_max, lead_step_hours),
        ).fetchone()
        return _deserialize_cycle_row(row) if row else None


def get_latest_ready_cycle(
    db_path: Path | str,
    *,
    dataset_id: str = DEFAULT_CAMS_DATASET_ID,
) -> dict[str, Any] | None:
    """Return the newest 'ready' cycle for the given dataset identifier."""
    with get_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT * FROM cams_cycles
            WHERE dataset_id = ? AND status = 'ready'
            ORDER BY forecast_reference_time_utc DESC, cycle_id DESC
            LIMIT 1
            """,
            (dataset_id,),
        ).fetchone()
        return _deserialize_cycle_row(row) if row else None


def list_cams_cycles(
    db_path: Path | str,
    *,
    status: str | None = None,
) -> list[dict[str, Any]]:
    """List CAMS cycle records ordered newest reference time first."""
    with get_connection(db_path) as conn:
        if status is not None:
            rows = conn.execute(
                """
                SELECT * FROM cams_cycles
                WHERE status = ?
                ORDER BY forecast_reference_time_utc DESC, cycle_id DESC
                """,
                (status,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM cams_cycles
                ORDER BY forecast_reference_time_utc DESC, cycle_id DESC
                """
            ).fetchall()
        return [_deserialize_cycle_row(row) for row in rows]


def update_cams_cycle_status(
    db_path: Path | str,
    cycle_id: int,
    *,
    status: str,
    error_message: str | None = None,
) -> bool:
    """Update validation/lifecycle status for an existing cycle record."""
    with get_connection(db_path) as conn:
        cursor = conn.execute(
            """
            UPDATE cams_cycles
            SET status = ?, error_message = ?
            WHERE cycle_id = ?
            """,
            (status, error_message, cycle_id),
        )
        return cursor.rowcount > 0


def start_cams_ingestion_run(
    db_path: Path | str,
    *,
    dataset_id: str,
    started_at_utc: str,
    target_reference_time_utc: str | None = None,
) -> int:
    """Record the start of a CAMS ingestion run and return its run_id."""
    started_utc = _normalize_utc_iso(started_at_utc, field_name="started_at_utc")
    target_utc = (
        _normalize_utc_iso(target_reference_time_utc, field_name="target_reference_time_utc")
        if target_reference_time_utc is not None
        else None
    )
    with get_connection(db_path) as conn:
        conn.executescript(CAMS_SCHEMA_SQL)
        cursor = conn.execute(
            """
            INSERT INTO cams_ingestion_runs (
                dataset_id, target_reference_time_utc, started_at_utc, status
            )
            VALUES (?, ?, ?, 'running')
            """,
            (dataset_id, target_utc, started_utc),
        )
        return int(cursor.lastrowid)


def finish_cams_ingestion_run(
    db_path: Path | str,
    run_id: int,
    *,
    completed_at_utc: str,
    status: str,
    ads_request_id: str | None = None,
    bytes_downloaded: int = 0,
    duration_seconds: float | None = None,
    error_message: str | None = None,
) -> None:
    """Finalize a CAMS ingestion run audit record."""
    completed_utc = _normalize_utc_iso(completed_at_utc, field_name="completed_at_utc")
    with get_connection(db_path) as conn:
        conn.execute(
            """
            UPDATE cams_ingestion_runs
            SET completed_at_utc = ?,
                status = ?,
                ads_request_id = ?,
                bytes_downloaded = ?,
                duration_seconds = ?,
                error_message = ?
            WHERE run_id = ?
            """,
            (
                completed_utc,
                status,
                ads_request_id,
                bytes_downloaded,
                duration_seconds,
                error_message,
                run_id,
            ),
        )


def get_last_cams_ingestion_run(db_path: Path | str) -> dict[str, Any] | None:
    """Return the most recent ingestion run audit record, if any."""
    with get_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT * FROM cams_ingestion_runs
            ORDER BY run_id DESC
            LIMIT 1
            """
        ).fetchone()
        return dict(row) if row else None
