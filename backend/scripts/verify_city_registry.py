"""Milestone 5A: Rerunnable OpenAQ v3 regulatory PM2.5 station verification script.

Verifies which candidate cities have active regulatory (isMonitor=true) PM2.5
monitoring stations within 25 km and fresh measurements (<= STALE_THRESHOLD_MINUTES).
Writes full verification evidence and the eligible-only verified city registry.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
from typing import Any
import httpx

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import Settings, get_settings
from app.services.freshness import classify_measurement_freshness
from app.services.openaq_client import PM25_PARAMETER_ID, _extract_pm25_sensors

DATA_DIR = BACKEND_DIR / "app" / "data"
CANDIDATE_CITIES_PATH = DATA_DIR / "candidate_cities.json"
VERIFICATION_REPORT_PATH = DATA_DIR / "city_verification_report.json"
VERIFIED_CITIES_PATH = DATA_DIR / "verified_cities.json"

MAX_LOCATION_PAGES = 5
LOCATION_PAGE_LIMIT = 100


class VerificationError(Exception):
    """Raised when verification cannot proceed safely."""


class RateLimitedOpenAQSession:
    """Synchronous OpenAQ v3 client with header-based 60 req/min rate limiting."""

    def __init__(self, settings: Settings, request_pause_seconds: float = 0.15) -> None:
        if not settings.openaq_api_key or settings.openaq_api_key == "your_openaq_api_key_here":
            raise VerificationError("OPENAQ_API_KEY is not configured in backend/.env.")

        self._settings = settings
        self._pause = request_pause_seconds
        self.total_requests = 0
        self.rate_limit_pauses = 0
        self._client = httpx.Client(
            headers={"X-API-Key": settings.openaq_api_key},
            timeout=max(15.0, settings.openaq_timeout_seconds),
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> RateLimitedOpenAQSession:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    @staticmethod
    def _parse_int_header(headers: httpx.Headers, name: str) -> int | None:
        raw = headers.get(name)
        if raw is None:
            return None
        try:
            return int(float(raw))
        except ValueError:
            return None

    def get_json(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Perform a rate-limit-aware GET request against OpenAQ v3."""
        url = f"{self._settings.openaq_base_url}{path}"

        for attempt in range(4):
            self.total_requests += 1
            try:
                response = self._client.get(url, params=params)
            except httpx.HTTPError as exc:
                if attempt == 3:
                    raise VerificationError(f"Network error calling {path}: {exc}") from exc
                time.sleep(2.0 * (attempt + 1))
                continue

            remaining = self._parse_int_header(response.headers, "x-ratelimit-remaining")
            reset_seconds = self._parse_int_header(response.headers, "x-ratelimit-reset")

            if response.status_code == 429:
                wait_s = max(5, (reset_seconds or 60) + 1)
                self.rate_limit_pauses += 1
                print(f"  [rate-limit] HTTP 429 received; sleeping {wait_s}s...")
                time.sleep(wait_s)
                continue

            if response.status_code in (401, 403):
                raise VerificationError("OpenAQ API v3 rejected OPENAQ_API_KEY.")

            if response.status_code >= 500:
                if attempt == 3:
                    raise VerificationError(
                        f"OpenAQ server error {response.status_code} calling {path}."
                    )
                time.sleep(2.0 * (attempt + 1))
                continue

            if response.status_code >= 400:
                raise VerificationError(
                    f"Unexpected HTTP {response.status_code} calling {path}."
                )

            if remaining is not None and remaining <= 2:
                wait_s = max(1, (reset_seconds or 60) + 1)
                self.rate_limit_pauses += 1
                print(f"  [rate-limit] remaining={remaining}; pausing {wait_s}s...")
                time.sleep(wait_s)
            elif self._pause > 0:
                time.sleep(self._pause)

            return response.json()

        raise VerificationError(f"Exceeded retries calling {path}.")


def select_fresh_pm25_reading(
    pm25_sensors: dict[int, str],
    latest_results: list[dict[str, Any]],
    stale_threshold_minutes: int,
    now_utc: datetime,
) -> dict[str, Any] | None:
    """Return the freshest PM2.5 reading dictionary for a station's latest payload."""
    best_candidate: dict[str, Any] | None = None

    for reading in latest_results:
        sensor_id = reading.get("sensorsId")
        if sensor_id not in pm25_sensors:
            continue

        value = reading.get("value")
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            continue

        measured_at_utc = (reading.get("datetime") or {}).get("utc")
        measured_at_local = (reading.get("datetime") or {}).get("local")
        freshness, age_minutes = classify_measurement_freshness(
            measured_at_utc=measured_at_utc,
            stale_threshold_minutes=stale_threshold_minutes,
            now_utc=now_utc,
        )
        if freshness == "unavailable" or age_minutes is None:
            continue

        entry = {
            "sensor_id": int(sensor_id),
            "value": round(float(value), 2),
            "unit": pm25_sensors[sensor_id],
            "measured_at_utc": str(measured_at_utc),
            "measured_at_local": measured_at_local,
            "age_minutes": age_minutes,
            "freshness_status": freshness,
        }

        if best_candidate is None or entry["age_minutes"] < best_candidate["age_minutes"]:
            best_candidate = entry

    return best_candidate


def verify_single_city(
    session: RateLimitedOpenAQSession,
    candidate: dict[str, Any],
    search_radius_meters: int,
    stale_threshold_minutes: int,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Verify regulatory PM2.5 stations and fresh readings for one candidate city."""
    reference_now = now_utc or datetime.now(timezone.utc)
    lat = float(candidate["latitude"])
    lon = float(candidate["longitude"])

    raw_locations: list[dict[str, Any]] = []
    for page in range(1, MAX_LOCATION_PAGES + 1):
        payload = session.get_json(
            "/locations",
            params={
                "coordinates": f"{lat:.4f},{lon:.4f}",
                "radius": search_radius_meters,
                "parameters_id": PM25_PARAMETER_ID,
                "monitor": "true",
                "limit": LOCATION_PAGE_LIMIT,
                "page": page,
            },
        )
        page_results = payload.get("results") or []
        raw_locations.extend(page_results)
        if len(page_results) < LOCATION_PAGE_LIMIT:
            break

    regulatory_locations = [loc for loc in raw_locations if loc.get("isMonitor") is True]

    stations_with_sensors: list[dict[str, Any]] = []
    stations_within_threshold: list[dict[str, Any]] = []
    stations_with_recent_activity = 0
    best_observed_age_minutes: int | None = None

    for loc in regulatory_locations:
        pm25_sensors = _extract_pm25_sensors(loc)
        if not pm25_sensors:
            continue

        loc_id = int(loc["id"])
        loc_name = str(loc.get("name") or f"Station #{loc_id}")
        coords = loc.get("coordinates") or {}
        station_last_utc = (loc.get("datetimeLast") or {}).get("utc")
        station_freshness, station_age = classify_measurement_freshness(
            measured_at_utc=station_last_utc,
            stale_threshold_minutes=stale_threshold_minutes,
            now_utc=reference_now,
        )

        if station_age is not None and (
            best_observed_age_minutes is None or station_age < best_observed_age_minutes
        ):
            best_observed_age_minutes = station_age

        station_summary: dict[str, Any] = {
            "location_id": loc_id,
            "name": loc_name,
            "is_monitor": True,
            "latitude": coords.get("latitude"),
            "longitude": coords.get("longitude"),
            "distance_meters": loc.get("distance"),
            "pm25_sensor_ids": sorted(pm25_sensors.keys()),
            "station_last_utc": station_last_utc,
        }

        if station_freshness == "current":
            stations_with_recent_activity += 1
            latest_payload = session.get_json(f"/locations/{loc_id}/latest")
            latest_results = latest_payload.get("results") or []
            pm25_reading = select_fresh_pm25_reading(
                pm25_sensors=pm25_sensors,
                latest_results=latest_results,
                stale_threshold_minutes=stale_threshold_minutes,
                now_utc=reference_now,
            )

            if pm25_reading is not None:
                station_summary["latest_pm25_reading"] = pm25_reading
                if pm25_reading["freshness_status"] == "current":
                    stations_within_threshold.append(station_summary)
            else:
                station_summary["latest_pm25_reading"] = None
        else:
            station_summary["latest_pm25_reading"] = None

        stations_with_sensors.append(station_summary)

    eligible = len(stations_within_threshold) > 0
    ineligibility_reason = None
    if not eligible:
        if len(regulatory_locations) == 0:
            ineligibility_reason = (
                f"No regulatory PM2.5 stations (isMonitor=true) found within "
                f"{search_radius_meters // 1000} km."
            )
        elif len(stations_with_sensors) == 0:
            ineligibility_reason = "Regulatory stations found, but none expose a PM2.5 sensor."
        elif stations_with_recent_activity == 0:
            age_note = (
                f" (freshest station activity is {best_observed_age_minutes} min old)"
                if best_observed_age_minutes is not None
                else " (no station timestamps reported)"
            )
            ineligibility_reason = (
                f"Regulatory PM2.5 stations found, but none reported within "
                f"{stale_threshold_minutes} minutes{age_note}."
            )
        else:
            ineligibility_reason = (
                f"Stations had recent activity, but no PM2.5 sensor reading was within "
                f"{stale_threshold_minutes} minutes."
            )

    return {
        "city": candidate["city"],
        "country": candidate["country"],
        "region": candidate["region"],
        "coordinates": {
            "latitude": lat,
            "longitude": lon,
        },
        "search_radius_meters": search_radius_meters,
        "discovered_regulatory_stations": len(regulatory_locations),
        "stations_with_pm25_sensors": len(stations_with_sensors),
        "stations_within_180_minutes": len(stations_within_threshold),
        "eligible": eligible,
        "ineligibility_reason": ineligibility_reason,
        "eligible_stations": stations_within_threshold,
        "all_discovered_pm25_stations": stations_with_sensors,
    }


def build_verified_registry(report: dict[str, Any]) -> dict[str, Any]:
    """Extract only eligible cities with verified regulatory PM2.5 evidence."""
    eligible_cities = []
    for city_entry in report["cities"]:
        if not city_entry["eligible"]:
            continue

        eligible_cities.append(
            {
                "city": city_entry["city"],
                "country": city_entry["country"],
                "region": city_entry["region"],
                "coordinates": city_entry["coordinates"],
                "search_radius_meters": city_entry["search_radius_meters"],
                "eligible_station_count": city_entry["stations_within_180_minutes"],
                "stations": [
                    {
                        "location_id": st["location_id"],
                        "name": st["name"],
                        "latitude": st["latitude"],
                        "longitude": st["longitude"],
                        "distance_meters": st["distance_meters"],
                        "pm25_sensor_id": st["latest_pm25_reading"]["sensor_id"],
                        "unit": st["latest_pm25_reading"]["unit"],
                        "latest_measured_at_utc": st["latest_pm25_reading"]["measured_at_utc"],
                    }
                    for st in city_entry["eligible_stations"]
                ],
            }
        )

    return {
        "generated_at_utc": report["verified_at_utc"],
        "stale_threshold_minutes": report["stale_threshold_minutes"],
        "search_radius_meters": report["search_radius_meters"],
        "eligible_city_count": len(eligible_cities),
        "cities": eligible_cities,
    }


def run_verification() -> tuple[dict[str, Any], dict[str, Any]]:
    """Run verification across all candidate cities and save report + verified registry."""
    settings = get_settings()
    candidates_payload = json.loads(CANDIDATE_CITIES_PATH.read_text(encoding="utf-8"))
    search_radius = int(candidates_payload.get("search_radius_meters", 25000))
    candidates = candidates_payload["candidates"]

    verified_at = datetime.now(timezone.utc)
    city_results: list[dict[str, Any]] = []

    with RateLimitedOpenAQSession(settings) as session:
        for index, candidate in enumerate(candidates, start=1):
            print(f"[{index}/{len(candidates)}] Verifying {candidate['city']}, {candidate['country']}...")
            result = verify_single_city(
                session=session,
                candidate=candidate,
                search_radius_meters=search_radius,
                stale_threshold_minutes=settings.stale_threshold_minutes,
                now_utc=verified_at,
            )
            city_results.append(result)
            status_word = (
                f"ELIGIBLE ({result['stations_within_180_minutes']} fresh / "
                f"{result['discovered_regulatory_stations']} regulatory)"
                if result["eligible"]
                else f"INELIGIBLE ({result['ineligibility_reason']})"
            )
            print(f"  -> {status_word}")

        total_requests = session.total_requests
        rate_limit_pauses = session.rate_limit_pauses

    eligible_count = sum(1 for c in city_results if c["eligible"])
    ineligible_count = len(city_results) - eligible_count

    report = {
        "verified_at_utc": verified_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "stale_threshold_minutes": settings.stale_threshold_minutes,
        "search_radius_meters": search_radius,
        "total_candidates": len(city_results),
        "eligible_count": eligible_count,
        "ineligible_count": ineligible_count,
        "total_api_requests": total_requests,
        "rate_limit_pauses": rate_limit_pauses,
        "cities": city_results,
    }
    verified_registry = build_verified_registry(report)

    VERIFICATION_REPORT_PATH.write_text(json.dumps(report, indent=2), encoding="utf-8")
    VERIFIED_CITIES_PATH.write_text(json.dumps(verified_registry, indent=2), encoding="utf-8")

    return report, verified_registry


if __name__ == "__main__":
    report_data, registry_data = run_verification()
    print(
        f"\nCompleted: {report_data['eligible_count']}/{report_data['total_candidates']} "
        f"cities eligible. Total OpenAQ API requests: {report_data['total_api_requests']} "
        f"(rate-limit pauses: {report_data['rate_limit_pauses']})."
    )
    print(f"Saved report to {VERIFICATION_REPORT_PATH}")
    print(f"Saved verified registry to {VERIFIED_CITIES_PATH}")
