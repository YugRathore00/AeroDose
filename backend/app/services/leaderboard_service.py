"""SQLite-backed Smog Olympics city aggregation and rate-limited refresh service."""

import asyncio
from datetime import datetime, timezone
import math
from pathlib import Path
import statistics
from typing import Any, Awaitable, Callable
import httpx

from app.config import Settings
from app.db import (
    VERIFIED_CITIES_PATH,
    classify_confidence,
    finish_refresh_run,
    get_last_successful_refresh,
    get_latest_city_snapshots,
    init_db,
    list_enabled_cities_with_stations,
    prune_old_records,
    save_city_refresh_bundle,
    seed_verified_cities,
    start_refresh_run,
)
from app.services.freshness import classify_measurement_freshness, parse_utc_timestamp
from app.services.openaq_client import (
    OpenAQClient,
    OpenAQConfigError,
    OpenAQUpstreamError,
)

SleepFn = Callable[[float], Awaitable[None]]

# Conversion multipliers into micrograms per cubic meter (µg/m³).
# Incompatible volumetric/count units (e.g., ppm, ppb) are intentionally absent.
_UNIT_FACTORS_TO_UG_M3: dict[str, float] = {
    "µg/m³": 1.0,
    "μg/m³": 1.0,  # Greek mu (U+03BC) vs micro sign (U+00B5)
    "ug/m³": 1.0,
    "µg/m3": 1.0,
    "μg/m3": 1.0,
    "ug/m3": 1.0,
    "mcg/m³": 1.0,
    "mcg/m3": 1.0,
    "mg/m³": 1000.0,
    "mg/m3": 1000.0,
    "ng/m³": 0.001,
    "ng/m3": 0.001,
}


def _format_utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_pm25_to_ug_m3(value: float, unit: str | None) -> float | None:
    """Convert a supported PM2.5 mass concentration unit to µg/m³.

    Returns None when the unit is missing or cannot be safely converted.
    """
    if not isinstance(unit, str):
        return None
    normalized_unit = unit.strip().lower().replace(" ", "")
    factor = _UNIT_FACTORS_TO_UG_M3.get(normalized_unit)
    if factor is None:
        return None
    return round(float(value) * factor, 2)


def _validate_station_reading(
    raw_reading: dict[str, Any] | None,
    *,
    fallback_unit: str | None = None,
    stale_threshold_minutes: int,
    now_utc: datetime,
    max_future_skew_minutes: int = 5,
) -> tuple[dict[str, Any] | None, str | None]:
    """Validate unit, numeric value, UTC timestamp, future skew, and freshness."""
    if raw_reading is None:
        return None, "missing_reading"

    value = raw_reading.get("value")
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or math.isnan(float(value))
        or math.isinf(float(value))
        or float(value) < 0.0
    ):
        return None, "invalid_value"

    raw_unit = raw_reading.get("unit")
    effective_unit = (
        raw_unit.strip()
        if isinstance(raw_unit, str) and raw_unit.strip()
        else (fallback_unit.strip() if isinstance(fallback_unit, str) and fallback_unit.strip() else None)
    )
    if effective_unit is None:
        return None, "missing_unit"

    normalized_value = normalize_pm25_to_ug_m3(float(value), effective_unit)
    if normalized_value is None:
        return None, "unsupported_unit"

    measured_dt = parse_utc_timestamp(raw_reading.get("measured_at_utc"))
    if measured_dt is None:
        return None, "invalid_timestamp"

    reference_now = now_utc.astimezone(timezone.utc)
    if (measured_dt - reference_now).total_seconds() > max_future_skew_minutes * 60:
        return None, "future_timestamp"

    canonical_utc = _format_utc_iso(measured_dt)
    freshness, age_minutes = classify_measurement_freshness(
        measured_at_utc=canonical_utc,
        stale_threshold_minutes=stale_threshold_minutes,
        now_utc=reference_now,
        max_future_skew_minutes=max_future_skew_minutes,
    )
    if freshness != "current" or age_minutes is None:
        return None, "stale"

    return (
        {
            "location_id": int(raw_reading["location_id"]),
            "sensor_id": int(raw_reading["sensor_id"]),
            "value": normalized_value,
            "unit": "µg/m³",
            "measured_at_utc": canonical_utc,
            "age_minutes": age_minutes,
        },
        None,
    )


def aggregate_city_readings(
    eligible_readings: list[dict[str, Any]],
    *,
    selected_station_count: int | None = None,
) -> dict[str, Any]:
    """Compute unweighted per-station city median PM2.5 and confidence metadata.

    Ensures each unique location_id contributes at most one reading so stations
    with higher reporting cadence never receive greater weight.
    """
    unique_by_location: dict[int, dict[str, Any]] = {}
    for reading in eligible_readings:
        loc_id = int(reading["location_id"])
        existing = unique_by_location.get(loc_id)
        if existing is None:
            unique_by_location[loc_id] = reading
        else:
            existing_dt = parse_utc_timestamp(existing["measured_at_utc"])
            new_dt = parse_utc_timestamp(reading["measured_at_utc"])
            if new_dt is not None and (existing_dt is None or new_dt > existing_dt):
                unique_by_location[loc_id] = reading

    deduped = list(unique_by_location.values())
    contributing_count = len(deduped)
    effective_selected = (
        selected_station_count if selected_station_count is not None else contributing_count
    )
    confidence = classify_confidence(contributing_count)

    if contributing_count == 0:
        return {
            "median_pm25": None,
            "station_count": 0,
            "selected_station_count": effective_selected,
            "contributing_station_count": 0,
            "latest_measured_at_utc": None,
            "status": "UNAVAILABLE",
            "confidence_category": "UNAVAILABLE",
        }

    values = [float(item["value"]) for item in deduped]
    median_pm25 = round(float(statistics.median(values)), 2)

    timestamps = [
        dt
        for item in deduped
        if (dt := parse_utc_timestamp(item["measured_at_utc"])) is not None
    ]
    latest_utc = _format_utc_iso(max(timestamps)) if timestamps else None

    return {
        "median_pm25": median_pm25,
        "station_count": contributing_count,
        "selected_station_count": effective_selected,
        "contributing_station_count": contributing_count,
        "latest_measured_at_utc": latest_utc,
        "status": confidence,
        "confidence_category": confidence,
    }


def _build_unavailable_reason(
    row: dict[str, Any],
    freshness: str,
    age_minutes: int | None,
    stale_threshold_minutes: int,
) -> str:
    """Return a clear, factual reason derived from stored snapshot state."""
    if row.get("snapshot_id") is None:
        return "No cached measurement snapshot available yet."

    if row.get("median_pm25") is None:
        error_note = row.get("error_note") or ""
        reasons: list[str] = []
        if "missing_unit" in error_note:
            reasons.append("missing PM2.5 unit")
        if "unsupported_unit" in error_note:
            reasons.append("unsupported PM2.5 unit")
        if "future_timestamp" in error_note:
            reasons.append("future-dated timestamp")
        if "invalid_timestamp" in error_note:
            reasons.append("invalid timestamp")
        if "invalid_value" in error_note:
            reasons.append("invalid or negative PM2.5 value")
        if "stale" in error_note:
            reasons.append(f"stale readings older than {stale_threshold_minutes} minutes")
        if "missing_reading" in error_note:
            reasons.append("no latest PM2.5 reading reported by station")
        if "fetch_error" in error_note or "Timed out" in error_note or "OpenAQ" in error_note:
            reasons.append("upstream station fetch error")

        if reasons:
            return f"No eligible PM2.5 readings ({', '.join(reasons)})."
        return f"No regulatory PM2.5 readings within {stale_threshold_minutes} minutes."

    if freshness == "stale" and age_minutes is not None:
        return (
            f"Cached measurement expired ({age_minutes} minutes old; "
            f"limit {stale_threshold_minutes} minutes)."
        )

    return "Cached measurement timestamp is unavailable or invalid."


class LeaderboardService:
    """Coordinates SQLite persistence, rate-limited OpenAQ refreshes, and city medians."""

    def __init__(
        self,
        settings: Settings,
        client: OpenAQClient | None = None,
        sleep_fn: SleepFn = asyncio.sleep,
        request_pause_seconds: float = 0.15,
    ) -> None:
        self._settings = settings
        self._client = client or OpenAQClient(settings)
        self._sleep = sleep_fn
        self._request_pause_seconds = request_pause_seconds

    @property
    def db_path(self) -> Path:
        return self._settings.leaderboard_db_path

    def initialize(self, registry_path: Path = VERIFIED_CITIES_PATH) -> dict[str, int]:
        """Initialize SQLite schema and seed verified cities and stations."""
        init_db(self.db_path)
        return seed_verified_cities(
            self.db_path,
            registry_path=registry_path,
            max_stations_per_city=self._settings.leaderboard_max_stations_per_city,
        )

    def is_refresh_due(self, now_utc: datetime | None = None) -> bool:
        """Check whether the cached leaderboard has exceeded leaderboard_refresh_minutes."""
        init_db(self.db_path)
        last_run = get_last_successful_refresh(self.db_path)
        if last_run is None or not last_run.get("completed_at_utc"):
            return True

        last_dt = parse_utc_timestamp(last_run["completed_at_utc"])
        if last_dt is None:
            return True

        reference_now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
        elapsed_minutes = (reference_now - last_dt).total_seconds() / 60.0
        return elapsed_minutes >= self._settings.leaderboard_refresh_minutes

    async def refresh_if_due(
        self,
        now_utc: datetime | None = None,
        registry_path: Path = VERIFIED_CITIES_PATH,
    ) -> dict[str, Any] | None:
        """Refresh snapshots only if the configured cache interval has elapsed."""
        init_db(self.db_path)
        if not list_enabled_cities_with_stations(self.db_path):
            self.initialize(registry_path=registry_path)
        if not self.is_refresh_due(now_utc=now_utc):
            return None
        return await self.refresh_leaderboard(now_utc=now_utc, registry_path=registry_path)

    async def _respect_rate_limit(self) -> None:
        rate = getattr(self._client, "last_rate_limit", None) or {}
        remaining = rate.get("remaining")
        reset_seconds = rate.get("reset")
        if remaining is not None and remaining <= 2:
            await self._sleep(float(max(1, (reset_seconds or 60) + 1)))
        elif self._request_pause_seconds > 0:
            await self._sleep(self._request_pause_seconds)

    async def refresh_leaderboard(
        self,
        now_utc: datetime | None = None,
        registry_path: Path = VERIFIED_CITIES_PATH,
    ) -> dict[str, Any]:
        """Fetch fresh PM2.5 readings for enabled stations and save city snapshots."""
        init_db(self.db_path)
        cities = list_enabled_cities_with_stations(self.db_path)
        if not cities:
            self.initialize(registry_path=registry_path)
            cities = list_enabled_cities_with_stations(self.db_path)

        reference_now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
        started_at = _format_utc_iso(reference_now)
        run_id = start_refresh_run(self.db_path, started_at)

        requests_made = 0
        cities_updated = 0
        station_errors = 0

        try:
            api_key = self._client._require_api_key()
        except OpenAQConfigError as exc:
            finish_refresh_run(
                self.db_path,
                run_id,
                completed_at_utc=_format_utc_iso(datetime.now(timezone.utc)),
                status="failed",
                requests_made=0,
                cities_updated=0,
                error_message=str(exc),
            )
            return {
                "run_id": run_id,
                "status": "failed",
                "requests_made": 0,
                "cities_updated": 0,
                "station_errors": 0,
                "error_message": str(exc),
            }

        headers = {"X-API-Key": api_key}

        try:
            async with httpx.AsyncClient(
                headers=headers,
                timeout=self._settings.openaq_timeout_seconds,
            ) as http_client:
                for city in cities:
                    eligible_readings: list[dict[str, Any]] = []
                    city_errors: list[str] = []
                    selected_count = len(city["stations"])

                    for station in city["stations"]:
                        loc_id = int(station["location_id"])
                        sensor_id = int(station["pm25_sensor_id"])
                        station_unit = station.get("unit")
                        requests_made += 1

                        try:
                            raw = await self._client.fetch_station_latest_pm25(
                                location_id=loc_id,
                                sensor_id=sensor_id,
                                client=http_client,
                            )
                        except OpenAQUpstreamError as exc:
                            station_errors += 1
                            city_errors.append(f"station {loc_id}: fetch_error ({exc})")
                            await self._respect_rate_limit()
                            continue

                        await self._respect_rate_limit()

                        validated, reject_reason = _validate_station_reading(
                            raw,
                            fallback_unit=station_unit,
                            stale_threshold_minutes=self._settings.stale_threshold_minutes,
                            now_utc=reference_now,
                            max_future_skew_minutes=self._settings.max_future_skew_minutes,
                        )
                        if validated is None:
                            if reject_reason:
                                city_errors.append(f"station {loc_id}: {reject_reason}")
                            continue

                        eligible_readings.append(validated)

                    agg = aggregate_city_readings(
                        eligible_readings,
                        selected_station_count=selected_count,
                    )
                    error_note = "; ".join(city_errors) if city_errors else None
                    save_city_refresh_bundle(
                        self.db_path,
                        city_id=int(city["city_id"]),
                        readings=eligible_readings,
                        fetched_at_utc=started_at,
                        median_pm25=agg["median_pm25"],
                        selected_station_count=agg["selected_station_count"],
                        contributing_station_count=agg["contributing_station_count"],
                        latest_measured_at_utc=agg["latest_measured_at_utc"],
                        calculated_at_utc=started_at,
                        status=agg["status"],
                        confidence_category=agg["confidence_category"],
                        error_note=error_note,
                    )
                    cities_updated += 1
        except Exception as exc:
            finish_refresh_run(
                self.db_path,
                run_id,
                completed_at_utc=_format_utc_iso(datetime.now(timezone.utc)),
                status="failed",
                requests_made=requests_made,
                cities_updated=cities_updated,
                error_message=str(exc),
            )
            return {
                "run_id": run_id,
                "status": "failed",
                "requests_made": requests_made,
                "cities_updated": cities_updated,
                "station_errors": station_errors,
                "error_message": str(exc),
            }

        completed_ts = _format_utc_iso(
            reference_now if now_utc is not None else datetime.now(timezone.utc)
        )
        run_status = "partial" if station_errors > 0 else "completed"
        finish_refresh_run(
            self.db_path,
            run_id,
            completed_at_utc=completed_ts,
            status=run_status,
            requests_made=requests_made,
            cities_updated=cities_updated,
            error_message=f"{station_errors} station fetch(es) failed." if station_errors else None,
        )
        prune_old_records(
            self.db_path,
            reading_retention_days=self._settings.leaderboard_reading_retention_days,
            snapshot_retention_days=self._settings.leaderboard_snapshot_retention_days,
            now_utc=reference_now,
        )

        return {
            "run_id": run_id,
            "status": run_status,
            "requests_made": requests_made,
            "cities_updated": cities_updated,
            "station_errors": station_errors,
            "error_message": None,
        }

    def get_cached_leaderboard(self, now_utc: datetime | None = None) -> dict[str, Any]:
        """Read latest cached snapshots and enforce freshness and confidence rules."""
        init_db(self.db_path)
        reference_now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
        rows = get_latest_city_snapshots(self.db_path)
        last_refresh = get_last_successful_refresh(self.db_path)

        ranked_entries: list[dict[str, Any]] = []
        limited_entries: list[dict[str, Any]] = []
        unavailable_entries: list[dict[str, Any]] = []

        for row in rows:
            measured_utc = row.get("latest_measured_at_utc")
            freshness, age_minutes = classify_measurement_freshness(
                measured_at_utc=measured_utc,
                stale_threshold_minutes=self._settings.stale_threshold_minutes,
                now_utc=reference_now,
                max_future_skew_minutes=self._settings.max_future_skew_minutes,
            )

            selected_count = (
                row.get("selected_station_count")
                if row.get("snapshot_id") is not None
                else row.get("configured_station_count", 0)
            )
            contributing_count = (
                row.get("contributing_station_count")
                if row.get("contributing_station_count") is not None
                else row.get("station_count", 0)
            )
            snapshot_refreshed_utc = row.get("calculated_at_utc") or (
                last_refresh.get("completed_at_utc") if last_refresh else None
            )

            if (
                row.get("median_pm25") is None
                or float(row["median_pm25"]) < 0.0
                or freshness != "current"
                or contributing_count <= 0
                or age_minutes is None
            ):
                unavailable_entries.append(
                    {
                        "city": row["city"],
                        "country": row["country"],
                        "region": row.get("region", ""),
                        "median_pm25": None,
                        "contributing_station_count": 0,
                        "selected_station_count": int(selected_count or 0),
                        "confidence_category": "UNAVAILABLE",
                        "reason": _build_unavailable_reason(
                            row,
                            freshness,
                            age_minutes,
                            self._settings.stale_threshold_minutes,
                        ),
                        "latest_measured_at_utc": measured_utc,
                        "last_refreshed_utc": snapshot_refreshed_utc,
                        "age_minutes": age_minutes,
                    }
                )
            elif contributing_count == 1 or row.get("confidence_category") == "LIMITED":
                limited_entries.append(
                    {
                        "city": row["city"],
                        "country": row["country"],
                        "region": row.get("region", ""),
                        "median_pm25": row["median_pm25"],
                        "unit": "µg/m³",
                        "contributing_station_count": 1,
                        "selected_station_count": int(selected_count or 1),
                        "confidence_category": "LIMITED",
                        "latest_measured_at_utc": measured_utc,
                        "last_refreshed_utc": snapshot_refreshed_utc,
                        "age_minutes": age_minutes,
                        "note": (
                            "Single contributing regulatory station; kept separate from the main "
                            "ranking (requires at least 2 contributing stations for HIGH confidence)."
                        ),
                    }
                )
            else:
                ranked_entries.append(
                    {
                        "city": row["city"],
                        "country": row["country"],
                        "region": row.get("region", ""),
                        "median_pm25": row["median_pm25"],
                        "unit": "µg/m³",
                        "contributing_station_count": int(contributing_count),
                        "selected_station_count": int(selected_count or contributing_count),
                        "confidence_category": "HIGH",
                        "latest_measured_at_utc": measured_utc,
                        "last_refreshed_utc": snapshot_refreshed_utc,
                        "age_minutes": age_minutes,
                    }
                )

        ranked_entries.sort(key=lambda item: (-item["median_pm25"], item["city"]))
        for idx, item in enumerate(ranked_entries, start=1):
            item["rank"] = idx

        limited_entries.sort(key=lambda item: (-item["median_pm25"], item["city"]))
        unavailable_entries.sort(key=lambda item: item["city"])

        last_refreshed_utc = last_refresh.get("completed_at_utc") if last_refresh else None
        last_refresh_status = last_refresh.get("status") if last_refresh else None
        refresh_freshness, refresh_age_minutes = classify_measurement_freshness(
            measured_at_utc=last_refreshed_utc,
            stale_threshold_minutes=self._settings.leaderboard_refresh_minutes,
            now_utc=reference_now,
            max_future_skew_minutes=self._settings.max_future_skew_minutes,
        )

        if last_refreshed_utc is None or refresh_age_minutes is None:
            cache_freshness = "empty"
        elif refresh_freshness == "current":
            cache_freshness = "current"
        else:
            cache_freshness = "refresh_overdue"

        has_any_snapshot = any(row.get("snapshot_id") is not None for row in rows)
        has_expired_measurement = any(
            entry.get("latest_measured_at_utc") is not None for entry in unavailable_entries
        )

        if len(rows) == 0 or (last_refreshed_utc is None and not has_any_snapshot):
            measurement_freshness = "empty"
        elif ranked_entries or limited_entries:
            measurement_freshness = "current"
        elif has_expired_measurement or any(
            "stale" in (row.get("error_note") or "") for row in rows
        ):
            measurement_freshness = "stale"
        else:
            measurement_freshness = "unavailable"

        return {
            "metadata": {
                "title": "Monitored Cities — Global Snapshot",
                "scope_note": (
                    "Curated benchmark of monitored cities with active regulatory PM2.5 stations "
                    "on OpenAQ v3; does not represent all cities worldwide."
                ),
                "last_refreshed_utc": last_refreshed_utc,
                "last_refresh_status": last_refresh_status,
                "data_freshness": measurement_freshness,
                "cache_freshness": cache_freshness,
                "measurement_freshness": measurement_freshness,
                "refresh_age_minutes": refresh_age_minutes,
                "stale_threshold_minutes": self._settings.stale_threshold_minutes,
                "refresh_interval_minutes": self._settings.leaderboard_refresh_minutes,
                "monitored_city_count": len(rows),
                "ranked_city_count": len(ranked_entries),
                "limited_city_count": len(limited_entries),
                "unavailable_city_count": len(unavailable_entries),
            },
            "ranked_cities": ranked_entries,
            "limited_cities": limited_entries,
            "unavailable_cities": unavailable_entries,
        }
