"""Measurement freshness helpers.

Note: The configurable stale-data threshold (default 180 minutes) is an
AeroDose application rule for transparent UI presentation, not an official
OpenAQ standard.
"""

from datetime import datetime, timezone
from typing import Literal


def parse_utc_timestamp(timestamp_str: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp into a timezone-aware UTC datetime."""
    if not timestamp_str or not isinstance(timestamp_str, str):
        return None

    normalized = timestamp_str.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"

    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None

    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def classify_measurement_freshness(
    measured_at_utc: str | None,
    stale_threshold_minutes: int,
    now_utc: datetime | None = None,
    max_future_skew_minutes: int = 5,
) -> tuple[Literal["current", "stale", "unavailable"], int | None]:
    """Classify a measurement as current, stale, or unavailable based on age.

    Measurements further in the future than max_future_skew_minutes are treated
    as unavailable rather than current.
    """
    measured_dt = parse_utc_timestamp(measured_at_utc)
    if measured_dt is None:
        return "unavailable", None

    reference_now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    delta_seconds = (reference_now - measured_dt).total_seconds()
    if delta_seconds < -(max_future_skew_minutes * 60):
        return "unavailable", None

    age_minutes = int(max(0.0, delta_seconds) // 60)
    if age_minutes > stale_threshold_minutes:
        return "stale", age_minutes
    return "current", age_minutes
