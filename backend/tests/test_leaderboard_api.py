"""Route and integration tests for Milestone 5C Smog Olympics API endpoint."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.config import Settings
from app.db import finish_refresh_run, save_city_refresh_bundle, seed_verified_cities, start_refresh_run
from app.main import create_app
from app.routers.leaderboard import get_leaderboard_service
from app.services.leaderboard_service import LeaderboardService
from app.services.openaq_client import OpenAQClient


def _utc_str(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class SmogOlympicsApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.temp_dir.name)
        self.db_path = self.base / "smog_test.db"
        self.registry_path = self.base / "registry.json"

        self.registry_path.write_text(
            json.dumps(
                {
                    "search_radius_meters": 25000,
                    "cities": [
                        {
                            "city": "Delhi",
                            "country": "India",
                            "region": "South Asia",
                            "coordinates": {"latitude": 28.6139, "longitude": 77.2090},
                            "stations": [
                                {"location_id": 17, "name": "R K Puram", "distance_meters": 600, "pm25_sensor_id": 101, "unit": "µg/m³"},
                                {"location_id": 50, "name": "Punjabi Bagh", "distance_meters": 1000, "pm25_sensor_id": 102, "unit": "µg/m³"},
                                {"location_id": 235, "name": "Anand Vihar", "distance_meters": 1400, "pm25_sensor_id": 103, "unit": "µg/m³"},
                            ],
                        },
                        {
                            "city": "London",
                            "country": "United Kingdom",
                            "region": "Europe",
                            "coordinates": {"latitude": 51.5074, "longitude": -0.1278},
                            "stations": [
                                {"location_id": 157, "name": "Bexley", "distance_meters": 1200, "pm25_sensor_id": 201, "unit": "µg/m³"},
                                {"location_id": 158, "name": "Bloomsbury", "distance_meters": 1800, "pm25_sensor_id": 202, "unit": "µg/m³"},
                            ],
                        },
                        {
                            "city": "Hanoi",
                            "country": "Vietnam",
                            "region": "Southeast Asia",
                            "coordinates": {"latitude": 21.0278, "longitude": 105.8342},
                            "stations": [
                                {"location_id": 4946812, "name": "Nhan Chinh", "distance_meters": 900, "pm25_sensor_id": 301, "unit": "µg/m³"},
                            ],
                        },
                        {
                            "city": "Bangkok",
                            "country": "Thailand",
                            "region": "Southeast Asia",
                            "coordinates": {"latitude": 13.7563, "longitude": 100.5018},
                            "stations": [
                                {"location_id": 135, "name": "Prabadang", "distance_meters": 1100, "pm25_sensor_id": 401, "unit": "µg/m³"},
                            ],
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )

        # Notice openaq_api_key is intentionally empty to prove zero OpenAQ calls occur
        self.settings = Settings(
            openaq_api_key="",
            openaq_base_url="https://api.openaq.org/v3",
            openaq_timeout_seconds=10.0,
            stale_threshold_minutes=180,
            cors_origins=("http://localhost:5173",),
            leaderboard_db_path=self.db_path,
            leaderboard_refresh_minutes=45,
            leaderboard_max_stations_per_city=5,
        )
        self.service = LeaderboardService(self.settings)
        self.app = create_app()
        self.app.dependency_overrides[get_leaderboard_service] = lambda: self.service
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_empty_cache_returns_honest_empty_metadata_with_zero_openaq_calls(self) -> None:
        with patch.object(
            OpenAQClient,
            "_get_json",
            side_effect=AssertionError("OpenAQ must never be called by leaderboard GET"),
        ):
            response = self.client.get("/api/leaderboard/smog-olympics")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["metadata"]["title"], "Monitored Cities — Global Snapshot")
        self.assertNotIn("World's Most Polluted Cities", json.dumps(body))
        self.assertEqual(body["metadata"]["data_freshness"], "empty")
        self.assertEqual(body["metadata"]["cache_freshness"], "empty")
        self.assertEqual(body["metadata"]["measurement_freshness"], "empty")
        self.assertIsNone(body["metadata"]["last_refreshed_utc"])
        self.assertEqual(body["metadata"]["monitored_city_count"], 0)
        self.assertEqual(body["ranked_cities"], [])
        self.assertEqual(body["limited_cities"], [])
        self.assertEqual(body["unavailable_cities"], [])

    def test_high_limited_unavailable_separation_and_zero_openaq_requests(self) -> None:
        seed_verified_cities(
            self.db_path,
            registry_path=self.registry_path,
            max_stations_per_city=5,
        )
        now = datetime.now(timezone.utc)
        fresh_ts = _utc_str(now - timedelta(minutes=25))
        older_fresh_ts = _utc_str(now - timedelta(minutes=40))
        calc_ts = _utc_str(now - timedelta(minutes=5))

        run_id = start_refresh_run(self.db_path, calc_ts)
        finish_refresh_run(
            self.db_path,
            run_id,
            completed_at_utc=calc_ts,
            status="partial",
            requests_made=7,
            cities_updated=4,
            error_message="1 station fetch(es) failed.",
        )

        from app.db import get_connection

        with get_connection(self.db_path) as conn:
            city_ids = {
                row["name"]: row["city_id"]
                for row in conn.execute("SELECT city_id, name FROM cities").fetchall()
            }

        # Delhi: 3 selected, 2 contributing -> HIGH, median 92.4
        save_city_refresh_bundle(
            self.db_path,
            city_id=city_ids["Delhi"],
            readings=[],
            fetched_at_utc=calc_ts,
            median_pm25=92.4,
            selected_station_count=3,
            contributing_station_count=2,
            latest_measured_at_utc=fresh_ts,
            calculated_at_utc=calc_ts,
            status="HIGH",
            confidence_category="HIGH",
        )
        # London: 2 selected, 2 contributing -> HIGH, median 11.2
        save_city_refresh_bundle(
            self.db_path,
            city_id=city_ids["London"],
            readings=[],
            fetched_at_utc=calc_ts,
            median_pm25=11.2,
            selected_station_count=2,
            contributing_station_count=2,
            latest_measured_at_utc=older_fresh_ts,
            calculated_at_utc=calc_ts,
            status="HIGH",
            confidence_category="HIGH",
        )
        # Hanoi: 1 selected, 1 contributing -> LIMITED (even if PM2.5 is higher than Delhi!)
        save_city_refresh_bundle(
            self.db_path,
            city_id=city_ids["Hanoi"],
            readings=[],
            fetched_at_utc=calc_ts,
            median_pm25=120.0,
            selected_station_count=1,
            contributing_station_count=1,
            latest_measured_at_utc=fresh_ts,
            calculated_at_utc=calc_ts,
            status="LIMITED",
            confidence_category="LIMITED",
        )
        # Bangkok: 0 contributing due to unsupported unit
        save_city_refresh_bundle(
            self.db_path,
            city_id=city_ids["Bangkok"],
            readings=[],
            fetched_at_utc=calc_ts,
            median_pm25=None,
            selected_station_count=1,
            contributing_station_count=0,
            latest_measured_at_utc=None,
            calculated_at_utc=calc_ts,
            status="UNAVAILABLE",
            confidence_category="UNAVAILABLE",
            error_note="station 135: unsupported_unit",
        )

        with patch("httpx.AsyncClient") as mock_async_client, patch("httpx.Client") as mock_sync_client:
            response = self.client.get("/api/leaderboard/smog-olympics")
            self.assertEqual(mock_async_client.call_count, 0)
            self.assertEqual(mock_sync_client.call_count, 0)

        self.assertEqual(response.status_code, 200)
        body = response.json()

        meta = body["metadata"]
        self.assertEqual(meta["title"], "Monitored Cities — Global Snapshot")
        self.assertEqual(meta["data_freshness"], "current")
        self.assertEqual(meta["cache_freshness"], "current")
        self.assertEqual(meta["measurement_freshness"], "current")
        self.assertEqual(meta["last_refresh_status"], "partial")
        self.assertEqual(meta["monitored_city_count"], 4)
        self.assertEqual(meta["ranked_city_count"], 2)
        self.assertEqual(meta["limited_city_count"], 1)
        self.assertEqual(meta["unavailable_city_count"], 1)

        # Main numerical ranking contains ONLY HIGH cities sorted highest median first
        ranked = body["ranked_cities"]
        self.assertEqual([c["city"] for c in ranked], ["Delhi", "London"])
        self.assertEqual(ranked[0]["rank"], 1)
        self.assertEqual(ranked[0]["median_pm25"], 92.4)
        self.assertEqual(ranked[0]["contributing_station_count"], 2)
        self.assertEqual(ranked[0]["selected_station_count"], 3)
        self.assertEqual(ranked[0]["confidence_category"], "HIGH")
        self.assertEqual(ranked[1]["rank"], 2)

        # LIMITED city (Hanoi) is kept separate despite highest PM2.5
        limited = body["limited_cities"]
        self.assertEqual(len(limited), 1)
        self.assertEqual(limited[0]["city"], "Hanoi")
        self.assertEqual(limited[0]["confidence_category"], "LIMITED")
        self.assertEqual(limited[0]["median_pm25"], 120.0)
        self.assertNotIn("rank", limited[0])

        # UNAVAILABLE city reports unsupported unit reason and null PM2.5
        unavail = body["unavailable_cities"]
        self.assertEqual(len(unavail), 1)
        self.assertEqual(unavail[0]["city"], "Bangkok")
        self.assertIsNone(unavail[0]["median_pm25"])
        self.assertEqual(unavail[0]["selected_station_count"], 1)
        self.assertEqual(unavail[0]["contributing_station_count"], 0)
        self.assertIn("unsupported", unavail[0]["reason"].lower())

    def test_stale_cached_snapshots_are_downgraded_on_read(self) -> None:
        seed_verified_cities(
            self.db_path,
            registry_path=self.registry_path,
            max_stations_per_city=5,
        )
        now = datetime.now(timezone.utc)
        expired_measured_ts = _utc_str(now - timedelta(minutes=240))
        expired_refresh_ts = _utc_str(now - timedelta(minutes=200))

        run_id = start_refresh_run(self.db_path, expired_refresh_ts)
        finish_refresh_run(
            self.db_path,
            run_id,
            completed_at_utc=expired_refresh_ts,
            status="completed",
            requests_made=5,
            cities_updated=4,
        )

        from app.db import get_connection

        with get_connection(self.db_path) as conn:
            delhi_id = conn.execute(
                "SELECT city_id FROM cities WHERE name = 'Delhi'"
            ).fetchone()["city_id"]

        save_city_refresh_bundle(
            self.db_path,
            city_id=delhi_id,
            readings=[],
            fetched_at_utc=expired_refresh_ts,
            median_pm25=88.0,
            selected_station_count=3,
            contributing_station_count=3,
            latest_measured_at_utc=expired_measured_ts,
            calculated_at_utc=expired_refresh_ts,
            status="HIGH",
            confidence_category="HIGH",
        )

        response = self.client.get("/api/leaderboard/smog-olympics")
        self.assertEqual(response.status_code, 200)
        body = response.json()

        self.assertEqual(body["metadata"]["data_freshness"], "stale")
        self.assertEqual(body["metadata"]["measurement_freshness"], "stale")
        self.assertEqual(body["metadata"]["cache_freshness"], "refresh_overdue")
        self.assertEqual(body["ranked_cities"], [])
        self.assertEqual(body["limited_cities"], [])
        self.assertEqual(len(body["unavailable_cities"]), 4)

        delhi_unavail = next(c for c in body["unavailable_cities"] if c["city"] == "Delhi")
        self.assertIsNone(delhi_unavail["median_pm25"])
        self.assertEqual(delhi_unavail["confidence_category"], "UNAVAILABLE")
        self.assertIn("expired", delhi_unavail["reason"].lower())

    def test_distinguishes_missing_unit_unsupported_unit_stale_and_missing_reading(self) -> None:
        seed_verified_cities(
            self.db_path,
            registry_path=self.registry_path,
            max_stations_per_city=5,
        )
        now = datetime.now(timezone.utc)
        calc_ts = _utc_str(now - timedelta(minutes=5))

        run_id = start_refresh_run(self.db_path, calc_ts)
        finish_refresh_run(
            self.db_path,
            run_id,
            completed_at_utc=calc_ts,
            status="completed",
            requests_made=4,
            cities_updated=4,
        )

        from app.db import get_connection

        with get_connection(self.db_path) as conn:
            city_ids = {
                row["name"]: row["city_id"]
                for row in conn.execute("SELECT city_id, name FROM cities").fetchall()
            }

        for name, note in [
            ("Delhi", "station 17: missing_unit"),
            ("London", "station 157: unsupported_unit"),
            ("Hanoi", "station 4946812: stale"),
            ("Bangkok", "station 135: missing_reading"),
        ]:
            save_city_refresh_bundle(
                self.db_path,
                city_id=city_ids[name],
                readings=[],
                fetched_at_utc=calc_ts,
                median_pm25=None,
                selected_station_count=1,
                contributing_station_count=0,
                latest_measured_at_utc=None,
                calculated_at_utc=calc_ts,
                status="UNAVAILABLE",
                confidence_category="UNAVAILABLE",
                error_note=note,
            )

        response = self.client.get("/api/leaderboard/smog-olympics")
        self.assertEqual(response.status_code, 200)
        body = response.json()

        # Cache refreshed 5 min ago, yet all measurements unavailable -> never claims 'current'
        self.assertEqual(body["metadata"]["cache_freshness"], "current")
        self.assertEqual(body["metadata"]["measurement_freshness"], "stale")
        self.assertEqual(body["metadata"]["data_freshness"], "stale")

        reasons = {c["city"]: c["reason"] for c in body["unavailable_cities"]}
        self.assertIn("missing pm2.5 unit", reasons["Delhi"].lower())
        self.assertIn("unsupported pm2.5 unit", reasons["London"].lower())
        self.assertIn("stale readings", reasons["Hanoi"].lower())
        self.assertIn("no latest pm2.5 reading", reasons["Bangkok"].lower())


if __name__ == "__main__":
    unittest.main()
