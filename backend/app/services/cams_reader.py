"""Read-only CAMS Global NetCDF grid-cell lookup service (Milestone 6C.1).

Extracts the nearest grid-cell surface PM2.5 estimate from verified (``ready``)
NetCDF cycles indexed in ``cams_meta.db``. Never modifies stored NetCDF files,
never performs ADS downloads, and never falls back to OpenAQ.

Uses direct single-element HDF5/NetCDF-4 reads via lazily imported ``h5py``
(avoiding loading the full global array into memory on every request).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
import math
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from app.cams_db import (
    DEFAULT_CAMS_ATTRIBUTION,
    DEFAULT_CAMS_DATASET_ID,
    DEFAULT_CAMS_LICENCE,
    _normalize_utc_iso,
    list_cams_cycles,
)
from app.services.cams_storage import CamsStorageManager, UnsafeCamsPathError

if TYPE_CHECKING:
    from app.config import Settings

LOGGER = logging.getLogger(__name__)

KG_M3_TO_UG_M3 = 1_000_000_000.0
SUPPORTED_RAW_UNITS = "kg m**-3"
DEFAULT_MAX_VALID_TIME_OFFSET_MINUTES = 90
EARTH_RADIUS_KM = 6371.0088

MODELLED_LIMITATIONS = [
    "Modelled grid-cell estimate (~44 km resolution at the equator), not a physical ground-monitoring station.",
    "May differ substantially from street-level or neighborhood PM2.5 concentrations.",
    "AQI is not calculated from instantaneous modelled PM2.5 values.",
    "Not used in Smog Olympics rankings.",
]


class CamsReadError(Exception):
    """Raised when a stored CAMS NetCDF file cannot be read safely."""


@dataclass(frozen=True)
class SelectedForecast:
    """Deterministic choice of a single CAMS cycle and lead time."""

    cycle: dict[str, Any]
    lead_time_hours: int
    reference_time_utc: datetime
    valid_time_utc: datetime
    cycle_age_minutes: int
    valid_time_offset_minutes: int


@dataclass(frozen=True)
class GridCellReading:
    """Single scalar value and actual coordinate metadata read from a NetCDF file."""

    grid_lat: float
    grid_lon: float
    raw_value: float
    raw_unit: str
    variable_name: str
    actual_lead_hours: int


def normalize_longitude_for_grid(lon: float, lon_convention: str) -> float:
    """Normalize a longitude in ``[-180, 180]`` to match a stored grid's convention."""
    if lon_convention == "[-180, 180)":
        return ((lon + 180.0) % 360.0) - 180.0
    if lon_convention == "[0, 360)":
        return lon % 360.0
    raise ValueError(f"Unsupported longitude convention: {lon_convention!r}")


def circular_lon_distance_deg(lon_a: float, lon_b: float) -> float:
    """Shortest angular difference in degrees between two longitudes on the circle."""
    diff = abs(lon_a - lon_b) % 360.0
    return min(diff, 360.0 - diff)


def find_nearest_index(
    coords: list[float],
    target: float,
    *,
    circular: bool = False,
) -> int:
    """Return the deterministic index of the coordinate closest to ``target``.

    Works for both ascending and descending coordinate arrays. Exact ties pick
    the smaller index.
    """
    if not coords:
        raise CamsReadError("Coordinate array is empty.")
    best_idx = 0
    best_dist = (
        circular_lon_distance_deg(coords[0], target)
        if circular
        else abs(coords[0] - target)
    )
    for idx in range(1, len(coords)):
        dist = (
            circular_lon_distance_deg(coords[idx], target)
            if circular
            else abs(coords[idx] - target)
        )
        if dist < best_dist:
            best_dist = dist
            best_idx = idx
    return best_idx


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute great-circle distance in kilometers between two lat/lon points."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2.0) ** 2
    )
    return 2.0 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def _parse_utc(raw_ts: str) -> datetime:
    iso = _normalize_utc_iso(raw_ts, field_name="timestamp_utc")
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def select_forecast_cycle_and_lead(
    cycles: list[dict[str, Any]],
    *,
    target_time_utc: datetime,
    now_utc: datetime,
) -> SelectedForecast | None:
    """Select the freshest ``ready`` cycle and latest lead time with ``valid_time <= target_time_utc``.

    Selection rule (deterministic, single cycle only):
    1. Consider only cycles with ``status == 'ready'``.
    2. Within each cycle, keep only actual ``available_lead_hours`` whose
       ``valid_time = forecast_reference_time_utc + lead_hour <= target_time_utc``.
    3. Among eligible cycles, choose the newest ``forecast_reference_time_utc``
       (tie-break: highest ``cycle_id``).
    4. Within that chosen cycle, choose the largest ``lead_time_hours`` (i.e.,
       the latest ``valid_time <= target_time_utc``).
    """
    ready_cycles = [c for c in cycles if c.get("status") == "ready"]
    ready_cycles.sort(
        key=lambda c: (
            _parse_utc(c["forecast_reference_time_utc"]),
            int(c.get("cycle_id", 0)),
        ),
        reverse=True,
    )

    for cycle in ready_cycles:
        try:
            ref_dt = _parse_utc(cycle["forecast_reference_time_utc"])
        except ValueError:
            continue

        leads = sorted({int(h) for h in cycle.get("available_lead_hours") or [] if int(h) >= 0})
        eligible: list[tuple[int, datetime]] = []
        for lead_h in leads:
            valid_dt = ref_dt + timedelta(hours=lead_h)
            if valid_dt <= target_time_utc:
                eligible.append((lead_h, valid_dt))

        if eligible:
            chosen_lead, chosen_valid = eligible[-1]
            cycle_age_min = max(0, int((now_utc - ref_dt).total_seconds() // 60))
            offset_min = int((chosen_valid - target_time_utc).total_seconds() // 60)
            return SelectedForecast(
                cycle=cycle,
                lead_time_hours=chosen_lead,
                reference_time_utc=ref_dt,
                valid_time_utc=chosen_valid,
                cycle_age_minutes=cycle_age_min,
                valid_time_offset_minutes=offset_min,
            )

    return None


def default_read_grid_cell(
    nc_path: Path,
    *,
    variable_name: str,
    target_lat: float,
    target_lon: float,
    lead_time_hours: int,
    lon_convention: str,
) -> GridCellReading:
    """Read a single scalar PM2.5 cell directly via ``h5py`` without loading the global grid."""
    try:
        import h5py  # type: ignore
    except ImportError as exc:
        raise CamsReadError(
            "NetCDF reader dependency (h5py) is not installed in this environment."
        ) from exc

    if not nc_path.is_file():
        raise CamsReadError("Forecast file is missing.")

    norm_lon = normalize_longitude_for_grid(target_lon, lon_convention)
    try:
        with h5py.File(nc_path, "r") as fh:
            if variable_name not in fh:
                raise CamsReadError(f"Expected variable '{variable_name}' not found in NetCDF file.")
            if "latitude" not in fh or "longitude" not in fh:
                raise CamsReadError("Latitude or longitude coordinates missing from NetCDF file.")

            lats = [float(x) for x in fh["latitude"][:]]
            lons = [float(x) for x in fh["longitude"][:]]

            lat_idx = find_nearest_index(lats, target_lat, circular=False)
            lon_idx = find_nearest_index(lons, norm_lon, circular=True)

            # Resolve forecast_period index directly from stored coordinate values
            lead_idx = 0
            actual_lead_h = 0
            if "forecast_period" in fh:
                fp_ds = fh["forecast_period"]
                fp_units = fp_ds.attrs.get("units", b"hours")
                if isinstance(fp_units, bytes):
                    fp_units = fp_units.decode("utf-8", errors="ignore")
                fp_vals = fp_ds[:]
                # CF timedelta encoding in CAMS NetCDF is typically "hours since ..." or "seconds"
                if "second" in str(fp_units).lower():
                    lead_list = [int(round(float(v) / 3600.0)) for v in fp_vals]
                elif "minute" in str(fp_units).lower():
                    lead_list = [int(round(float(v) / 60.0)) for v in fp_vals]
                else:
                    lead_list = [int(round(float(v))) for v in fp_vals]

                if lead_time_hours not in lead_list:
                    raise CamsReadError(
                        f"Requested lead_time_hours={lead_time_hours} not present in NetCDF file."
                    )
                lead_idx = lead_list.index(lead_time_hours)
                actual_lead_h = lead_list[lead_idx]

            ds = fh[variable_name]
            raw_unit_attr = ds.attrs.get("units", "")
            if isinstance(raw_unit_attr, bytes):
                raw_unit_attr = raw_unit_attr.decode("utf-8", errors="ignore")
            raw_unit = str(raw_unit_attr).strip()

            # Read ONLY the single target element from disk
            if ds.ndim == 4:
                # Expected CAMS ADS v2 layout: (forecast_period, forecast_reference_time, latitude, longitude)
                raw_scalar = float(ds[lead_idx, 0, lat_idx, lon_idx])
            elif ds.ndim == 3:
                raw_scalar = float(ds[lead_idx, lat_idx, lon_idx])
            elif ds.ndim == 2:
                raw_scalar = float(ds[lat_idx, lon_idx])
            else:
                raise CamsReadError(f"Unsupported NetCDF variable dimensions: ndim={ds.ndim}")

            return GridCellReading(
                grid_lat=round(lats[lat_idx], 4),
                grid_lon=round(lons[lon_idx], 4),
                raw_value=raw_scalar,
                raw_unit=raw_unit,
                variable_name=variable_name,
                actual_lead_hours=actual_lead_h,
            )
    except CamsReadError:
        raise
    except Exception as exc:
        LOGGER.warning("Failed to read CAMS NetCDF file (%s): %s", nc_path.name, exc)
        raise CamsReadError("Forecast file could not be read or appears corrupt.") from exc


CellReader = Callable[..., GridCellReading]


class CamsModelledService:
    """Read-only service serving modelled CAMS Global PM2.5 estimates."""

    def __init__(
        self,
        settings: Settings,
        *,
        cell_reader: CellReader = default_read_grid_cell,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._settings = settings
        self._storage = CamsStorageManager(settings.cams_data_dir)
        self._cell_reader = cell_reader
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def _unavailable_response(
        self,
        *,
        lat: float,
        lon: float,
        message: str,
        cycle: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "status": "unavailable",
            "data_type": "modelled",
            "source": "Copernicus CAMS Global",
            "model_name": (cycle or {}).get("dataset_id", DEFAULT_CAMS_DATASET_ID),
            "requested_location": {"latitude": lat, "longitude": lon},
            "grid_cell": None,
            "pm25": None,
            "forecast": None,
            "model_resolution": "0.4° (~44 km)",
            "retrieved_at": (cycle or {}).get("retrieved_at_utc"),
            "freshness": {
                "status": "unavailable",
                "cycle_age_minutes": None,
                "valid_time_offset_minutes": None,
                "stale_threshold_hours": self._settings.cams_stale_hours,
            },
            "attribution": {
                "licence": (cycle or {}).get("licence", DEFAULT_CAMS_LICENCE),
                "text": (cycle or {}).get("attribution", DEFAULT_CAMS_ATTRIBUTION),
            },
            "limitations": list(MODELLED_LIMITATIONS),
            "message": message,
        }

    def get_modelled_pm25(
        self,
        *,
        lat: float,
        lon: float,
        target_time_utc: str | None = None,
    ) -> dict[str, Any]:
        """Return nearest-grid-cell CAMS PM2.5 estimate for ``(lat, lon)``."""
        now_utc = self._clock().astimezone(timezone.utc)
        target_dt = _parse_utc(target_time_utc) if target_time_utc else now_utc

        db_path = self._settings.cams_db_path
        if not Path(db_path).is_file():
            return self._unavailable_response(
                lat=lat,
                lon=lon,
                message="No CAMS Global forecast metadata database is available yet.",
            )

        try:
            cycles = list_cams_cycles(db_path, status="ready")
        except Exception as exc:
            LOGGER.warning("Failed to query CAMS metadata DB: %s", exc)
            return self._unavailable_response(
                lat=lat,
                lon=lon,
                message="CAMS Global forecast metadata could not be read.",
            )

        if not cycles:
            return self._unavailable_response(
                lat=lat,
                lon=lon,
                message="No ready CAMS Global forecast cycle is currently available.",
            )

        selected = select_forecast_cycle_and_lead(
            cycles,
            target_time_utc=target_dt,
            now_utc=now_utc,
        )
        if selected is None:
            return self._unavailable_response(
                lat=lat,
                lon=lon,
                message="No suitable CAMS Global forecast is available for the requested time.",
            )

        cycle = selected.cycle
        try:
            nc_path = self._storage.resolve_safe_path(cycle["file_path"])
        except UnsafeCamsPathError:
            return self._unavailable_response(
                lat=lat,
                lon=lon,
                message="Stored forecast reference failed path validation.",
                cycle=cycle,
            )

        if not nc_path.is_file():
            return self._unavailable_response(
                lat=lat,
                lon=lon,
                message="Forecast file for the selected cycle is missing.",
                cycle=cycle,
            )

        # Lightweight consistency check against recorded byte size (avoids full re-hash per request)
        actual_bytes = nc_path.stat().st_size
        if actual_bytes != int(cycle["file_bytes"]):
            return self._unavailable_response(
                lat=lat,
                lon=lon,
                message="Stored forecast file size does not match recorded metadata.",
                cycle=cycle,
            )

        try:
            cell = self._cell_reader(
                nc_path,
                variable_name=str(cycle["variable_name"]),
                target_lat=lat,
                target_lon=lon,
                lead_time_hours=selected.lead_time_hours,
                lon_convention=str(cycle["lon_convention"]),
            )
        except CamsReadError as exc:
            return self._unavailable_response(
                lat=lat,
                lon=lon,
                message=str(exc),
                cycle=cycle,
            )

        if cell.raw_unit != SUPPORTED_RAW_UNITS:
            return self._unavailable_response(
                lat=lat,
                lon=lon,
                message=f"Unsupported raw PM2.5 unit in forecast file: {cell.raw_unit!r}.",
                cycle=cycle,
            )
        if not math.isfinite(cell.raw_value):
            return self._unavailable_response(
                lat=lat,
                lon=lon,
                message="Nearest CAMS grid cell contains a missing or non-finite PM2.5 value.",
                cycle=cycle,
            )
        if cell.raw_value < 0.0:
            return self._unavailable_response(
                lat=lat,
                lon=lon,
                message="Nearest CAMS grid cell contains an invalid negative PM2.5 value.",
                cycle=cycle,
            )

        ug_m3 = round(cell.raw_value * KG_M3_TO_UG_M3, 3)
        res_deg = float(cycle.get("resolution_deg", 0.4))
        approx_km = round(res_deg * 111.0, 1)
        dist_km = round(haversine_km(lat, lon, cell.grid_lat, cell.grid_lon), 1)

        stale_minutes = self._settings.cams_stale_hours * 60
        is_current = (
            selected.cycle_age_minutes <= stale_minutes
            and abs(selected.valid_time_offset_minutes) <= DEFAULT_MAX_VALID_TIME_OFFSET_MINUTES
        )
        freshness_status = "current" if is_current else "stale"
        message = (
            None
            if is_current
            else "Modelled CAMS forecast is stale relative to the requested time or cycle-age threshold."
        )

        return {
            "status": freshness_status,
            "data_type": "modelled",
            "source": "Copernicus CAMS Global",
            "model_name": str(cycle["dataset_id"]),
            "requested_location": {"latitude": lat, "longitude": lon},
            "grid_cell": {
                "latitude": cell.grid_lat,
                "longitude": cell.grid_lon,
                "resolution_deg": res_deg,
                "approx_resolution_km": approx_km,
                "distance_to_cell_center_km": dist_km,
                "mapping_method": "nearest_grid_cell",
            },
            "pm25": {
                "parameter": "pm25",
                "value": ug_m3,
                "unit": "µg/m³",
                "raw_value": cell.raw_value,
                "raw_unit": cell.raw_unit,
            },
            "forecast": {
                "reference_time_utc": selected.reference_time_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "valid_time_utc": selected.valid_time_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "lead_time_hours": cell.actual_lead_hours,
            },
            "model_resolution": f"{res_deg}° (~{int(round(approx_km))} km)",
            "retrieved_at": str(cycle["retrieved_at_utc"]),
            "freshness": {
                "status": freshness_status,
                "cycle_age_minutes": selected.cycle_age_minutes,
                "valid_time_offset_minutes": selected.valid_time_offset_minutes,
                "stale_threshold_hours": self._settings.cams_stale_hours,
            },
            "attribution": {
                "licence": str(cycle.get("licence", DEFAULT_CAMS_LICENCE)),
                "text": str(cycle.get("attribution", DEFAULT_CAMS_ATTRIBUTION)),
            },
            "limitations": list(MODELLED_LIMITATIONS),
            "message": message,
        }
