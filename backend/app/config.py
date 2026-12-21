"""Backend configuration loaded from environment variables and backend/.env."""

from dataclasses import dataclass
from pathlib import Path
import os

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BACKEND_DIR / ".env")


@dataclass(frozen=True)
class Settings:
    """Application settings for the AeroDose backend."""

    openaq_api_key: str
    openaq_base_url: str
    openaq_timeout_seconds: float
    openaq_local_cache_seconds: int = 300
    openaq_trends_cache_seconds: int = 600
    openaq_cache_max_entries: int = 500
    stale_threshold_minutes: int = 180
    cors_origins: tuple[str, ...] = ("http://localhost:5173", "http://127.0.0.1:5173")
    leaderboard_db_path: Path = BACKEND_DIR / "app" / "data" / "aerodose.db"
    leaderboard_refresh_minutes: int = 45
    leaderboard_max_stations_per_city: int = 5
    leaderboard_reading_retention_days: int = 7
    leaderboard_snapshot_retention_days: int = 30
    max_future_skew_minutes: int = 5
    cams_data_dir: Path = BACKEND_DIR / "app" / "data" / "cams"
    cams_db_path: Path = BACKEND_DIR / "app" / "data" / "cams_meta.db"
    cams_lead_hours_max: int = 24
    cams_publication_delay_hours: int = 12
    cams_retention_days: int = 7
    cams_stale_hours: int = 36


def _resolve_db_path(raw_path: str) -> Path:
    candidate = Path(raw_path.strip())
    if candidate.is_absolute():
        return candidate
    return (BACKEND_DIR / candidate).resolve()


def _resolve_backend_path(raw_path: str) -> Path:
    candidate = Path(raw_path.strip())
    if candidate.is_absolute():
        return candidate
    return (BACKEND_DIR / candidate).resolve()


def _parse_int_env(name: str, default: int, minimum: int = 1) -> int:
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except ValueError:
        return default


def get_settings() -> Settings:
    """Read configuration from environment variables with safe defaults."""
    load_dotenv(BACKEND_DIR / ".env")

    raw_origins = os.getenv(
        "CORS_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173",
    )
    cors_origins = tuple(
        origin.strip() for origin in raw_origins.split(",") if origin.strip()
    )

    try:
        timeout = max(1.0, float(os.getenv("OPENAQ_TIMEOUT_SECONDS", "10.0")))
    except ValueError:
        timeout = 10.0

    return Settings(
        openaq_api_key=os.getenv("OPENAQ_API_KEY", "").strip(),
        openaq_base_url=os.getenv("OPENAQ_BASE_URL", "https://api.openaq.org/v3").rstrip("/"),
        openaq_timeout_seconds=timeout,
        openaq_local_cache_seconds=_parse_int_env("OPENAQ_LOCAL_CACHE_SECONDS", 300, minimum=0),
        openaq_trends_cache_seconds=_parse_int_env("OPENAQ_TRENDS_CACHE_SECONDS", 600, minimum=0),
        openaq_cache_max_entries=_parse_int_env("OPENAQ_CACHE_MAX_ENTRIES", 500, minimum=1),
        stale_threshold_minutes=_parse_int_env("STALE_THRESHOLD_MINUTES", 180, minimum=1),
        cors_origins=cors_origins,
        leaderboard_db_path=_resolve_db_path(
            os.getenv("LEADERBOARD_DB_PATH", "app/data/aerodose.db")
        ),
        leaderboard_refresh_minutes=_parse_int_env("LEADERBOARD_REFRESH_MINUTES", 45, minimum=5),
        leaderboard_max_stations_per_city=_parse_int_env(
            "LEADERBOARD_MAX_STATIONS_PER_CITY", 5, minimum=1
        ),
        leaderboard_reading_retention_days=_parse_int_env(
            "LEADERBOARD_READING_RETENTION_DAYS", 7, minimum=1
        ),
        leaderboard_snapshot_retention_days=_parse_int_env(
            "LEADERBOARD_SNAPSHOT_RETENTION_DAYS", 30, minimum=1
        ),
        max_future_skew_minutes=_parse_int_env("MAX_FUTURE_SKEW_MINUTES", 5, minimum=0),
        cams_data_dir=_resolve_backend_path(
            os.getenv("CAMS_DATA_DIR", "app/data/cams")
        ),
        cams_db_path=_resolve_db_path(
            os.getenv("CAMS_DB_PATH", "app/data/cams_meta.db")
        ),
        cams_lead_hours_max=_parse_int_env("CAMS_LEAD_HOURS_MAX", 24, minimum=0),
        cams_publication_delay_hours=_parse_int_env(
            "CAMS_PUBLICATION_DELAY_HOURS", 12, minimum=0
        ),
        cams_retention_days=_parse_int_env("CAMS_RETENTION_DAYS", 7, minimum=1),
        cams_stale_hours=_parse_int_env("CAMS_STALE_HOURS", 36, minimum=1),
    )
