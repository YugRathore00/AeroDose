"""Unit tests for Milestone 5A city registry verification logic."""

from datetime import datetime, timedelta, timezone
import sys
from pathlib import Path
import unittest

BACKEND_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = BACKEND_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from verify_city_registry import build_verified_registry, verify_single_city


class FakeSession:
    """In-memory stub for RateLimitedOpenAQSession."""

    def __init__(self, responses: dict[str, dict]) -> None:
        self._responses = responses
        self.calls: list[str] = []

    def get_json(self, path: str, params=None) -> dict:
        self.calls.append(path)
        return self._responses.get(path, {"results": []})


class CityVerificationTests(unittest.TestCase):
    def test_excludes_non_monitor_and_stale_stations(self) -> None:
        now = datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc)
        fresh_utc = (now - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
        stale_utc = (now - timedelta(minutes=240)).strftime("%Y-%m-%dT%H:%M:%SZ")

        session = FakeSession(
            {
                "/locations": {
                    "results": [
                        {
                            "id": 101,
                            "name": "Low-Cost Sensor",
                            "isMonitor": False,
                            "coordinates": {"latitude": 10.0, "longitude": 20.0},
                            "datetimeLast": {"utc": fresh_utc},
                            "sensors": [{"id": 1, "parameter": {"id": 2, "name": "pm25", "units": "µg/m³"}}],
                        },
                        {
                            "id": 102,
                            "name": "Stale Reference Station",
                            "isMonitor": True,
                            "coordinates": {"latitude": 10.01, "longitude": 20.01},
                            "datetimeLast": {"utc": stale_utc},
                            "sensors": [{"id": 2, "parameter": {"id": 2, "name": "pm25", "units": "µg/m³"}}],
                        },
                        {
                            "id": 103,
                            "name": "Active Reference Station",
                            "isMonitor": True,
                            "coordinates": {"latitude": 10.02, "longitude": 20.02},
                            "datetimeLast": {"utc": fresh_utc},
                            "sensors": [{"id": 3, "parameter": {"id": 2, "name": "pm25", "units": "µg/m³"}}],
                        },
                    ]
                },
                "/locations/103/latest": {
                    "results": [
                        {
                            "sensorsId": 3,
                            "value": 27.4,
                            "datetime": {"utc": fresh_utc, "local": fresh_utc},
                        }
                    ]
                },
            }
        )

        result = verify_single_city(
            session=session,
            candidate={
                "city": "TestCity",
                "country": "TestCountry",
                "region": "TestRegion",
                "latitude": 10.0,
                "longitude": 20.0,
            },
            search_radius_meters=25000,
            stale_threshold_minutes=180,
            now_utc=now,
        )

        self.assertTrue(result["eligible"])
        self.assertEqual(result["discovered_regulatory_stations"], 2)
        self.assertEqual(result["stations_with_pm25_sensors"], 2)
        self.assertEqual(result["stations_within_180_minutes"], 1)
        self.assertEqual(result["eligible_stations"][0]["location_id"], 103)
        # Should not query /latest for stale station 102 or non-monitor 101
        self.assertEqual(session.calls, ["/locations", "/locations/103/latest"])

        registry = build_verified_registry(
            {
                "verified_at_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "stale_threshold_minutes": 180,
                "search_radius_meters": 25000,
                "cities": [result],
            }
        )
        self.assertEqual(registry["eligible_city_count"], 1)
        self.assertEqual(registry["cities"][0]["stations"][0]["unit"], "µg/m³")

    def test_marks_city_ineligible_when_pm25_sensor_is_stale(self) -> None:
        now = datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc)
        fresh_utc = (now - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
        stale_utc = (now - timedelta(minutes=300)).strftime("%Y-%m-%dT%H:%M:%SZ")

        session = FakeSession(
            {
                "/locations": {
                    "results": [
                        {
                            "id": 201,
                            "name": "NO2 Fresh / PM2.5 Stale Station",
                            "isMonitor": True,
                            "coordinates": {"latitude": 1.0, "longitude": 2.0},
                            "datetimeLast": {"utc": fresh_utc},
                            "sensors": [{"id": 9, "parameter": {"id": 2, "name": "pm25", "units": "µg/m³"}}],
                        }
                    ]
                },
                "/locations/201/latest": {
                    "results": [
                        {
                            "sensorsId": 9,
                            "value": 19.0,
                            "datetime": {"utc": stale_utc},
                        }
                    ]
                },
            }
        )

        result = verify_single_city(
            session=session,
            candidate={
                "city": "StaleCity",
                "country": "Nowhere",
                "region": "Test",
                "latitude": 1.0,
                "longitude": 2.0,
            },
            search_radius_meters=25000,
            stale_threshold_minutes=180,
            now_utc=now,
        )

        self.assertFalse(result["eligible"])
        self.assertEqual(result["stations_within_180_minutes"], 0)
        self.assertIn("no PM2.5 sensor reading was within 180 minutes", result["ineligibility_reason"])

        registry = build_verified_registry(
            {
                "verified_at_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "stale_threshold_minutes": 180,
                "search_radius_meters": 25000,
                "cities": [result],
            }
        )
        self.assertEqual(registry["eligible_city_count"], 0)
        self.assertEqual(registry["cities"], [])


if __name__ == "__main__":
    unittest.main()
