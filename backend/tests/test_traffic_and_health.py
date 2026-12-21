"""Tests for OpenAQ TTL cache, deduplication, and /api/health/ready (Milestone 7C.3).

Zero live OpenAQ or Copernicus ADS requests.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock

from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.cams_db import (
    CamsCycleRecord,
    DEFAULT_CAMS_ATTRIBUTION,
    DEFAULT_CAMS_DATASET_ID,
    DEFAULT_CAMS_LICENCE,
    finish_cams_ingestion_run,
    init_cams_db,
    start_cams_ingestion_run,
    upsert_cams_cycle,
)
from app.config import Settings, get_settings
from app.db import init_db
from app.main import app
from app.routers.air_quality import get_openaq_client, reset_openaq_caches
from app.schemas import LocalAirQualityResponse
from app.services.openaq_client import OpenAQUpstreamError
from app.services.ttl_cache import AsyncTTLCache


def _make_settings(tmp: str, **overrides) -> Settings:
    root = Path(tmp)
    defaults = dict(
        openaq_api_key="test-key",
        openaq_base_url="https://api.openaq.org/v3",
        openaq_timeout_seconds=5.0,
        openaq_local_cache_seconds=300,
        openaq_trends_cache_seconds=600,
        openaq_cache_max_entries=500,
        stale_threshold_minutes=180,
        cors_origins=("http://localhost:8080",),
        leaderboard_db_path=root / "aerodose.db",
        cams_db_path=root / "cams_meta.db",
        cams_data_dir=root / "cams",
        cams_stale_hours=36,
    )
    defaults.update(overrides)
    return Settings(**defaults)


def _seed_cams_cycle(db_path: Path, ref_dt: datetime, status: str = "ready") -> None:
    init_cams_db(db_path)
    iso = ref_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    upsert_cams_cycle(
        db_path,
        CamsCycleRecord(
            dataset_id=DEFAULT_CAMS_DATASET_ID,
            forecast_reference_time_utc=iso,
            lead_hours_min=0,
            lead_hours_max=24,
            lead_step_hours=1,
            available_lead_hours=tuple(range(25)),
            valid_time_min_utc=iso,
            valid_time_max_utc=iso,
            file_path="cycle.nc",
            file_bytes=1234,
            file_sha256="a" * 64,
            variable_name="pm2p5",
            raw_units="kg m**-3",
            lat_count=451,
            lon_count=900,
            resolution_deg=0.4,
            lat_min=-90.0,
            lat_max=90.0,
            lat_ordering="descending",
            lon_min=-180.0,
            lon_max=179.6,
            lon_ordering="ascending",
            lon_convention="[-180, 180)",
            total_cells=100,
            missing_cells=0,
            licence=DEFAULT_CAMS_LICENCE,
            attribution=DEFAULT_CAMS_ATTRIBUTION,
            retrieved_at_utc=iso,
            status=status,
        ),
    )


class TTLCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_hit_expiry_and_eviction(self) -> None:
        now = [100.0]
        cache: AsyncTTLCache[str] = AsyncTTLCache(ttl_seconds=30.0, max_entries=2, clock=lambda: now[0])
        calls = 0

        async def load(val: str) -> str:
            nonlocal calls
            calls += 1
            return val

        v1, h1 = await cache.get_or_load("k1", lambda: load("v1"))
        v1b, h1b = await cache.get_or_load("k1", lambda: load("v1-new"))
        self.assertEqual((v1, h1), ("v1", False))
        self.assertEqual((v1b, h1b), ("v1", True))
        self.assertEqual(calls, 1)

        # Max entries eviction (k1 -> k2 -> k3 evicts oldest k1)
        await cache.get_or_load("k2", lambda: load("v2"))
        await cache.get_or_load("k3", lambda: load("v3"))
        self.assertEqual(len(cache), 2)
        v1c, h1c = await cache.get_or_load("k1", lambda: load("v1-reloaded"))
        self.assertEqual((v1c, h1c), ("v1-reloaded", False))

        # Expiry after TTL
        now[0] += 31.0
        v1d, h1d = await cache.get_or_load("k1", lambda: load("v1-expired"))
        self.assertEqual((v1d, h1d), ("v1-expired", False))

    async def test_concurrent_requests_deduplicated_and_errors_never_cached(self) -> None:
        cache: AsyncTTLCache[str] = AsyncTTLCache(ttl_seconds=60.0, max_entries=10)
        calls = 0

        async def slow_loader() -> str:
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.03)
            return "shared-result"

        results = await asyncio.gather(
            cache.get_or_load("same", slow_loader),
            cache.get_or_load("same", slow_loader),
            cache.get_or_load("same", slow_loader),
        )
        self.assertEqual(calls, 1)
        self.assertEqual([r[0] for r in results], ["shared-result"] * 3)

        fail_calls = 0

        async def failing_loader() -> str:
            nonlocal fail_calls
            fail_calls += 1
            if fail_calls == 1:
                raise RuntimeError("upstream 429")
            return "recovered"

        with self.assertRaisesRegex(RuntimeError, "429"):
            await cache.get_or_load("err", failing_loader)
        val, hit = await cache.get_or_load("err", failing_loader)
        self.assertEqual((val, hit), ("recovered", False))
        self.assertEqual(fail_calls, 2)


class OpenAQCachingRouteTests(unittest.TestCase):
    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        reset_openaq_caches()

    def test_local_route_caches_by_5_decimals_and_does_not_cache_429_or_503(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(tmp)
            mock_client = MagicMock()
            mock_client.fetch_local_pm25 = AsyncMock(
                return_value=LocalAirQualityResponse(
                    status="unavailable",
                    stale_threshold_minutes=180,
                    message="No station",
                )
            )
            app.dependency_overrides[get_settings] = lambda: settings
            app.dependency_overrides[get_openaq_client] = lambda: mock_client
            client = TestClient(app)

            r1 = client.get("/api/air-quality/local?lat=12.97161&lon=77.59461&radius=10000")
            r2 = client.get("/api/air-quality/local?lat=12.97161&lon=77.59461&radius=10000")
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(mock_client.fetch_local_pm25.await_count, 1)

            # Different 5th decimal digit produces distinct cache entry
            r3 = client.get("/api/air-quality/local?lat=12.97162&lon=77.59461&radius=10000")
            self.assertEqual(r3.status_code, 200)
            self.assertEqual(mock_client.fetch_local_pm25.await_count, 2)

            # Upstream 429/503 error must NOT be cached
            mock_client.fetch_local_pm25.side_effect = OpenAQUpstreamError("Rate limited", status_code=503)
            e1 = client.get("/api/air-quality/local?lat=28.61390&lon=77.20900&radius=10000")
            e2 = client.get("/api/air-quality/local?lat=28.61390&lon=77.20900&radius=10000")
            self.assertEqual(e1.status_code, 503)
            self.assertEqual(e2.status_code, 503)
            self.assertEqual(mock_client.fetch_local_pm25.await_count, 4)


class ReadinessEndpointTests(unittest.TestCase):
    def tearDown(self) -> None:
        app.dependency_overrides.clear()

    def test_health_ready_states_and_no_secret_or_path_leakage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(tmp)
            app.dependency_overrides[get_settings] = lambda: settings
            client = TestClient(app)

            # Missing DBs -> overall API still ok; CAMS missing
            r_missing = client.get("/api/health/ready")
            self.assertEqual(r_missing.status_code, 200)
            body = r_missing.json()
            self.assertEqual(body["status"], "ok")
            self.assertEqual(body["leaderboard_db"]["status"], "missing")
            self.assertEqual(body["cams_meta_db"]["status"], "missing")
            self.assertEqual(body["cams"]["status"], "missing")
            self.assertNotIn(str(tmp), r_missing.text)

            # Ready DB + fresh CAMS cycle
            init_db(settings.leaderboard_db_path)
            _seed_cams_cycle(settings.cams_db_path, datetime.now(timezone.utc) - timedelta(hours=6))
            run_id = start_cams_ingestion_run(
                settings.cams_db_path,
                dataset_id=DEFAULT_CAMS_DATASET_ID,
                started_at_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            )
            finish_cams_ingestion_run(
                settings.cams_db_path,
                run_id,
                completed_at_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                status="failed",
                error_message="secret-internal-path-should-not-leak",
            )
            r_ready = client.get("/api/health/ready")
            b_ready = r_ready.json()
            self.assertEqual(b_ready["status"], "ok")
            self.assertEqual(b_ready["cams"]["status"], "ready")
            self.assertEqual(b_ready["cams"]["last_ingestion_status"], "failed")
            self.assertNotIn("secret-internal-path", r_ready.text)

        # Stale CAMS cycle -> overall still ok, CAMS stale
        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(tmp)
            init_db(settings.leaderboard_db_path)
            _seed_cams_cycle(settings.cams_db_path, datetime.now(timezone.utc) - timedelta(hours=48))
            app.dependency_overrides[get_settings] = lambda: settings
            client = TestClient(app)
            b_stale = client.get("/api/health/ready").json()
            self.assertEqual(b_stale["status"], "ok")
            self.assertEqual(b_stale["cams"]["status"], "stale")

        # Corrupt DB -> degraded, CAMS error, zero path/exception leak
        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(tmp)
            settings.cams_db_path.write_bytes(b"not-a-sqlite-db")
            app.dependency_overrides[get_settings] = lambda: settings
            client = TestClient(app)
            r_err = client.get("/api/health/ready")
            b_err = r_err.json()
            self.assertEqual(b_err["status"], "degraded")
            self.assertEqual(b_err["cams_meta_db"]["status"], "error")
            self.assertEqual(b_err["cams"]["status"], "error")
            self.assertNotIn(str(tmp), r_err.text)


if __name__ == "__main__":
    unittest.main()
