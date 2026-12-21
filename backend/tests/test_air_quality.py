"""Unit and route tests for AeroDose backend."""

from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.routers.air_quality import get_openaq_client, reset_openaq_caches
from app.schemas import (
    AirQualityTrendsResponse,
    LocalAirQualityResponse,
    PM25Measurement,
    StationInfo,
    TrendPoint,
)
from app.services.freshness import classify_measurement_freshness
from app.services.openaq_client import (
    OpenAQClient,
    OpenAQUpstreamError,
    _normalize_trend_bucket,
)


class FreshnessTests(unittest.TestCase):
    def test_current_within_threshold(self) -> None:
        now = datetime(2026, 12, 14, 18, 0, tzinfo=timezone.utc)
        measured = (now - timedelta(minutes=45)).isoformat().replace("+00:00", "Z")
        status, age = classify_measurement_freshness(measured, 180, now_utc=now)
        self.assertEqual(status, "current")
        self.assertEqual(age, 45)

    def test_stale_beyond_threshold(self) -> None:
        now = datetime(2026, 12, 14, 18, 0, tzinfo=timezone.utc)
        measured = (now - timedelta(minutes=240)).isoformat().replace("+00:00", "Z")
        status, age = classify_measurement_freshness(measured, 180, now_utc=now)
        self.assertEqual(status, "stale")
        self.assertEqual(age, 240)

    def test_unavailable_on_missing_or_invalid_timestamp(self) -> None:
        status, age = classify_measurement_freshness(None, 180)
        self.assertEqual(status, "unavailable")
        self.assertIsNone(age)

    def test_future_timestamp_handling_with_skew_tolerance(self) -> None:
        now = datetime(2026, 12, 14, 18, 0, tzinfo=timezone.utc)
        small_skew = (now + timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        status_ok, age_ok = classify_measurement_freshness(small_skew, 180, now_utc=now)
        self.assertEqual(status_ok, "current")
        self.assertEqual(age_ok, 0)

        far_future = (now + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
        status_bad, age_bad = classify_measurement_freshness(far_future, 180, now_utc=now)
        self.assertEqual(status_bad, "unavailable")
        self.assertIsNone(age_bad)


class TrendsClientTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.settings = Settings(
            openaq_api_key="test-key",
            openaq_base_url="https://api.openaq.org/v3",
            openaq_timeout_seconds=10.0,
            stale_threshold_minutes=180,
            cors_origins=("http://localhost:5173",),
        )
        self.client = OpenAQClient(self.settings)

    def test_normalize_trend_bucket_rejects_invalid_parameter_and_non_numeric(self) -> None:
        self.assertIsNone(
            _normalize_trend_bucket(
                {
                    "value": None,
                    "parameter": {"id": 2, "name": "pm25", "units": "µg/m³"},
                    "period": {
                        "datetimeFrom": {"utc": "2026-12-18T10:00:00Z"},
                        "datetimeTo": {"utc": "2026-12-18T11:00:00Z"},
                    },
                }
            )
        )
        self.assertIsNone(
            _normalize_trend_bucket(
                {
                    "value": 15.0,
                    "parameter": {"id": 1, "name": "pm10", "units": "µg/m³"},
                    "period": {
                        "datetimeFrom": {"utc": "2026-12-18T10:00:00Z"},
                        "datetimeTo": {"utc": "2026-12-18T11:00:00Z"},
                    },
                }
            )
        )

    async def test_fetch_7d_paginates_and_marks_incomplete_coverage(self) -> None:
        now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
        page1 = {
            "results": [
                {
                    "value": 20.0 + i * 0.1,
                    "parameter": {"id": 2, "name": "pm25", "units": "µg/m³"},
                    "period": {
                        "datetimeFrom": {
                            "utc": (now - timedelta(hours=150 - i)).strftime("%Y-%m-%dT%H:%M:%SZ")
                        },
                        "datetimeTo": {
                            "utc": (now - timedelta(hours=149 - i)).strftime("%Y-%m-%dT%H:%M:%SZ")
                        },
                    },
                }
                for i in range(100)
            ]
        }
        page2 = {
            "results": [
                {
                    "value": 30.0 + i * 0.1,
                    "parameter": {"id": 2, "name": "pm25", "units": "µg/m³"},
                    "period": {
                        "datetimeFrom": {
                            "utc": (now - timedelta(hours=50 - i)).strftime("%Y-%m-%dT%H:%M:%SZ")
                        },
                        "datetimeTo": {
                            "utc": (now - timedelta(hours=49 - i)).strftime("%Y-%m-%dT%H:%M:%SZ")
                        },
                    },
                }
                for i in range(10)
            ]
        }

        with patch.object(
            self.client,
            "_get_json",
            new=AsyncMock(side_effect=[page1, page2]),
        ) as mock_get:
            res = await self.client.fetch_sensor_trends(12235361, "7d", now_utc=now)

        self.assertEqual(mock_get.await_count, 2)
        self.assertEqual(mock_get.await_args_list[0].args[1], "/sensors/12235361/hours")
        self.assertEqual(res.status, "available")
        self.assertEqual(res.granularity, "hourly")
        self.assertEqual(res.expected_points, 168)
        self.assertEqual(res.observed_points, 110)
        self.assertTrue(res.is_incomplete)

    async def test_fetch_30d_uses_days_endpoint_with_date_params(self) -> None:
        now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
        empty_payload = {"results": []}

        with patch.object(
            self.client,
            "_get_json",
            new=AsyncMock(return_value=empty_payload),
        ) as mock_get:
            res = await self.client.fetch_sensor_trends(555, "30d", now_utc=now)

        called_path = mock_get.await_args.args[1]
        called_params = mock_get.await_args.kwargs["params"]
        self.assertEqual(called_path, "/sensors/555/days")
        self.assertIn("date_from", called_params)
        self.assertIn("date_to", called_params)
        self.assertEqual(res.status, "unavailable")
        self.assertEqual(res.granularity, "daily")
        self.assertEqual(res.observed_points, 0)
        self.assertEqual(res.points, [])


class AirQualityRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_openaq_caches()
        self.app = create_app()
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        reset_openaq_caches()

    def test_health_endpoint(self) -> None:
        response = self.client.get("/api/health")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["service"], "aerodose-backend")
        self.assertIn("openaq_key_configured", payload)
        self.assertIsInstance(payload["stale_threshold_minutes"], int)

    def test_missing_api_key_returns_503(self) -> None:
        settings = Settings(
            openaq_api_key="",
            openaq_base_url="https://api.openaq.org/v3",
            openaq_timeout_seconds=10.0,
            stale_threshold_minutes=180,
            cors_origins=("http://localhost:5173",),
        )
        self.app.dependency_overrides[get_openaq_client] = lambda: OpenAQClient(settings)
        response = self.client.get("/api/air-quality/local?lat=12.9716&lon=77.5946")
        self.assertEqual(response.status_code, 503)

    def test_upstream_error_returns_502(self) -> None:
        class FailingClient:
            async def fetch_local_pm25(self, lat: float, lon: float, radius: int = 10000):
                raise OpenAQUpstreamError("OpenAQ upstream failure", status_code=502)

        self.app.dependency_overrides[get_openaq_client] = lambda: FailingClient()
        response = self.client.get("/api/air-quality/local?lat=12.9716&lon=77.5946")
        self.assertEqual(response.status_code, 502)

    def test_local_pm25_response_exposes_sensor_id_and_excludes_aqi(self) -> None:
        class SampleClient:
            async def fetch_local_pm25(self, lat: float, lon: float, radius: int = 10000):
                return LocalAirQualityResponse(
                    status="current",
                    stale_threshold_minutes=180,
                    station=StationInfo(
                        id=2178,
                        name="Sample Station",
                        country="IN",
                        pm25_sensor_id=12235361,
                    ),
                    measurement=PM25Measurement(
                        sensor_id=12235361,
                        value=21.5,
                        unit="µg/m³",
                        measured_at_utc="2026-12-14T17:30:00Z",
                        measured_at_local="2026-12-14T23:00:00+05:30",
                        age_minutes=30,
                    ),
                )

        self.app.dependency_overrides[get_openaq_client] = lambda: SampleClient()
        response = self.client.get("/api/air-quality/local?lat=12.9716&lon=77.5946")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["status"], "current")
        self.assertEqual(body["station"]["pm25_sensor_id"], 12235361)
        self.assertEqual(body["measurement"]["sensor_id"], 12235361)
        self.assertNotIn("aqi", body)

    def test_trends_route_returns_normalized_series(self) -> None:
        class SampleTrendsClient:
            async def fetch_sensor_trends(self, sensor_id: int, period: str):
                return AirQualityTrendsResponse(
                    status="available",
                    sensor_id=sensor_id,
                    period=period,
                    granularity="daily" if period == "30d" else "hourly",
                    window_start_utc="2026-12-17T12:00:00Z",
                    window_end_utc="2026-12-18T12:00:00Z",
                    expected_points=24,
                    observed_points=1,
                    coverage_percent=4.2,
                    is_incomplete=True,
                    message="Partial historical coverage: 1 of 24 hourly intervals reported.",
                    points=[
                        TrendPoint(
                            period_start_utc="2026-12-18T10:00:00Z",
                            period_end_utc="2026-12-18T11:00:00Z",
                            value=33.5,
                            unit="µg/m³",
                        )
                    ],
                )

        self.app.dependency_overrides[get_openaq_client] = lambda: SampleTrendsClient()
        response = self.client.get("/api/air-quality/trends?sensor_id=12235361&period=24h")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["sensor_id"], 12235361)
        self.assertEqual(body["granularity"], "hourly")
        self.assertEqual(len(body["points"]), 1)

    def test_trends_route_rejects_invalid_period_and_sensor(self) -> None:
        self.assertEqual(
            self.client.get("/api/air-quality/trends?sensor_id=122&period=90d").status_code,
            422,
        )
        self.assertEqual(
            self.client.get("/api/air-quality/trends?sensor_id=0&period=24h").status_code,
            422,
        )


if __name__ == "__main__":
    unittest.main()
