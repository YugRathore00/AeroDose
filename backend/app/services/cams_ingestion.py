"""Decoupled CAMS Global ingestion pipeline (Milestone 6B.2).

Never called from FastAPI request handlers. Designed to run manually via
``backend/scripts/ingest_cams.py`` (or a future external scheduler).

Heavy optional dependencies (``cdsapi``, ``xarray``, ``h5netcdf``, ``numpy``)
are imported lazily so backend unit tests and the FastAPI serving path remain
lean.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import logging
import math
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import socket
import stat
import tempfile
import time
from typing import Any, Callable
import zipfile

from app.cams_db import (
    CamsCycleRecord,
    DEFAULT_CAMS_ATTRIBUTION,
    DEFAULT_CAMS_DATASET_ID,
    DEFAULT_CAMS_LICENCE,
    _normalize_utc_iso,
    finish_cams_ingestion_run,
    get_cams_cycle_by_key,
    init_cams_db,
    start_cams_ingestion_run,
    update_cams_cycle_status,
    upsert_cams_cycle,
)
from app.services.cams_storage import (
    CamsIntegrityError,
    CamsStorageManager,
    build_cams_filename,
)

LOGGER = logging.getLogger(__name__)

EXPECTED_VARIABLE = "pm2p5"
EXPECTED_RAW_UNITS = "kg m**-3"
EXPECTED_LAT_COUNT = 451
EXPECTED_LON_COUNT = 900
EXPECTED_RESOLUTION_DEG = 0.4
EXPECTED_AREA = [90.0, -180.0, -90.0, 180.0]
DEFAULT_ADS_API_URL = "https://ads.atmosphere.copernicus.eu/api"
KG_M3_TO_UG_M3 = 1e9
DIAGNOSTIC_HIGH_UG_M3 = 1000.0
IMPLAUSIBLE_MAX_UG_M3 = 2000.0
MAX_UNCOMPRESSED_NC_BYTES = 512 * 1024 * 1024  # 512 MiB sanity ceiling against zip bombs
LOCK_FILENAME = "cams_ingest.lock"
_ZIP_COPY_CHUNK = 65536


class CamsIngestionError(Exception):
    """Base error for CAMS ingestion pipeline failures."""


class CamsCredentialsError(CamsIngestionError):
    """Raised when Copernicus ADS credentials are missing or invalid."""


class CamsLockError(CamsIngestionError):
    """Raised when the single-writer ingestion lock cannot be acquired safely."""


class CamsArchiveError(CamsIngestionError):
    """Raised when a downloaded ZIP archive is corrupt or contains unsafe entries."""


class CamsValidationError(CamsIngestionError):
    """Raised when extracted NetCDF data fails structural or scientific validation."""


@dataclass(frozen=True)
class NetcdfInspection:
    """Normalized structural inspection summary of a CAMS NetCDF file."""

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
    forecast_reference_time_utc: str
    available_lead_hours: tuple[int, ...]
    valid_time_min_utc: str
    valid_time_max_utc: str
    total_cells: int
    missing_cells: int
    negative_cells: int
    non_finite_cells: int
    min_ug_m3: float | None
    max_ug_m3: float | None
    mean_ug_m3: float | None
    median_ug_m3: float | None
    valid_times_aligned: bool = True
    valid_time_alignment_error: str | None = None
    cells_gt_1000_ug_m3: int = 0


@dataclass(frozen=True)
class ValidationResult:
    """Validation verdict with fatal errors and non-fatal warnings."""

    inspection: NetcdfInspection
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class IngestionResult:
    """Outcome summary returned by ``ingest_cams_cycle``."""

    status: str  # "completed" | "skipped" | "dry_run"
    cycle_id: int | None
    run_id: int | None
    forecast_reference_time_utc: str
    relative_path: str | None
    ads_request_id: str | None = None
    file_bytes: int = 0
    file_sha256: str | None = None
    duration_seconds: float = 0.0
    warnings: tuple[str, ...] = field(default_factory=tuple)
    message: str | None = None
    retention_report: dict[str, Any] | None = None


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def select_latest_eligible_cycle(
    now_utc: datetime,
    *,
    publication_delay_hours: int = 12,
    min_reference_time_utc: str | None = None,
) -> str | None:
    """Deterministically select the newest 00Z/12Z CAMS cycle past the availability buffer.

    Returns canonical ISO-8601 UTC string (``YYYY-MM-DDTHH:MM:SSZ``) or ``None`` if
    no cycle satisfies ``min_reference_time_utc`` and the publication-delay buffer.
    """
    if now_utc.tzinfo is None or now_utc.utcoffset() is None:
        raise ValueError("now_utc must be a timezone-aware datetime.")
    if publication_delay_hours < 0:
        raise ValueError(
            f"publication_delay_hours must be >= 0, got {publication_delay_hours}."
        )

    from datetime import timedelta

    now_clean = now_utc.astimezone(timezone.utc)
    cutoff = now_clean - timedelta(hours=publication_delay_hours)
    cycle_hour = 12 if cutoff.hour >= 12 else 0
    candidate = cutoff.replace(hour=cycle_hour, minute=0, second=0, microsecond=0)

    # Defensive guarantee: never return a cycle that has not passed the buffer.
    if candidate + timedelta(hours=publication_delay_hours) > now_clean:
        candidate = candidate - timedelta(hours=12)

    if min_reference_time_utc is not None:
        min_iso = _normalize_utc_iso(
            min_reference_time_utc,
            field_name="min_reference_time_utc",
        )
        min_dt = datetime.fromisoformat(min_iso.replace("Z", "+00:00"))
        if candidate < min_dt:
            return None

    return candidate.strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_pid_running(pid: int) -> bool:
    """Conservatively check whether a local OS process ID is still running."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        process_query_limited_information = 0x1000
        still_active = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
        if not handle:
            # Access denied (error 5) means process exists; invalid parameter (87) means not running.
            return ctypes.GetLastError() == 5
        try:
            exit_code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == still_active
            return True
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class CamsIngestionLock:
    """Single-writer filesystem lock (``cams_ingest.lock``) for CAMS ingestion.

    Uses atomic ``O_CREAT | O_EXCL`` creation. Never automatically steals a lock
    from a process that may still be running, from another host, or from an
    unreadable/corrupt lock file.
    """

    def __init__(self, lock_path: Path | str, *, purpose: str = "cams_ingestion") -> None:
        self.lock_path = Path(lock_path)
        self.purpose = purpose
        self._owned = False
        self._owner_pid = os.getpid()
        self._host = socket.gethostname()

    def _describe_existing_lock(self) -> str:
        try:
            raw = self.lock_path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except Exception as exc:
            return (
                f"Existing lock file {self.lock_path} is unreadable ({exc}); "
                "refusing to steal it automatically. Inspect and remove manually if stale."
            )
        pid = data.get("pid")
        host = data.get("host")
        acquired = data.get("acquired_at_utc", "unknown")
        if host != self._host:
            return (
                f"Lock {self.lock_path} is held by host={host!r}, pid={pid}, "
                f"acquired_at_utc={acquired}. Refusing to steal cross-host lock."
            )
        if isinstance(pid, int) and _is_pid_running(pid):
            return (
                f"Lock {self.lock_path} is actively held by running pid={pid} on "
                f"host={host!r} (acquired_at_utc={acquired})."
            )
        return (
            f"Stale lock detected at {self.lock_path} (pid={pid} appears inactive, "
            f"host={host!r}, acquired_at_utc={acquired}). Refusing to auto-steal; "
            "verify no ingestion is running and remove the lock file manually."
        )

    def acquire(self) -> None:
        """Atomically acquire the lock or raise ``CamsLockError``."""
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {
                "pid": self._owner_pid,
                "host": self._host,
                "acquired_at_utc": _utc_now_iso(),
                "purpose": self.purpose,
            },
            indent=2,
        )
        try:
            fd = os.open(
                str(self.lock_path),
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                0o600,
            )
        except FileExistsError as exc:
            raise CamsLockError(self._describe_existing_lock()) from exc
        except OSError as exc:
            raise CamsLockError(f"Unable to create lock file {self.lock_path}: {exc}") from exc

        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            self._owned = True
        except Exception:
            self.lock_path.unlink(missing_ok=True)
            raise

    def release(self) -> None:
        """Release the lock only if owned by this instance."""
        if not self._owned:
            return
        try:
            self.lock_path.unlink(missing_ok=True)
        finally:
            self._owned = False

    def __enter__(self) -> "CamsIngestionLock":
        self.acquire()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()


def check_ads_credentials() -> str:
    """Verify ADS credentials exist without reading, printing, or logging any token.

    Returns a non-sensitive source label (e.g. ``"env_var"`` or ``"rc_file"``).
    """
    rc_env = os.getenv("CDSAPI_RC", "").strip()
    if rc_env:
        rc_path = Path(rc_env)
        if rc_path.is_file():
            return "rc_file"
        raise CamsCredentialsError(
            f"CDSAPI_RC points to a missing file ({rc_path.name}). "
            "Verify your Copernicus ADS configuration."
        )

    default_rc = Path.home() / ".cdsapirc"
    if default_rc.is_file():
        return "rc_file"

    if os.getenv("CDSAPI_KEY", "").strip() or os.getenv("ADS_API_KEY", "").strip():
        return "env_var"

    raise CamsCredentialsError(
        "Copernicus ADS credentials not found. Configure ~/.cdsapirc, CDSAPI_RC, "
        "or CDSAPI_KEY/ADS_API_KEY environment variables (never commit credentials)."
    )


def build_cams_request(
    forecast_reference_time_utc: str,
    *,
    lead_hours_min: int = 0,
    lead_hours_max: int = 24,
    lead_step_hours: int = 1,
) -> dict[str, Any]:
    """Build the verified Milestone 6A ADS API v2 request dictionary."""
    ref_iso = _normalize_utc_iso(
        forecast_reference_time_utc,
        field_name="forecast_reference_time_utc",
    )
    ref_dt = datetime.fromisoformat(ref_iso.replace("Z", "+00:00"))
    if ref_dt.hour not in (0, 12) or ref_dt.minute != 0 or ref_dt.second != 0:
        raise ValueError(
            "CAMS Global forecast_reference_time_utc must be on the 00:00 or 12:00 UTC cycle "
            f"(got {ref_iso})."
        )
    if lead_hours_min < 0 or lead_hours_max < lead_hours_min or lead_hours_max > 120:
        raise ValueError(
            f"Invalid lead-time range [{lead_hours_min}, {lead_hours_max}]; expected 0 <= min <= max <= 120."
        )
    if lead_step_hours < 1:
        raise ValueError(f"lead_step_hours must be >= 1, got {lead_step_hours}.")

    date_str = ref_dt.strftime("%Y-%m-%d")
    time_str = ref_dt.strftime("%H:%M")
    lead_hours = [str(h) for h in range(lead_hours_min, lead_hours_max + 1, lead_step_hours)]
    return {
        "variable": ["particulate_matter_2.5um"],
        "date": [f"{date_str}/{date_str}"],
        "time": [time_str],
        "leadtime_hour": lead_hours,
        "type": ["forecast"],
        "data_format": "netcdf_zip",
        "area": list(EXPECTED_AREA),
    }


def _validate_archive_member_name(name: str) -> str:
    if not name or "\x00" in name:
        raise CamsArchiveError(f"Unsafe archive entry name: {name!r}")
    win_p = PureWindowsPath(name)
    posix_p = PurePosixPath(name)
    if win_p.is_absolute() or win_p.drive or win_p.root or posix_p.is_absolute():
        raise CamsArchiveError(f"Absolute path inside ZIP archive is forbidden: {name!r}")
    if ".." in posix_p.parts or ".." in win_p.parts:
        raise CamsArchiveError(f"Path traversal inside ZIP archive is forbidden: {name!r}")
    if name.endswith("/") or name.endswith("\\"):
        raise CamsArchiveError(f"Unexpected directory entry inside ZIP archive: {name!r}")
    return name


def validate_and_extract_netcdf_zip(
    zip_path: Path | str,
    staging_dir: Path | str,
    *,
    max_uncompressed_bytes: int = MAX_UNCOMPRESSED_NC_BYTES,
) -> Path:
    """Validate a CAMS ``netcdf_zip`` archive and safely extract its single ``.nc`` file."""
    archive_path = Path(zip_path)
    out_dir = Path(staging_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    if max_uncompressed_bytes < 1:
        raise ValueError(f"max_uncompressed_bytes must be >= 1, got {max_uncompressed_bytes}.")
    if not archive_path.is_file() or archive_path.stat().st_size == 0:
        raise CamsArchiveError(f"Downloaded archive is missing or empty: {archive_path.name}")

    try:
        with zipfile.ZipFile(archive_path, "r") as zf:
            infos = zf.infolist()
            if not infos:
                raise CamsArchiveError("Downloaded ZIP archive is empty.")
            if len(infos) != 1:
                raise CamsArchiveError(
                    f"Expected exactly 1 NetCDF file in ZIP archive, found {len(infos)} entries."
                )

            info = infos[0]
            member_name = _validate_archive_member_name(info.filename)
            unix_mode = (info.external_attr >> 16) & 0xFFFF
            if unix_mode and stat.S_ISLNK(unix_mode):
                raise CamsArchiveError(f"Symlink entry inside ZIP archive is forbidden: {member_name!r}")
            if not member_name.lower().endswith(".nc"):
                raise CamsArchiveError(
                    f"Expected a .nc NetCDF file inside ZIP archive, got {member_name!r}"
                )
            if info.file_size <= 0:
                raise CamsArchiveError(f"NetCDF entry {member_name!r} inside ZIP is empty.")
            if info.file_size > max_uncompressed_bytes:
                raise CamsArchiveError(
                    f"Uncompressed NetCDF entry {member_name!r} exceeds maximum allowed size "
                    f"({info.file_size} bytes > {max_uncompressed_bytes} bytes)."
                )

            bad_member = zf.testzip()
            if bad_member is not None:
                raise CamsArchiveError(f"Corrupt ZIP entry detected (CRC failure): {bad_member!r}")

            safe_leaf = Path(member_name.replace("\\", "/")).name
            dest_path = (out_dir / safe_leaf).resolve()
            try:
                dest_path.relative_to(out_dir)
            except ValueError as exc:
                raise CamsArchiveError(f"Extracted path escapes staging directory: {member_name!r}") from exc

            with zf.open(info, "r") as src_fh, dest_path.open("wb") as dst_fh:
                bytes_copied = 0
                for chunk in iter(lambda: src_fh.read(_ZIP_COPY_CHUNK), b""):
                    bytes_copied += len(chunk)
                    if bytes_copied > max_uncompressed_bytes:
                        dst_fh.close()
                        dest_path.unlink(missing_ok=True)
                        raise CamsArchiveError(
                            f"Extracted stream for {member_name!r} exceeded maximum allowed size "
                            f"({max_uncompressed_bytes} bytes)."
                        )
                    dst_fh.write(chunk)
            if bytes_copied != info.file_size:
                dest_path.unlink(missing_ok=True)
                raise CamsArchiveError(
                    f"Truncated extraction for {member_name!r}: expected {info.file_size} bytes, got {bytes_copied}."
                )
            return dest_path
    except zipfile.BadZipFile as exc:
        raise CamsArchiveError(f"Downloaded file is not a valid ZIP archive: {exc}") from exc


def default_inspect_netcdf(nc_path: Path) -> NetcdfInspection:
    """Inspect a real CAMS NetCDF file using lazily imported ``xarray`` and ``numpy``."""
    try:
        import numpy as np  # type: ignore
        import xarray as xr  # type: ignore
    except ImportError as exc:
        raise CamsValidationError(
            f"Missing optional NetCDF dependency ({exc}). Install backend/requirements-cams.txt "
            "to inspect real CAMS NetCDF files."
        ) from exc

    ds = xr.open_dataset(nc_path)
    try:
        if EXPECTED_VARIABLE in ds.data_vars:
            pm_var = EXPECTED_VARIABLE
        elif ds.data_vars:
            pm_var = str(next(iter(ds.data_vars)))
        else:
            raise CamsValidationError("NetCDF dataset contains no data variables.")

        da = ds[pm_var]
        raw_units = str(da.attrs.get("units", "unknown")).strip()
        da_std = da.squeeze(drop=False)

        lats = np.asarray(da_std.coords["latitude"].values, dtype=np.float64)
        lons = np.asarray(da_std.coords["longitude"].values, dtype=np.float64)

        def _ordering(arr: Any) -> str:
            if arr.size <= 1:
                return "ascending"
            diffs = np.diff(arr)
            if np.all(diffs > 0):
                return "ascending"
            if np.all(diffs < 0):
                return "descending"
            return "non-monotonic"

        lat_diffs = np.abs(np.diff(lats)) if lats.size > 1 else np.array([0.0])
        lon_diffs = np.abs(np.diff(lons)) if lons.size > 1 else np.array([0.0])
        res_deg = round(float(np.median(np.concatenate([lat_diffs, lon_diffs]))), 4)

        lon_min = float(lons.min())
        lon_max = float(lons.max())
        lon_convention = "[0, 360)" if lon_min >= 0.0 and lon_max > 180.0 else "[-180, 180)"

        ref_vals = np.atleast_1d(ds.coords["forecast_reference_time"].values)
        ref_utc = str(np.datetime_as_string(ref_vals[0], unit="s")) + "Z"

        valid_times_aligned = True
        valid_time_alignment_error: str | None = None
        if "valid_time" in da_std.coords:
            vt_vals = np.atleast_1d(da_std.coords["valid_time"].values)
            valid_times = [str(np.datetime_as_string(t, unit="s")) + "Z" for t in vt_vals]
        else:
            vt_vals = None
            valid_times = [ref_utc]

        if "forecast_period" in da_std.coords:
            fp_vals = np.atleast_1d(da_std.coords["forecast_period"].values)
            # timedelta64[ns] -> hours
            lead_hours = tuple(int(round(float(v / np.timedelta64(1, "h")))) for v in fp_vals)
            if vt_vals is not None:
                if len(vt_vals) != len(fp_vals):
                    valid_times_aligned = False
                    valid_time_alignment_error = (
                        f"Length mismatch: {len(vt_vals)} valid_time entries vs {len(fp_vals)} forecast_period entries."
                    )
                else:
                    for idx, (fp_val, vt_val) in enumerate(zip(fp_vals, vt_vals)):
                        expected_vt = ref_vals[0] + fp_val
                        if expected_vt != vt_val:
                            valid_times_aligned = False
                            valid_time_alignment_error = (
                                f"Timestep {idx}: valid_time={valid_times[idx]} != "
                                f"reference_time+lead ({np.datetime_as_string(expected_vt, unit='s')}Z)."
                            )
                            break
        else:
            lead_hours = (0,)

        raw_vals = np.asarray(da.values, dtype=np.float64)
        total_cells = int(raw_vals.size)
        missing_cells = int(np.isnan(raw_vals).sum())
        non_finite_cells = int(np.isinf(raw_vals).sum())
        finite_mask = np.isfinite(raw_vals)
        finite_vals = raw_vals[finite_mask]
        negative_cells = int((finite_vals < 0.0).sum())

        mult = KG_M3_TO_UG_M3 if raw_units == EXPECTED_RAW_UNITS else 1.0
        ug_vals = finite_vals * mult
        cells_gt_1000 = int((ug_vals > DIAGNOSTIC_HIGH_UG_M3).sum()) if ug_vals.size else 0
        return NetcdfInspection(
            variable_name=pm_var,
            raw_units=raw_units,
            lat_count=int(lats.size),
            lon_count=int(lons.size),
            resolution_deg=res_deg,
            lat_min=round(float(lats.min()), 4),
            lat_max=round(float(lats.max()), 4),
            lat_ordering=_ordering(lats),
            lon_min=round(lon_min, 4),
            lon_max=round(lon_max, 4),
            lon_ordering=_ordering(lons),
            lon_convention=lon_convention,
            forecast_reference_time_utc=ref_utc,
            available_lead_hours=lead_hours,
            valid_time_min_utc=min(valid_times),
            valid_time_max_utc=max(valid_times),
            total_cells=total_cells,
            missing_cells=missing_cells,
            negative_cells=negative_cells,
            non_finite_cells=non_finite_cells,
            min_ug_m3=round(float(ug_vals.min()), 4) if ug_vals.size else None,
            max_ug_m3=round(float(ug_vals.max()), 4) if ug_vals.size else None,
            mean_ug_m3=round(float(ug_vals.mean()), 4) if ug_vals.size else None,
            median_ug_m3=round(float(np.median(ug_vals)), 4) if ug_vals.size else None,
            valid_times_aligned=valid_times_aligned,
            valid_time_alignment_error=valid_time_alignment_error,
            cells_gt_1000_ug_m3=cells_gt_1000,
        )
    finally:
        ds.close()


def validate_cams_netcdf(
    nc_path: Path,
    *,
    expected_reference_time_utc: str,
    expected_lead_hours: tuple[int, ...],
    inspector: Callable[[Path], NetcdfInspection] = default_inspect_netcdf,
) -> ValidationResult:
    """Validate NetCDF contents against Milestone 6A structural and quality expectations."""
    info = inspector(nc_path)
    errors: list[str] = []
    warnings: list[str] = []

    expected_ref = _normalize_utc_iso(
        expected_reference_time_utc,
        field_name="expected_reference_time_utc",
    )
    actual_ref = _normalize_utc_iso(
        info.forecast_reference_time_utc,
        field_name="forecast_reference_time_utc",
    )
    if actual_ref != expected_ref:
        errors.append(f"Reference time mismatch: expected {expected_ref}, got {actual_ref}.")
    if info.variable_name != EXPECTED_VARIABLE:
        errors.append(f"Unexpected variable name: expected {EXPECTED_VARIABLE!r}, got {info.variable_name!r}.")
    if info.raw_units != EXPECTED_RAW_UNITS:
        errors.append(f"Unexpected raw units: expected {EXPECTED_RAW_UNITS!r}, got {info.raw_units!r}.")
    if info.lat_count != EXPECTED_LAT_COUNT or info.lon_count != EXPECTED_LON_COUNT:
        errors.append(
            f"Unexpected grid dimensions: expected {EXPECTED_LAT_COUNT}x{EXPECTED_LON_COUNT}, "
            f"got {info.lat_count}x{info.lon_count}."
        )
    if not math.isclose(info.resolution_deg, EXPECTED_RESOLUTION_DEG, abs_tol=1e-3):
        errors.append(f"Unexpected grid spacing: expected {EXPECTED_RESOLUTION_DEG} deg, got {info.resolution_deg} deg.")
    if info.lat_ordering != "descending" or info.lat_min > -89.9 or info.lat_max < 89.9:
        errors.append(
            f"Unexpected latitude bounds/ordering: [{info.lat_min}, {info.lat_max}] ({info.lat_ordering})."
        )
    if info.lon_convention != "[-180, 180)" or info.lon_ordering != "ascending":
        errors.append(
            f"Unexpected longitude convention/ordering: [{info.lon_min}, {info.lon_max}] "
            f"({info.lon_ordering}, {info.lon_convention})."
        )
    if set(expected_lead_hours) != set(info.available_lead_hours):
        errors.append(
            f"Lead-time mismatch: expected {list(expected_lead_hours)}, got {list(info.available_lead_hours)}."
        )
    if not info.valid_times_aligned:
        detail = info.valid_time_alignment_error or "valid_time does not equal forecast_reference_time + forecast_period."
        errors.append(f"Forecast timestamp inconsistency: {detail}")
    if info.non_finite_cells > 0:
        errors.append(f"Dataset contains {info.non_finite_cells} non-finite (inf/-inf) values.")
    if info.negative_cells > 0:
        errors.append(f"Dataset contains {info.negative_cells} negative PM2.5 values.")
    if info.total_cells <= 0 or info.missing_cells >= info.total_cells:
        errors.append("Dataset contains no valid PM2.5 values.")
    elif info.missing_cells > 0:
        warnings.append(
            f"Dataset contains {info.missing_cells} missing (NaN) cells out of {info.total_cells}."
        )
    if info.cells_gt_1000_ug_m3 > 0:
        warnings.append(
            f"Diagnostic: {info.cells_gt_1000_ug_m3} cells exceed {int(DIAGNOSTIC_HIGH_UG_M3)} µg/m³ "
            f"(max={info.max_ug_m3} µg/m³); raw source values preserved without modification."
        )
    if info.max_ug_m3 is not None and info.max_ug_m3 > IMPLAUSIBLE_MAX_UG_M3:
        warnings.append(
            f"High PM2.5 maximum detected ({info.max_ug_m3} µg/m³ > {IMPLAUSIBLE_MAX_UG_M3} µg/m³); "
            "raw source values preserved without modification."
        )

    return ValidationResult(
        inspection=info,
        errors=tuple(errors),
        warnings=tuple(warnings),
    )


def _build_cdsapi_client(cdsapi_module: Any) -> Any:
    """Create a ``cdsapi.Client`` using explicit env vars or ``.cdsapirc`` fallback.

    Never enables ``debug=True`` because ``cdsapi`` logs the API key at DEBUG level,
    and never prints or logs credential values.
    """
    env_key = os.getenv("CDSAPI_KEY", "").strip() or os.getenv("ADS_API_KEY", "").strip()
    env_url = os.getenv("CDSAPI_URL", "").strip() or DEFAULT_ADS_API_URL
    if env_key:
        return cdsapi_module.Client(url=env_url, key=env_key, debug=False)
    return cdsapi_module.Client(debug=False)


def default_ads_downloader(dataset_id: str, request: dict[str, Any], dest_zip: Path) -> str | None:
    """Download a single CAMS cycle via ``cdsapi`` without exposing credentials."""
    try:
        import cdsapi  # type: ignore
    except ImportError as exc:
        raise CamsIngestionError(
            f"Missing optional dependency cdsapi ({exc}). Install backend/requirements-cams.txt."
        ) from exc

    request_id: str | None = None

    class _ReqIdCapture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            nonlocal request_id
            msg = record.getMessage()
            if "Request ID is " in msg:
                request_id = msg.split("Request ID is ", 1)[1].strip()

    capture = _ReqIdCapture()
    root_logger = logging.getLogger()
    root_logger.addHandler(capture)
    try:
        client = _build_cdsapi_client(cdsapi)
        result = client.retrieve(dataset_id, request)
        result.download(str(dest_zip))
        return request_id
    finally:
        root_logger.removeHandler(capture)


def _run_retention_under_lock(
    *,
    db_path: Path | str,
    data_dir: Path | str,
    retention_days: int | None,
    dataset_id: str,
    now_utc: datetime | None = None,
) -> tuple[dict[str, Any] | None, tuple[str, ...]]:
    """Run retention pruning while ``CamsIngestionLock`` is already held.

    Never raises: logs warnings so a retention error cannot mark an already
    verified ``ready`` cycle as failed.
    """
    if retention_days is None or retention_days <= 0:
        return None, ()

    from app.services.cams_retention import prune_expired_cams_cycles

    try:
        report = prune_expired_cams_cycles(
            db_path,
            data_dir,
            retention_days=retention_days,
            now_utc=now_utc,
            dataset_id=dataset_id,
            _lock_held=True,
        )
    except Exception as exc:
        msg = f"Post-ingestion retention pruning failed: {exc}"
        LOGGER.warning(msg)
        return {"status": "failed", "error": str(exc)}, (msg,)

    warnings: list[str] = []
    for err in report.errors:
        LOGGER.warning("Retention pruning warning: %s", err)
        warnings.append(f"Retention: {err}")
    return (
        {
            "status": report.status,
            "retention_days": report.retention_days,
            "cutoff_utc": report.cutoff_utc,
            "cycles_kept": report.cycles_kept,
            "cycles_pruned": report.cycles_pruned,
            "bytes_freed": report.bytes_freed,
            "missing_files": list(report.missing_files),
            "errors": list(report.errors),
        },
        tuple(warnings),
    )


def ingest_cams_cycle(
    *,
    forecast_reference_time_utc: str,
    db_path: Path | str,
    data_dir: Path | str,
    dataset_id: str = DEFAULT_CAMS_DATASET_ID,
    lead_hours_min: int = 0,
    lead_hours_max: int = 24,
    lead_step_hours: int = 1,
    dry_run: bool = False,
    retention_days: int | None = None,
    retention_now_utc: datetime | None = None,
    downloader: Callable[[str, dict[str, Any], Path], str | None] | None = None,
    inspector: Callable[[Path], NetcdfInspection] = default_inspect_netcdf,
    credential_checker: Callable[[], str] = check_ads_credentials,
) -> IngestionResult:
    """Execute one locked, validated end-to-end CAMS Global ingestion cycle."""
    t_start = time.monotonic()
    ref_utc = _normalize_utc_iso(
        forecast_reference_time_utc,
        field_name="forecast_reference_time_utc",
    )
    request = build_cams_request(
        ref_utc,
        lead_hours_min=lead_hours_min,
        lead_hours_max=lead_hours_max,
        lead_step_hours=lead_step_hours,
    )
    expected_leads = tuple(range(lead_hours_min, lead_hours_max + 1, lead_step_hours))
    filename = build_cams_filename(
        ref_utc,
        lead_hours_min,
        lead_hours_max,
        lead_step_hours=lead_step_hours,
    )
    storage = CamsStorageManager(data_dir)

    if dry_run:
        cred_source = credential_checker()
        LOGGER.info(
            "Dry run OK: dataset=%s ref=%s leads=%d..%d filename=%s creds=%s",
            dataset_id,
            ref_utc,
            lead_hours_min,
            lead_hours_max,
            filename,
            cred_source,
        )
        return IngestionResult(
            status="dry_run",
            cycle_id=None,
            run_id=None,
            forecast_reference_time_utc=ref_utc,
            relative_path=filename,
            duration_seconds=round(time.monotonic() - t_start, 3),
            message=f"Dry run validated request schema and credentials ({cred_source}).",
        )

    lock_path = storage.base_dir / LOCK_FILENAME
    with CamsIngestionLock(lock_path):
        init_cams_db(db_path)

        existing = get_cams_cycle_by_key(
            db_path,
            dataset_id=dataset_id,
            forecast_reference_time_utc=ref_utc,
            lead_hours_min=lead_hours_min,
            lead_hours_max=lead_hours_max,
            lead_step_hours=lead_step_hours,
        )
        if existing and existing["status"] == "ready":
            try:
                storage.verify_file(
                    existing["file_path"],
                    expected_sha256=existing["file_sha256"],
                    expected_bytes=existing["file_bytes"],
                )
            except CamsIntegrityError as exc:
                update_cams_cycle_status(
                    db_path,
                    int(existing["cycle_id"]),
                    status="corrupt",
                    error_message=str(exc),
                )
                raise
            run_id = start_cams_ingestion_run(
                db_path,
                dataset_id=dataset_id,
                started_at_utc=_utc_now_iso(),
                target_reference_time_utc=ref_utc,
            )
            finish_cams_ingestion_run(
                db_path,
                run_id,
                completed_at_utc=_utc_now_iso(),
                status="skipped",
                duration_seconds=round(time.monotonic() - t_start, 3),
                error_message="Cycle already ready and verified locally.",
            )
            ret_report, ret_warnings = _run_retention_under_lock(
                db_path=db_path,
                data_dir=data_dir,
                retention_days=retention_days,
                dataset_id=dataset_id,
                now_utc=retention_now_utc,
            )
            return IngestionResult(
                status="skipped",
                cycle_id=int(existing["cycle_id"]),
                run_id=run_id,
                forecast_reference_time_utc=ref_utc,
                relative_path=existing["file_path"],
                file_bytes=int(existing["file_bytes"]),
                file_sha256=existing["file_sha256"],
                duration_seconds=round(time.monotonic() - t_start, 3),
                warnings=ret_warnings,
                message="Cycle already ready and checksum-verified; skipped ADS download.",
                retention_report=ret_report,
            )

        credential_checker()
        run_id = start_cams_ingestion_run(
            db_path,
            dataset_id=dataset_id,
            started_at_utc=_utc_now_iso(),
            target_reference_time_utc=ref_utc,
        )
        ads_request_id: str | None = None
        bytes_downloaded = 0
        cycle_id: int | None = None
        created_final_path: Path | None = None
        dl_fn = downloader or default_ads_downloader

        try:
            with tempfile.TemporaryDirectory(prefix="cams_ingest_") as tmp_dir:
                tmp_root = Path(tmp_dir)
                zip_path = tmp_root / "download.zip"
                LOGGER.info("Requesting %s for %s (leads %d..%d)...", dataset_id, ref_utc, lead_hours_min, lead_hours_max)
                ads_request_id = dl_fn(dataset_id, request, zip_path)
                if not zip_path.is_file():
                    raise CamsIngestionError("Downloader completed without producing a ZIP archive.")
                bytes_downloaded = zip_path.stat().st_size

                nc_staging = validate_and_extract_netcdf_zip(zip_path, tmp_root / "extracted")
                validation = validate_cams_netcdf(
                    nc_staging,
                    expected_reference_time_utc=ref_utc,
                    expected_lead_hours=expected_leads,
                    inspector=inspector,
                )
                if validation.errors:
                    raise CamsValidationError("; ".join(validation.errors))

                for warn in validation.warnings:
                    LOGGER.warning("CAMS validation warning: %s", warn)

                stored = storage.store_file_atomic(nc_staging, filename, overwrite=False)
                # Track only files created by THIS run so recovery never deletes pre-existing files.
                created_final_path = storage.resolve_safe_path(stored.relative_path)
                info = validation.inspection
                record = CamsCycleRecord(
                    dataset_id=dataset_id,
                    forecast_reference_time_utc=info.forecast_reference_time_utc,
                    lead_hours_min=lead_hours_min,
                    lead_hours_max=lead_hours_max,
                    lead_step_hours=lead_step_hours,
                    available_lead_hours=info.available_lead_hours,
                    valid_time_min_utc=info.valid_time_min_utc,
                    valid_time_max_utc=info.valid_time_max_utc,
                    file_path=stored.relative_path,
                    file_bytes=stored.file_bytes,
                    file_sha256=stored.file_sha256,
                    variable_name=info.variable_name,
                    raw_units=info.raw_units,
                    lat_count=info.lat_count,
                    lon_count=info.lon_count,
                    resolution_deg=info.resolution_deg,
                    lat_min=info.lat_min,
                    lat_max=info.lat_max,
                    lat_ordering=info.lat_ordering,
                    lon_min=info.lon_min,
                    lon_max=info.lon_max,
                    lon_ordering=info.lon_ordering,
                    lon_convention=info.lon_convention,
                    total_cells=info.total_cells,
                    missing_cells=info.missing_cells,
                    min_ug_m3=info.min_ug_m3,
                    max_ug_m3=info.max_ug_m3,
                    licence=DEFAULT_CAMS_LICENCE,
                    attribution=DEFAULT_CAMS_ATTRIBUTION,
                    retrieved_at_utc=_utc_now_iso(),
                    status="pending",
                )
                cycle_id = upsert_cams_cycle(db_path, record)

                # Verify persisted file BEFORE promoting pending -> ready.
                storage.verify_file(
                    stored.relative_path,
                    expected_sha256=stored.file_sha256,
                    expected_bytes=stored.file_bytes,
                )
                update_cams_cycle_status(db_path, cycle_id, status="ready")

                duration_s = round(time.monotonic() - t_start, 3)
                finish_cams_ingestion_run(
                    db_path,
                    run_id,
                    completed_at_utc=_utc_now_iso(),
                    status="completed",
                    ads_request_id=ads_request_id,
                    bytes_downloaded=bytes_downloaded,
                    duration_seconds=duration_s,
                )
                ret_report, ret_warnings = _run_retention_under_lock(
                    db_path=db_path,
                    data_dir=data_dir,
                    retention_days=retention_days,
                    dataset_id=dataset_id,
                    now_utc=retention_now_utc,
                )
                return IngestionResult(
                    status="completed",
                    cycle_id=cycle_id,
                    run_id=run_id,
                    forecast_reference_time_utc=ref_utc,
                    relative_path=stored.relative_path,
                    ads_request_id=ads_request_id,
                    file_bytes=stored.file_bytes,
                    file_sha256=stored.file_sha256,
                    duration_seconds=duration_s,
                    warnings=validation.warnings + ret_warnings,
                    message="Cycle downloaded, validated, stored, verified, and marked ready.",
                    retention_report=ret_report,
                )
        except Exception as exc:
            duration_s = round(time.monotonic() - t_start, 3)
            if cycle_id is None and created_final_path is not None:
                try:
                    created_final_path.unlink(missing_ok=True)
                    LOGGER.warning(
                        "Cleaned up orphaned CAMS file created by failed run: %s",
                        created_final_path.name,
                    )
                except OSError as cleanup_exc:
                    LOGGER.error(
                        "Manual recovery required: failed to remove orphaned CAMS file %s (%s).",
                        created_final_path.name,
                        cleanup_exc,
                    )
            if cycle_id is not None:
                update_cams_cycle_status(
                    db_path,
                    cycle_id,
                    status="corrupt",
                    error_message=str(exc),
                )
            finish_cams_ingestion_run(
                db_path,
                run_id,
                completed_at_utc=_utc_now_iso(),
                status="failed",
                ads_request_id=ads_request_id,
                bytes_downloaded=bytes_downloaded,
                duration_seconds=duration_s,
                error_message=str(exc),
            )
            raise
