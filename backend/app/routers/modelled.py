"""Read-only CAMS Global modelled PM2.5 API route (Milestone 6C.1)."""

from fastapi import APIRouter, Depends, HTTPException, Query

from app.config import Settings, get_settings
from app.schemas import ModelledAirQualityResponse
from app.services.cams_reader import CamsModelledService

router = APIRouter(prefix="/api", tags=["air-quality-modelled"])


def get_cams_modelled_service(
    settings: Settings = Depends(get_settings),
) -> CamsModelledService:
    """Provide a CamsModelledService configured from application settings."""
    return CamsModelledService(settings)


@router.get("/air-quality/modelled", response_model=ModelledAirQualityResponse)
def get_modelled_air_quality(
    lat: float = Query(..., ge=-90.0, le=90.0, description="Latitude in decimal degrees"),
    lon: float = Query(..., ge=-180.0, le=180.0, description="Longitude in decimal degrees"),
    target_time_utc: str | None = Query(
        None,
        description="Optional ISO-8601 UTC target timestamp; defaults to current UTC time.",
    ),
    service: CamsModelledService = Depends(get_cams_modelled_service),
) -> ModelledAirQualityResponse:
    """Return nearest-grid-cell modelled PM2.5 from stored CAMS Global forecasts.

    Never calls OpenAQ or Copernicus ADS.
    """
    try:
        payload = service.get_modelled_pm25(
            lat=lat,
            lon=lon,
            target_time_utc=target_time_utc,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ModelledAirQualityResponse(**payload)
