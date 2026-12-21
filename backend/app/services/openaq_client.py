"""Async HTTP client for OpenAQ API v3."""

from datetime import datetime, timedelta, timezone
from typing import Any
import httpx

from app.config import Settings
from app.schemas import (
    AirQualityTrendsResponse,
    LocalAirQualityResponse,
    PM25Measurement,
    StationInfo,
    TrendGranularity,
    TrendPeriod,
    TrendPoint,
)
from app.services.freshness import classify_measurement_freshness, parse_utc_timestamp

PM25_PARAMETER_ID = 2
MAX_CANDIDATE_STATIONS = 5
TREND_PAGE_LIMIT = 100
MAX_TREND_PAGES = 5


class OpenAQConfigError(Exception):
    """Raised when the OpenAQ API key is missing or not configured."""


class OpenAQUpstreamError(Exception):
    """Raised when OpenAQ API v3 returns an error or times out."""

    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


def _extract_pm25_sensors(location_data: dict[str, Any]) -> dict[int, str]:
    """Map PM2.5 sensor IDs to their reported unit strings."""
    sensors_by_id: dict[int, str] = {}
    for sensor in location_data.get("sensors") or []:
        param = sensor.get("parameter") or {}
        param_id = param.get("id")
        param_name = str(param.get("name") or "").lower()
        if param_id == PM25_PARAMETER_ID or param_name == "pm25":
            sensor_id = sensor.get("id")
            if isinstance(sensor_id, int):
                sensors_by_id[sensor_id] = str(param.get("units") or "µg/m³")
    return sensors_by_id


def _build_station_info(
    location_data: dict[str, Any],
    pm25_sensor_id: int | None = None,
) -> StationInfo:
    """Normalize an OpenAQ location object into StationInfo."""
    coords = location_data.get("coordinates") or {}
    country_raw = location_data.get("country")
    if isinstance(country_raw, dict):
        country = country_raw.get("name") or country_raw.get("code")
    else:
        country = country_raw

    return StationInfo(
        id=int(location_data["id"]),
        name=str(location_data.get("name") or f"Station #{location_data['id']}"),
        locality=location_data.get("locality"),
        country=country,
        latitude=coords.get("latitude"),
        longitude=coords.get("longitude"),
        distance_meters=location_data.get("distance"),
        pm25_sensor_id=pm25_sensor_id,
    )


def _format_utc_iso(dt: datetime) -> str:
    """Format a timezone-aware UTC datetime as OpenAQ ISO-8601 Z string."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalize_trend_bucket(item: dict[str, Any]) -> TrendPoint | None:
    """Validate and convert one OpenAQ /hours or /days entry into a TrendPoint."""
    value = item.get("value")
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None

    param = item.get("parameter") or {}
    param_id = param.get("id")
    param_name = str(param.get("name") or "").lower()
    if param_id is not None and param_id != PM25_PARAMETER_ID and param_name != "pm25":
        return None

    period = item.get("period") or {}
    dt_from = period.get("datetimeFrom") or {}
    dt_to = period.get("datetimeTo") or {}
    start_utc = dt_from.get("utc")
    end_utc = dt_to.get("utc")

    if parse_utc_timestamp(start_utc) is None or parse_utc_timestamp(end_utc) is None:
        return None

    coverage = item.get("coverage") or {}
    pct_cov = coverage.get("percentCoverage")
    coverage_percent = (
        round(float(pct_cov), 1)
        if isinstance(pct_cov, (int, float)) and not isinstance(pct_cov, bool)
        else None
    )

    return TrendPoint(
        period_start_utc=str(start_utc),
        period_end_utc=str(end_utc),
        period_start_local=dt_from.get("local"),
        period_end_local=dt_to.get("local"),
        value=round(float(value), 2),
        unit=str(param.get("units") or "µg/m³"),
        coverage_percent=coverage_percent,
    )


class OpenAQClient:
    """Handles authenticated requests to OpenAQ API v3."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self.last_rate_limit: dict[str, int | None] = {"remaining": None, "reset": None}

    @staticmethod
    def _parse_rate_header(headers: httpx.Headers, name: str) -> int | None:
        raw = headers.get(name)
        if raw is None:
            return None
        try:
            return int(float(raw))
        except ValueError:
            return None

    def _require_api_key(self) -> str:
        api_key = self._settings.openaq_api_key
        if not api_key or api_key == "your_openaq_api_key_here":
            raise OpenAQConfigError(
                "OPENAQ_API_KEY is not configured on the backend."
            )
        return api_key

    async def _get_json(
        self,
        client: httpx.AsyncClient,
        path: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self._settings.openaq_base_url}{path}"
        try:
            response = await client.get(url, params=params)
        except httpx.TimeoutException as exc:
            raise OpenAQUpstreamError(
                "Timed out while waiting for OpenAQ API v3.",
                status_code=504,
            ) from exc
        except httpx.HTTPError as exc:
            raise OpenAQUpstreamError(
                "Failed to connect to OpenAQ API v3.",
                status_code=502,
            ) from exc

        self.last_rate_limit = {
            "remaining": self._parse_rate_header(response.headers, "x-ratelimit-remaining"),
            "reset": self._parse_rate_header(response.headers, "x-ratelimit-reset"),
        }

        if response.status_code in (401, 403):
            raise OpenAQUpstreamError(
                "OpenAQ API v3 rejected the server API key.",
                status_code=502,
            )
        if response.status_code == 404:
            raise OpenAQUpstreamError(
                "Requested OpenAQ resource was not found.",
                status_code=404,
            )
        if response.status_code == 429:
            raise OpenAQUpstreamError(
                "OpenAQ API v3 rate limit reached. Please retry shortly.",
                status_code=503,
            )
        if response.status_code >= 500:
            raise OpenAQUpstreamError(
                "OpenAQ API v3 is temporarily unavailable.",
                status_code=503,
            )
        if response.status_code >= 400:
            raise OpenAQUpstreamError(
                f"OpenAQ API v3 returned unexpected status {response.status_code}.",
                status_code=502,
            )

        try:
            return response.json()
        except ValueError as exc:
            raise OpenAQUpstreamError(
                "OpenAQ API v3 returned invalid JSON.",
                status_code=502,
            ) from exc

    async def fetch_local_pm25(
        self,
        lat: float,
        lon: float,
        radius: int = 10000,
    ) -> LocalAirQualityResponse:
        """Discover nearby PM2.5 stations and return the latest reading."""
        api_key = self._require_api_key()
        headers = {"X-API-Key": api_key}

        async with httpx.AsyncClient(
            headers=headers,
            timeout=self._settings.openaq_timeout_seconds,
        ) as client:
            locations_payload = await self._get_json(
                client,
                "/locations",
                params={
                    "coordinates": f"{lat:.4f},{lon:.4f}",
                    "radius": radius,
                    "parameters_id": PM25_PARAMETER_ID,
                    "limit": 10,
                },
            )
            locations = locations_payload.get("results") or []

            if not locations:
                return LocalAirQualityResponse(
                    status="unavailable",
                    stale_threshold_minutes=self._settings.stale_threshold_minutes,
                    message="No PM2.5 monitoring stations found within the requested radius.",
                    station=None,
                    measurement=None,
                )

            stale_fallback: LocalAirQualityResponse | None = None
            first_pm25_sensors = _extract_pm25_sensors(locations[0])
            first_sensor_id = next(iter(first_pm25_sensors), None)
            first_station = _build_station_info(locations[0], pm25_sensor_id=first_sensor_id)

            for location in locations[:MAX_CANDIDATE_STATIONS]:
                pm25_sensors = _extract_pm25_sensors(location)
                if not pm25_sensors:
                    continue

                default_sensor_id = next(iter(pm25_sensors), None)
                station_info = _build_station_info(location, pm25_sensor_id=default_sensor_id)
                latest_payload = await self._get_json(
                    client,
                    f"/locations/{station_info.id}/latest",
                )
                latest_results = latest_payload.get("results") or []

                candidate = self._match_pm25_reading(
                    station_info=station_info,
                    pm25_sensors=pm25_sensors,
                    latest_results=latest_results,
                )
                if candidate is None:
                    continue

                if candidate.status == "current":
                    return candidate
                if candidate.status == "stale" and stale_fallback is None:
                    stale_fallback = candidate

            if stale_fallback is not None:
                return stale_fallback

            return LocalAirQualityResponse(
                status="unavailable",
                stale_threshold_minutes=self._settings.stale_threshold_minutes,
                message="Nearby PM2.5 stations currently have no available measurements.",
                station=first_station,
                measurement=None,
            )

    def _match_pm25_reading(
        self,
        station_info: StationInfo,
        pm25_sensors: dict[int, str],
        latest_results: list[dict[str, Any]],
    ) -> LocalAirQualityResponse | None:
        """Select and normalize the latest PM2.5 measurement for a station."""
        for reading in latest_results:
            sensor_id = reading.get("sensorsId")
            if sensor_id not in pm25_sensors:
                continue

            value = reading.get("value")
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                continue

            dt_info = reading.get("datetime") or {}
            measured_at_utc = dt_info.get("utc")
            measured_at_local = dt_info.get("local")

            freshness, age_minutes = classify_measurement_freshness(
                measured_at_utc=measured_at_utc,
                stale_threshold_minutes=self._settings.stale_threshold_minutes,
            )
            if freshness == "unavailable" or age_minutes is None:
                continue

            message = (
                None
                if freshness == "current"
                else (
                    f"Latest measurement is {age_minutes} minutes old, exceeding "
                    f"AeroDose's {self._settings.stale_threshold_minutes}-minute "
                    "freshness threshold."
                )
            )

            matched_station = station_info.model_copy(update={"pm25_sensor_id": int(sensor_id)})

            return LocalAirQualityResponse(
                status=freshness,
                stale_threshold_minutes=self._settings.stale_threshold_minutes,
                message=message,
                station=matched_station,
                measurement=PM25Measurement(
                    sensor_id=int(sensor_id),
                    value=round(float(value), 2),
                    unit=pm25_sensors[sensor_id],
                    measured_at_utc=str(measured_at_utc),
                    measured_at_local=measured_at_local,
                    age_minutes=age_minutes,
                ),
            )

        return None

    async def fetch_sensor_trends(
        self,
        sensor_id: int,
        period: TrendPeriod,
        now_utc: datetime | None = None,
    ) -> AirQualityTrendsResponse:
        """Fetch historical hourly or daily PM2.5 data for a specific OpenAQ sensor."""
        api_key = self._require_api_key()
        headers = {"X-API-Key": api_key}
        reference_now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)

        if period == "24h":
            endpoint = f"/sensors/{sensor_id}/hours"
            granularity: TrendGranularity = "hourly"
            window_start = reference_now - timedelta(hours=24)
            expected_points = 24
            base_params: dict[str, Any] = {
                "datetime_from": _format_utc_iso(window_start),
                "datetime_to": _format_utc_iso(reference_now),
            }
        elif period == "7d":
            endpoint = f"/sensors/{sensor_id}/hours"
            granularity = "hourly"
            window_start = reference_now - timedelta(days=7)
            expected_points = 168
            base_params = {
                "datetime_from": _format_utc_iso(window_start),
                "datetime_to": _format_utc_iso(reference_now),
            }
        else:
            endpoint = f"/sensors/{sensor_id}/days"
            granularity = "daily"
            window_start = reference_now - timedelta(days=30)
            expected_points = 30
            # OpenAQ v3 /days filters on date_from/date_to (YYYY-MM-DD), not datetime_from.
            base_params = {
                "date_from": window_start.strftime("%Y-%m-%d"),
                "date_to": reference_now.strftime("%Y-%m-%d"),
            }

        raw_results: list[dict[str, Any]] = []
        async with httpx.AsyncClient(
            headers=headers,
            timeout=self._settings.openaq_timeout_seconds,
        ) as client:
            for page in range(1, MAX_TREND_PAGES + 1):
                payload = await self._get_json(
                    client,
                    endpoint,
                    params={
                        **base_params,
                        "limit": TREND_PAGE_LIMIT,
                        "page": page,
                    },
                )
                page_results = payload.get("results") or []
                raw_results.extend(page_results)
                if len(page_results) < TREND_PAGE_LIMIT:
                    break

        points_by_start: dict[str, TrendPoint] = {}
        for item in raw_results:
            point = _normalize_trend_bucket(item)
            if point is None:
                continue
            points_by_start[point.period_start_utc] = point

        sorted_points = sorted(
            points_by_start.values(),
            key=lambda p: parse_utc_timestamp(p.period_start_utc) or reference_now,
        )

        observed_points = len(sorted_points)
        unit = sorted_points[-1].unit if sorted_points else "µg/m³"
        coverage_percent = min(100.0, round((observed_points / expected_points) * 100.0, 1))
        is_incomplete = observed_points < expected_points

        if observed_points == 0:
            return AirQualityTrendsResponse(
                status="unavailable",
                sensor_id=sensor_id,
                period=period,
                granularity=granularity,
                unit=unit,
                window_start_utc=_format_utc_iso(window_start),
                window_end_utc=_format_utc_iso(reference_now),
                expected_points=expected_points,
                observed_points=0,
                coverage_percent=0.0,
                is_incomplete=True,
                message=(
                    f"No {granularity} PM2.5 measurements available for sensor "
                    f"#{sensor_id} in the last {period}."
                ),
                points=[],
            )

        incomplete_msg = (
            f"Partial historical coverage: {observed_points} of {expected_points} "
            f"{granularity} intervals reported."
            if is_incomplete
            else None
        )

        return AirQualityTrendsResponse(
            status="available",
            sensor_id=sensor_id,
            period=period,
            granularity=granularity,
            unit=unit,
            window_start_utc=_format_utc_iso(window_start),
            window_end_utc=_format_utc_iso(reference_now),
            expected_points=expected_points,
            observed_points=observed_points,
            coverage_percent=coverage_percent,
            is_incomplete=is_incomplete,
            message=incomplete_msg,
            points=sorted_points,
        )

    async def fetch_station_latest_pm25(
        self,
        location_id: int,
        sensor_id: int,
        client: httpx.AsyncClient | None = None,
    ) -> dict[str, Any] | None:
        """Fetch the latest reading for a known location_id and PM2.5 sensor_id."""
        if client is not None:
            payload = await self._get_json(client, f"/locations/{location_id}/latest")
        else:
            api_key = self._require_api_key()
            async with httpx.AsyncClient(
                headers={"X-API-Key": api_key},
                timeout=self._settings.openaq_timeout_seconds,
            ) as owned_client:
                payload = await self._get_json(owned_client, f"/locations/{location_id}/latest")

        for reading in payload.get("results") or []:
            if reading.get("sensorsId") != sensor_id:
                continue
            dt_info = reading.get("datetime") or {}
            param_info = reading.get("parameter") or {}
            return {
                "location_id": location_id,
                "sensor_id": sensor_id,
                "value": reading.get("value"),
                "unit": reading.get("unit") or param_info.get("units"),
                "measured_at_utc": dt_info.get("utc"),
                "measured_at_local": dt_info.get("local"),
            }

        return None
