"""Pydantic response schemas for AeroDose backend."""

from typing import Literal

from pydantic import BaseModel, Field

FreshnessStatus = Literal["current", "stale", "unavailable"]
TrendPeriod = Literal["24h", "7d", "30d"]
TrendGranularity = Literal["hourly", "daily"]


class HealthResponse(BaseModel):
    """Health check response without exposing secret values."""

    status: Literal["ok"]
    service: str
    openaq_key_configured: bool
    stale_threshold_minutes: int


class DatabaseReadiness(BaseModel):
    """Non-sensitive availability summary for a local SQLite database."""

    status: Literal["ready", "missing", "error"]


class CamsReadiness(BaseModel):
    """Non-sensitive availability summary for modelled CAMS forecast data."""

    status: Literal["ready", "stale", "missing", "error"]
    latest_reference_time_utc: str | None = None
    cycle_age_hours: float | None = None
    last_ingestion_status: Literal["running", "completed", "skipped", "failed", "none"] = "none"
    last_ingestion_completed_utc: str | None = None


class ReadinessResponse(BaseModel):
    """Combined readiness report separating API/DB health from CAMS availability."""

    status: Literal["ok", "degraded"]
    service: str
    openaq_key_configured: bool
    leaderboard_db: DatabaseReadiness
    cams_meta_db: DatabaseReadiness
    cams: CamsReadiness


class StationInfo(BaseModel):
    """Monitoring station metadata sourced from OpenAQ v3."""

    id: int
    name: str
    locality: str | None = None
    country: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    distance_meters: float | None = None
    pm25_sensor_id: int | None = None


class PM25Measurement(BaseModel):
    """Latest PM2.5 concentration reading from an OpenAQ monitoring station."""

    parameter: Literal["pm25"] = "pm25"
    sensor_id: int | None = None
    value: float
    unit: str
    measured_at_utc: str
    measured_at_local: str | None = None
    age_minutes: int = Field(ge=0)


class LocalAirQualityResponse(BaseModel):
    """Normalized local PM2.5 response for the Your Air dashboard."""

    status: FreshnessStatus
    stale_threshold_minutes: int
    message: str | None = None
    station: StationInfo | None = None
    measurement: PM25Measurement | None = None


class TrendPoint(BaseModel):
    """Single historical PM2.5 interval from OpenAQ v3."""

    period_start_utc: str
    period_end_utc: str
    period_start_local: str | None = None
    period_end_local: str | None = None
    value: float
    unit: str
    coverage_percent: float | None = None


class AirQualityTrendsResponse(BaseModel):
    """Normalized historical PM2.5 time series for a specific OpenAQ sensor."""

    status: Literal["available", "unavailable"]
    sensor_id: int
    period: TrendPeriod
    granularity: TrendGranularity
    unit: str = "µg/m³"
    window_start_utc: str
    window_end_utc: str
    expected_points: int = Field(ge=1)
    observed_points: int = Field(ge=0)
    coverage_percent: float = Field(ge=0.0, le=100.0)
    is_incomplete: bool
    message: str | None = None
    points: list[TrendPoint] = Field(default_factory=list)


ConfidenceCategory = Literal["HIGH", "LIMITED", "UNAVAILABLE"]


class RankedCityEntry(BaseModel):
    """HIGH-confidence city included in the numerical Smog Olympics ranking."""

    rank: int = Field(ge=1)
    city: str
    country: str
    region: str = ""
    median_pm25: float = Field(ge=0.0)
    unit: Literal["µg/m³"] = "µg/m³"
    contributing_station_count: int = Field(ge=2)
    selected_station_count: int = Field(ge=1)
    confidence_category: Literal["HIGH"] = "HIGH"
    latest_measured_at_utc: str
    last_refreshed_utc: str | None = None
    age_minutes: int = Field(ge=0)


class LimitedCityEntry(BaseModel):
    """LIMITED-confidence city (1 fresh station) reported separately from main ranking."""

    city: str
    country: str
    region: str = ""
    median_pm25: float = Field(ge=0.0)
    unit: Literal["µg/m³"] = "µg/m³"
    contributing_station_count: Literal[1] = 1
    selected_station_count: int = Field(ge=1)
    confidence_category: Literal["LIMITED"] = "LIMITED"
    latest_measured_at_utc: str
    last_refreshed_utc: str | None = None
    age_minutes: int = Field(ge=0)
    note: str


class UnavailableCityEntry(BaseModel):
    """City excluded from ranking because no fresh PM2.5 reading is available."""

    city: str
    country: str
    region: str = ""
    median_pm25: None = None
    contributing_station_count: Literal[0] = 0
    selected_station_count: int = Field(ge=0)
    confidence_category: Literal["UNAVAILABLE"] = "UNAVAILABLE"
    reason: str
    latest_measured_at_utc: str | None = None
    last_refreshed_utc: str | None = None
    age_minutes: int | None = None


class LeaderboardMetadata(BaseModel):
    """Snapshot, scope, and freshness metadata for the Smog Olympics leaderboard."""

    title: str
    scope_note: str
    last_refreshed_utc: str | None = None
    last_refresh_status: str | None = None
    data_freshness: Literal["current", "stale", "unavailable", "empty"]
    cache_freshness: Literal["current", "refresh_overdue", "empty"]
    measurement_freshness: Literal["current", "stale", "unavailable", "empty"]
    refresh_age_minutes: int | None = None
    stale_threshold_minutes: int = Field(ge=1)
    refresh_interval_minutes: int = Field(ge=1)
    monitored_city_count: int = Field(ge=0)
    ranked_city_count: int = Field(ge=0)
    limited_city_count: int = Field(ge=0)
    unavailable_city_count: int = Field(ge=0)


class SmogOlympicsResponse(BaseModel):
    """Full cached response for GET /api/leaderboard/smog-olympics."""

    metadata: LeaderboardMetadata
    ranked_cities: list[RankedCityEntry] = Field(default_factory=list)
    limited_cities: list[LimitedCityEntry] = Field(default_factory=list)
    unavailable_cities: list[UnavailableCityEntry] = Field(default_factory=list)


class ModelledCoordinates(BaseModel):
    """Latitude/longitude pair in decimal degrees."""

    latitude: float
    longitude: float


class ModelledGridCell(BaseModel):
    """Nearest CAMS grid cell selected for a modelled PM2.5 lookup."""

    latitude: float
    longitude: float
    resolution_deg: float = Field(gt=0)
    approx_resolution_km: float = Field(gt=0)
    distance_to_cell_center_km: float = Field(ge=0)
    mapping_method: Literal["nearest_grid_cell"] = "nearest_grid_cell"


class ModelledPM25(BaseModel):
    """Modelled surface PM2.5 concentration converted to µg/m³ at read time."""

    parameter: Literal["pm25"] = "pm25"
    value: float = Field(ge=0)
    unit: Literal["µg/m³"] = "µg/m³"
    raw_value: float = Field(ge=0)
    raw_unit: str


class ModelledForecastInfo(BaseModel):
    """Forecast cycle and valid-time metadata for a modelled PM2.5 estimate."""

    reference_time_utc: str
    valid_time_utc: str
    lead_time_hours: int = Field(ge=0)


class ModelledFreshnessInfo(BaseModel):
    """Freshness evaluation for the selected CAMS forecast cycle and valid time."""

    status: FreshnessStatus
    cycle_age_minutes: int | None = None
    valid_time_offset_minutes: int | None = None
    stale_threshold_hours: int = Field(ge=1)


class ModelledAttribution(BaseModel):
    """Required Copernicus licence and attribution metadata."""

    licence: str
    text: str


class ModelledAirQualityResponse(BaseModel):
    """Response schema for GET /api/air-quality/modelled (CAMS Global only)."""

    status: FreshnessStatus
    data_type: Literal["modelled"] = "modelled"
    source: str = "Copernicus CAMS Global"
    model_name: str = "cams-global-atmospheric-composition-forecasts"
    requested_location: ModelledCoordinates
    grid_cell: ModelledGridCell | None = None
    pm25: ModelledPM25 | None = None
    forecast: ModelledForecastInfo | None = None
    model_resolution: str = "0.4° (~44 km)"
    retrieved_at: str | None = None
    freshness: ModelledFreshnessInfo
    attribution: ModelledAttribution
    limitations: list[str] = Field(default_factory=list)
    message: str | None = None
