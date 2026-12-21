"""Cached Smog Olympics leaderboard API routes."""

from fastapi import APIRouter, Depends

from app.config import Settings, get_settings
from app.schemas import SmogOlympicsResponse
from app.services.leaderboard_service import LeaderboardService

router = APIRouter(prefix="/api", tags=["leaderboard"])


def get_leaderboard_service(settings: Settings = Depends(get_settings)) -> LeaderboardService:
    """Provide a LeaderboardService configured from application settings."""
    return LeaderboardService(settings)


@router.get("/leaderboard/smog-olympics", response_model=SmogOlympicsResponse)
def get_smog_olympics_leaderboard(
    service: LeaderboardService = Depends(get_leaderboard_service),
) -> SmogOlympicsResponse:
    """Return cached PM2.5 leaderboard exclusively from SQLite (zero OpenAQ calls)."""
    return SmogOlympicsResponse(**service.get_cached_leaderboard())
