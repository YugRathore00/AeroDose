"""FastAPI application entrypoint for the AeroDose backend."""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.routers.air_quality import router as air_quality_router
from app.routers.geocoding import router as geocoding_router
from app.routers.leaderboard import router as leaderboard_router
from app.routers.modelled import router as modelled_router


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    settings = get_settings()

    app = FastAPI(
        title="AeroDose API",
        version="0.1.0",
        description="Backend proxy and normalizer for OpenAQ API v3 PM2.5 telemetry.",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_credentials=False,
        allow_methods=["GET"],
        allow_headers=["*"],
    )

    app.include_router(air_quality_router)
    app.include_router(geocoding_router)
    app.include_router(leaderboard_router)
    app.include_router(modelled_router)
    return app


app = create_app()
