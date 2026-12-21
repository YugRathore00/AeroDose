"""Air-quality, caching, health, and readiness API routes."""

from datetime import datetime, timezone
import logging
from pathlib import Path
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Query

from app.cams_db import get_last_cams_ingestion_run, get_latest_ready_cycle
from app.config import Settings, get_settings
from app.schemas import (
    AirQualityTrendsResponse,
    CamsReadiness,
    DatabaseReadiness,
    HealthResponse,
    LocalAirQualityResponse,
    ReadinessResponse,
    TrendPeriod,
)
from app.services.openaq_client import (
    OpenAQClient,
    OpenAQConfigError,
    OpenAQUpstreamError,
)
from app.services.ttl_cache import AsyncTTLCache

LOGGER = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["air-quality"])

_local_cache: AsyncTTLCache[LocalAirQualityResponse] | None = None
_local_cache_cfg: tuple[int, int] | None = None
_trends_cache: AsyncTTLCache[AirQualityTrendsResponse] | None = None
_trends_cache_cfg: tuple[int, int] | None = None


def get_local_cache(settings: Settings) -> AsyncTTLCache[LocalAirQualityResponse]:
    """Return process-wide TTL cache for /api/air-quality/local."""
    global _local_cache, _local_cache_cfg
    cfg = (settings.openaq_local_cache_seconds, settings.openaq_cache_max_entries)
    if _local_cache is None or _local_cache_cfg != cfg:
        _local_cache = AsyncTTLCache(ttl_seconds=cfg[0], max_entries=cfg[1])
        _local_cache_cfg = cfg
    return _local_cache


def get_trends_cache(settings: Settings) -> AsyncTTLCache[AirQualityTrendsResponse]:
    """Return process-wide TTL cache for /api/air-quality/trends."""
    global _trends_cache, _trends_cache_cfg
    cfg = (settings.openaq_trends_cache_seconds, settings.openaq_cache_max_entries)
    if _trends_cache is None or _trends_cache_cfg != cfg:
        _trends_cache = AsyncTTLCache(ttl_seconds=cfg[0], max_entries=cfg[1])
        _trends_cache_cfg = cfg
    return _trends_cache


def reset_openaq_caches() -> None:
    """Clear in-memory OpenAQ caches (used by automated tests)."""
    if _local_cache is not None:
        _local_cache.clear()
    if _trends_cache is not None:
        _trends_cache.clear()


def get_openaq_client(settings: Settings = Depends(get_settings)) -> OpenAQClient:
    """Provide an OpenAQClient configured from application settings."""
    return OpenAQClient(settings)


def _check_sqlite_readable(db_path: Path) -> str:
    if not db_path.is_file():
        return "missing"
    conn = None
    try:
        conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
        return "ready"
    except Exception:
        LOGGER.warning("SQLite readiness check failed for configured database.")
        return "error"
    finally:
        if conn is not None:
            conn.close()


def _check_cams_readiness(settings: Settings) -> tuple[DatabaseReadiness, CamsReadiness]:
    db_status = _check_sqlite_readable(settings.cams_db_path)
    if db_status == "missing":
        return DatabaseReadiness(status="missing"), CamsReadiness(status="missing")
    if db_status == "error":
        return DatabaseReadiness(status="error"), CamsReadiness(status="error")

    try:
        latest = get_latest_ready_cycle(settings.cams_db_path)
        last_run = get_last_cams_ingestion_run(settings.cams_db_path)
    except Exception:
        LOGGER.warning("CAMS metadata readiness query failed.")
        return DatabaseReadiness(status="error"), CamsReadiness(status="error")

    last_status = str((last_run or {}).get("status") or "none")
    if last_status not in ("running", "completed", "skipped", "failed", "none"):
        last_status = "none"
    last_completed = (last_run or {}).get("completed_at_utc")

    if latest is None:
        return (
            DatabaseReadiness(status="ready"),
            CamsReadiness(
                status="missing",
                last_ingestion_status=last_status,
                last_ingestion_completed_utc=last_completed,
            ),
        )

    ref_iso = str(latest["forecast_reference_time_utc"])
    ref_dt = datetime.fromisoformat(ref_iso.replace("Z", "+00:00"))
    age_hours = max(0.0, (datetime.now(timezone.utc) - ref_dt).total_seconds() / 3600.0)
    cams_status = "ready" if age_hours <= settings.cams_stale_hours else "stale"
    return (
        DatabaseReadiness(status="ready"),
        CamsReadiness(
            status=cams_status,
            latest_reference_time_utc=ref_iso,
            cycle_age_hours=round(age_hours, 1),
            last_ingestion_status=last_status,
            last_ingestion_completed_utc=last_completed,
        ),
    )


@router.get("/health", response_model=HealthResponse)
def health_check(settings: Settings = Depends(get_settings)) -> HealthResponse:
    """Report backend liveness without exposing API keys."""
    key = settings.openaq_api_key
    is_configured = bool(key and key != "your_openaq_api_key_here")
    return HealthResponse(
        status="ok",
        service="aerodose-backend",
        openaq_key_configured=is_configured,
        stale_threshold_minutes=settings.stale_threshold_minutes,
    )


@router.get("/health/ready", response_model=ReadinessResponse)
def readiness_check(settings: Settings = Depends(get_settings)) -> ReadinessResponse:
    """Report backend/DB readiness separately from CAMS availability.

    Never calls Copernicus ADS or OpenAQ and never exposes filesystem paths,
    credentials, or raw exception strings. Missing or stale CAMS data does not
    mark the overall API unhealthy.
    """
    key = settings.openaq_api_key
    is_configured = bool(key and key != "your_openaq_api_key_here")
    leaderboard_status = _check_sqlite_readable(settings.leaderboard_db_path)
    cams_db, cams = _check_cams_readiness(settings)

    overall = "degraded" if leaderboard_status == "error" or cams_db.status == "error" else "ok"
    return ReadinessResponse(
        status=overall,
        service="aerodose-backend",
        openaq_key_configured=is_configured,
        leaderboard_db=DatabaseReadiness(status=leaderboard_status),
        cams_meta_db=cams_db,
        cams=cams,
    )


@router.get("/air-quality/local", response_model=LocalAirQualityResponse)
async def get_local_air_quality(
    lat: float = Query(..., ge=-90.0, le=90.0, description="Latitude in decimal degrees"),
    lon: float = Query(..., ge=-180.0, le=180.0, description="Longitude in decimal degrees"),
    radius: int = Query(
        10000,
        gt=0,
        le=25000,
        description="Search radius in meters (OpenAQ v3 maximum is 25000)",
    ),
    settings: Settings = Depends(get_settings),
    client: OpenAQClient = Depends(get_openaq_client),
) -> LocalAirQualityResponse:
    """Return latest PM2.5 measurement from a nearby OpenAQ v3 station (TTL cached)."""
    cache = get_local_cache(settings)
    cache_key = ("local", f"{lat:.5f}", f"{lon:.5f}", radius)
    try:
        result, cache_hit = await cache.get_or_load(
            cache_key,
            lambda: client.fetch_local_pm25(lat=lat, lon=lon, radius=radius),
        )
        LOGGER.debug("OpenAQ local cache %s", "hit" if cache_hit else "miss")
        return result
    except OpenAQConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except OpenAQUpstreamError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.get("/air-quality/trends", response_model=AirQualityTrendsResponse)
async def get_air_quality_trends(
    sensor_id: int = Query(
        ...,
        gt=0,
        description="OpenAQ PM2.5 sensor ID from the selected monitoring station",
    ),
    period: TrendPeriod = Query(
        "24h",
        description="Historical window: 24h (hourly), 7d (hourly), or 30d (daily)",
    ),
    settings: Settings = Depends(get_settings),
    client: OpenAQClient = Depends(get_openaq_client),
) -> AirQualityTrendsResponse:
    """Return historical hourly or daily PM2.5 measurements for a sensor (TTL cached)."""
    cache = get_trends_cache(settings)
    cache_key = ("trends", sensor_id, period)
    try:
        result, cache_hit = await cache.get_or_load(
            cache_key,
            lambda: client.fetch_sensor_trends(sensor_id=sensor_id, period=period),
        )
        LOGGER.debug("OpenAQ trends cache %s", "hit" if cache_hit else "miss")
        return result
    except OpenAQConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except OpenAQUpstreamError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
