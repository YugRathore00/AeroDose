"""Restricted server-side proxy for Photon (OpenStreetMap) geocoding.

Solves browser CORS restrictions by forwarding only validated forward/reverse
geocoding requests to fixed Photon endpoints on ``photon.komoot.io``.
"""

from __future__ import annotations

from collections import deque
import hashlib
import ipaddress
import logging
import os
import secrets
import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
import httpx

LOGGER = logging.getLogger(__name__)
router = APIRouter(prefix="/api/geocoding", tags=["geocoding"])

_DIAG_PROCESS_SALT = secrets.token_hex(16)
_DIAG_BOOT_ID = hashlib.sha256(_DIAG_PROCESS_SALT.encode("utf-8")).hexdigest()[:8]
_DIAG_MAX_XFF_CHARS = 4096

PHOTON_SEARCH_URL = "https://photon.komoot.io/api/"
PHOTON_REVERSE_URL = "https://photon.komoot.io/reverse"
PHOTON_TIMEOUT_SECONDS = 8.0
PHOTON_HEADERS = {
    "Accept": "application/json",
    "User-Agent": "AeroDose-Geocoding-Proxy/1.0",
}

# Per-client sliding-window limit keyed strictly on ASGI ``request.client.host``
# (never raw forwarded headers). Disabled by default so an unconfigured reverse
# proxy (e.g., Render Free sharing one proxy socket IP) cannot collapse the
# whole site into a 30 req/min limit. Enable with
# ``GEOCODING_PER_CLIENT_RATE_LIMIT_ENABLED=true`` only when ``request.client.host``
# is verified to represent distinct clients.
GEOCODING_RATE_LIMIT_MAX_REQUESTS = 30
GEOCODING_RATE_LIMIT_WINDOW_SECONDS = 60.0
GEOCODING_RATE_LIMIT_MAX_CLIENTS = 2000

# Generous global sliding-window limit active by default across all callers.
# Configurable via ``GEOCODING_GLOBAL_RATE_LIMIT_MAX_REQUESTS``.
GEOCODING_GLOBAL_RATE_LIMIT_MAX_REQUESTS = 300
GEOCODING_GLOBAL_RATE_LIMIT_WINDOW_SECONDS = 60.0
_GLOBAL_BUCKET_KEY = "__global__"


class _SlidingWindowRateLimiter:
    """Bounded, thread-safe in-memory per-client sliding-window rate limiter."""

    def __init__(self, max_requests: int, window_seconds: float, max_clients: int) -> None:
        self._max_requests = max_requests
        self._window_seconds = window_seconds
        self._max_clients = max_clients
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def _prune_bucket(self, bucket: deque[float], cutoff: float) -> None:
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

    def _prune_stale_clients(self, cutoff: float) -> None:
        stale_keys = [
            key
            for key, bucket in self._buckets.items()
            if not bucket or bucket[-1] <= cutoff
        ]
        for key in stale_keys:
            del self._buckets[key]

    def allow(self, client_key: str) -> tuple[bool, int]:
        """Return ``(allowed, retry_after_seconds)`` for the given client key."""
        now = time.monotonic()
        cutoff = now - self._window_seconds

        with self._lock:
            bucket = self._buckets.get(client_key)
            if bucket is None:
                if len(self._buckets) >= self._max_clients:
                    self._prune_stale_clients(cutoff)
                if len(self._buckets) >= self._max_clients:
                    oldest_key = next(iter(self._buckets))
                    del self._buckets[oldest_key]
                bucket = deque()
                self._buckets[client_key] = bucket
            else:
                self._prune_bucket(bucket, cutoff)

            if len(bucket) >= self._max_requests:
                retry_after = max(1, int(self._window_seconds - (now - bucket[0])) + 1)
                return False, retry_after

            bucket.append(now)
            return True, 0

    def reset(self) -> None:
        """Clear all recorded client request timestamps."""
        with self._lock:
            self._buckets.clear()


_rate_limiter = _SlidingWindowRateLimiter(
    max_requests=GEOCODING_RATE_LIMIT_MAX_REQUESTS,
    window_seconds=GEOCODING_RATE_LIMIT_WINDOW_SECONDS,
    max_clients=GEOCODING_RATE_LIMIT_MAX_CLIENTS,
)

_global_rate_limiter = _SlidingWindowRateLimiter(
    max_requests=GEOCODING_GLOBAL_RATE_LIMIT_MAX_REQUESTS,
    window_seconds=GEOCODING_GLOBAL_RATE_LIMIT_WINDOW_SECONDS,
    max_clients=1,
)


def reset_geocoding_rate_limiter() -> None:
    """Reset both in-memory geocoding rate limiters (used by automated tests)."""
    _rate_limiter.reset()
    _global_rate_limiter.reset()


def _get_client_ip(request: Request) -> str:
    """Return the ASGI client host without trusting raw forwarded headers.

    In production behind a reverse proxy (e.g., Render), configure Uvicorn's
    trusted proxy settings (``--proxy-headers`` / ``--forwarded-allow-ips``)
    so ``request.client.host`` reflects the verified client address.
    """
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _is_truthy_env(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes")


def _get_global_rate_limit_max_requests() -> int:
    raw = os.getenv("GEOCODING_GLOBAL_RATE_LIMIT_MAX_REQUESTS", "").strip()
    if not raw:
        return GEOCODING_GLOBAL_RATE_LIMIT_MAX_REQUESTS
    try:
        return max(1, int(raw))
    except ValueError:
        return GEOCODING_GLOBAL_RATE_LIMIT_MAX_REQUESTS


def _enforce_rate_limit(request: Request) -> None:
    if _is_truthy_env("GEOCODING_PER_CLIENT_RATE_LIMIT_ENABLED"):
        client_ip = _get_client_ip(request)
        allowed, retry_after = _rate_limiter.allow(client_ip)
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail="Too many geocoding requests. Please wait a moment and try again.",
                headers={"Retry-After": str(retry_after)},
            )

    configured_global_max = _get_global_rate_limit_max_requests()
    _global_rate_limiter._max_requests = configured_global_max
    global_allowed, global_retry_after = _global_rate_limiter.allow(_GLOBAL_BUCKET_KEY)
    if not global_allowed:
        raise HTTPException(
            status_code=429,
            detail="Geocoding service is temporarily busy. Please wait a moment and try again.",
            headers={"Retry-After": str(global_retry_after)},
        )


def _format_exception_chain(exc: BaseException, max_depth: int = 10) -> str:
    """Return sanitized exception class names along the cause/context chain."""
    names: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = exc

    while current is not None and len(names) < max_depth:
        obj_id = id(current)
        if obj_id in seen:
            break
        seen.add(obj_id)
        names.append(type(current).__name__)
        current = current.__cause__ if current.__cause__ is not None else current.__context__

    if len(names) <= 1:
        names.append("unknown")
    return " -> ".join(names)


async def _fetch_photon_geojson(url: str, params: dict[str, Any]) -> dict[str, Any]:
    """Send a GET request to a fixed Photon endpoint and return validated GeoJSON."""
    try:
        async with httpx.AsyncClient(
            timeout=PHOTON_TIMEOUT_SECONDS,
            follow_redirects=False,
        ) as client:
            response = await client.get(url, params=params, headers=PHOTON_HEADERS)
    except httpx.TimeoutException as exc:
        LOGGER.warning("Photon geocoding request timed out.")
        raise HTTPException(
            status_code=504,
            detail="Geocoding service timed out.",
        ) from exc
    except httpx.RequestError as exc:
        chain = _format_exception_chain(exc, max_depth=10)
        LOGGER.warning("Photon geocoding connection error (chain=%s).", chain)
        raise HTTPException(
            status_code=502,
            detail="Geocoding service is currently unreachable.",
        ) from exc

    if response.status_code == 429:
        raise HTTPException(
            status_code=429,
            detail="Geocoding service rate limit exceeded. Please wait and try again.",
        )
    if response.status_code == 503:
        raise HTTPException(
            status_code=503,
            detail="Geocoding service is temporarily unavailable.",
        )
    if not (200 <= response.status_code < 300):
        LOGGER.warning("Photon geocoding returned HTTP %s.", response.status_code)
        raise HTTPException(
            status_code=502,
            detail="Geocoding service returned an unexpected error.",
        )

    try:
        payload = response.json()
    except ValueError as exc:
        LOGGER.warning("Photon geocoding returned invalid JSON.")
        raise HTTPException(
            status_code=502,
            detail="Geocoding service returned an invalid response.",
        ) from exc

    if (
        not isinstance(payload, dict)
        or payload.get("type") != "FeatureCollection"
        or not isinstance(payload.get("features"), list)
    ):
        LOGGER.warning("Photon geocoding returned unexpected GeoJSON structure.")
        raise HTTPException(
            status_code=502,
            detail="Geocoding service returned an invalid response.",
        )

    return payload


def _summarize_ip_candidate(raw: str | None) -> dict[str, Any]:
    """Summarize an IP candidate without exposing or logging the full address."""
    if raw is None or not raw.strip():
        return {"present": False, "valid_ip": False}

    candidate = raw.strip()
    try:
        parsed = ipaddress.ip_address(candidate)
    except ValueError:
        return {"present": True, "valid_ip": False}

    # Ephemeral per-process HMAC-like tag lets callers compare headers across a
    # single diagnostic test without revealing raw IPs or creating a persistent ID.
    tag = hashlib.sha256(f"{_DIAG_PROCESS_SALT}:{parsed}".encode("utf-8")).hexdigest()[:8]
    return {
        "present": True,
        "valid_ip": True,
        "version": parsed.version,
        "is_global": parsed.is_global,
        "is_private": parsed.is_private,
        "is_loopback": parsed.is_loopback,
        "tag": tag,
    }


@router.get("/diag/proxy")
async def proxy_header_diagnostic(request: Request) -> dict[str, Any]:
    """Opt-in, read-only proxy-header diagnostic (never logs or returns full IPs).

    Disabled by default (returns HTTP 404) unless ``ENABLE_PROXY_DIAGNOSTICS=true``.
    To test spoofing resistance on Render, send requests with synthetic values in
    ``True-Client-IP``, ``CF-Connecting-IP``, and ``X-Forwarded-For`` and check
    whether the returned ``tag`` values match your real edge IP or the spoofed input.
    """
    if os.getenv("ENABLE_PROXY_DIAGNOSTICS", "").strip().lower() not in ("1", "true", "yes"):
        raise HTTPException(status_code=404, detail="Not found.")

    socket_raw = request.client.host if request.client else None
    true_client_raw = request.headers.get("true-client-ip")
    cf_connecting_raw = request.headers.get("cf-connecting-ip")
    xff_raw = request.headers.get("x-forwarded-for", "")
    xff_truncated = len(xff_raw) > _DIAG_MAX_XFF_CHARS
    xff_bounded = xff_raw[:_DIAG_MAX_XFF_CHARS] if xff_truncated else xff_raw
    xff_parts = [p.strip() for p in xff_bounded.split(",") if p.strip()] if xff_bounded else []

    socket_info = _summarize_ip_candidate(socket_raw)
    tci_info = _summarize_ip_candidate(true_client_raw)
    cf_info = _summarize_ip_candidate(cf_connecting_raw)
    xff_first_info = _summarize_ip_candidate(xff_parts[0] if xff_parts else None)
    xff_last_info = _summarize_ip_candidate(xff_parts[-1] if xff_parts else None)

    return {
        "boot_id": _DIAG_BOOT_ID,
        "socket_client": socket_info,
        "headers": {
            "true_client_ip": tci_info,
            "cf_connecting_ip": cf_info,
            "x_forwarded_for": {
                "present": bool(xff_parts),
                "truncated": xff_truncated,
                "entry_count": len(xff_parts),
                "first": xff_first_info,
                "last": xff_last_info,
            },
        },
        "comparisons": {
            "tci_equals_cf": (
                tci_info.get("valid_ip")
                and cf_info.get("valid_ip")
                and tci_info.get("tag") == cf_info.get("tag")
            ),
            "tci_equals_xff_first": (
                tci_info.get("valid_ip")
                and xff_first_info.get("valid_ip")
                and tci_info.get("tag") == xff_first_info.get("tag")
            ),
            "cf_equals_xff_first": (
                cf_info.get("valid_ip")
                and xff_first_info.get("valid_ip")
                and cf_info.get("tag") == xff_first_info.get("tag")
            ),
            "tci_equals_socket": (
                tci_info.get("valid_ip")
                and socket_info.get("valid_ip")
                and tci_info.get("tag") == socket_info.get("tag")
            ),
        },
        "note": (
            "No full IP addresses are returned or logged. Tags are salted per process boot. "
            "Send a test request with fake headers to verify whether the edge overwrites them."
        ),
    }


@router.get("/search")
async def search_locations(
    request: Request,
    q: str = Query(..., min_length=2, max_length=200, description="Location search query"),
    limit: int = Query(6, ge=1, le=20, description="Maximum number of suggestions"),
    lang: str = Query(
        "en",
        min_length=2,
        max_length=8,
        pattern=r"^[A-Za-z-]+$",
        description="Preferred language code for geocoding results",
    ),
) -> dict[str, Any]:
    """Forward a validated location search query to Photon."""
    _enforce_rate_limit(request)
    trimmed = q.strip()
    if len(trimmed) < 2:
        raise HTTPException(
            status_code=422,
            detail="Search query must contain at least 2 non-whitespace characters.",
        )

    return await _fetch_photon_geojson(
        PHOTON_SEARCH_URL,
        params={"q": trimmed, "limit": limit, "lang": lang},
    )


@router.get("/reverse")
async def reverse_geocode_location(
    request: Request,
    lat: float = Query(..., ge=-90.0, le=90.0, description="Latitude in decimal degrees"),
    lon: float = Query(..., ge=-180.0, le=180.0, description="Longitude in decimal degrees"),
    lang: str = Query(
        "en",
        min_length=2,
        max_length=8,
        pattern=r"^[A-Za-z-]+$",
        description="Preferred language code for geocoding results",
    ),
) -> dict[str, Any]:
    """Forward a validated reverse-geocoding lookup to Photon."""
    _enforce_rate_limit(request)
    return await _fetch_photon_geojson(
        PHOTON_REVERSE_URL,
        params={"lat": lat, "lon": lon, "lang": lang},
    )
