"""Automated tests for Milestone 5B SQLite cache and city aggregation service."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from app.config import Settings
from app.db import (
    VERIFIED_CITIES_PATH,
    get_connection,
    get_latest_city_snapshots,
    init_db,
    prune_old_records,
    save_city_refresh_bundle,
    save_station_reading,
    seed_verified_cities,
)
from app.services.leaderboard_service import (
    LeaderboardService,
    _validate_station_reading,
    aggregate_city_readings,
    normalize_pm25_to_ug_m3,
)
from app.services.openaq_client import OpenAQUpstreamError


class StubOpenAQClient:
    """Offline async OpenAQ client stub for deterministic leaderboard tests."""

    def __init__(self, responses: dict[int, dict | Exception], rate_remaining: int = 50) -> None:
        self._responses = responses
        self._rate_remaining = rate_remaining
        self.last_rate_limit = {"remaining": rate_remaining, "reset": 1}
        self.calls: list[tuple[int, int]] = []
        self._api_key = "stub-key"

    def _require_api_key(self) -> str:
        return self._api_key

    async def fetch_station_latest_pm25(self, location_id: int, sensor_id: int, client=None):
        self.calls.append((location_id, sensor_id))
        self.last_rate_limit = {"remaining": self._rate_remaining, "reset": 2}
        outcome = self._responses.get(location_id)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class DatabaseAndSeedingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_aerodose.db"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_database_initialization_creates_tables_and_indexes(self) -> None:
        init_db(self.db_path)
        conn = sqlite3.connect(self.db_path)
        try:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            indexes = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                ).fetchall()
            }
        finally:
            conn.close()

        self.assertTrue(
            {"cities", "stations", "station_readings", "city_snapshots", "refresh_runs"}.issubset(
                tables
            )
        )
        self.assertTrue(
            {
                "idx_stations_city_enabled",
                "idx_station_readings_loc_measured",
                "idx_city_snapshots_city_calc",
            }.issubset(indexes)
        )

    def test_seed_real_verified_cities_is_idempotent_and_caps_stations(self) -> None:
        summary1 = seed_verified_cities(
            self.db_path,
            registry_path=VERIFIED_CITIES_PATH,
            max_stations_per_city=5,
        )
        summary2 = seed_verified_cities(
            self.db_path,
            registry_path=VERIFIED_CITIES_PATH,
            max_stations_per_city=5,
        )

        self.assertEqual(summary1["cities_upserted"], 9)
        self.assertEqual(summary2["cities_upserted"], 9)
        # 7 cities capped at 5 + Los Angeles (4) + Hanoi (1) = 40 enabled stations
        self.assertEqual(summary1["stations_enabled"], 40)

        with get_connection(self.db_path) as conn:
            hanoi = conn.execute(
                "SELECT confidence_category FROM cities WHERE name = 'Hanoi'"
            ).fetchone()
            delhi = conn.execute(
                "SELECT confidence_category FROM cities WHERE name = 'Delhi'"
            ).fetchone()
            total_cities = conn.execute("SELECT COUNT(*) FROM cities").fetchone()[0]

        self.assertEqual(total_cities, 9)
        self.assertEqual(hanoi["confidence_category"], "LIMITED")
        self.assertEqual(delhi["confidence_category"], "HIGH")

    def test_seed_preserves_verified_unit_and_keeps_missing_unit_unknown(self) -> None:
        custom_registry = Path(self.temp_dir.name) / "custom_registry.json"
        custom_registry.write_text(
            json.dumps(
                {
                    "search_radius_meters": 25000,
                    "cities": [
                        {
                            "city": "UnitCity",
                            "country": "TestLand",
                            "region": "Test",
                            "coordinates": {"latitude": 1.0, "longitude": 1.0},
                            "stations": [
                                {
                                    "location_id": 7001,
                                    "name": "Known Mg Station",
                                    "distance_meters": 100,
                                    "pm25_sensor_id": 71,
                                    "unit": "mg/m³",
                                },
                                {
                                    "location_id": 7002,
                                    "name": "Missing Unit Station",
                                    "distance_meters": 200,
                                    "pm25_sensor_id": 72,
                                },
                                {
                                    "location_id": 7003,
                                    "name": "Blank Unit Station",
                                    "distance_meters": 300,
                                    "pm25_sensor_id": 73,
                                    "unit": "   ",
                                },
                            ],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

        seed_verified_cities(self.db_path, registry_path=custom_registry, max_stations_per_city=5)
        with get_connection(self.db_path) as conn:
            rows = {
                row["location_id"]: row["unit"]
                for row in conn.execute("SELECT location_id, unit FROM stations").fetchall()
            }

        self.assertEqual(rows[7001], "mg/m³")
        self.assertIsNone(rows[7002])
        self.assertIsNone(rows[7003])

    def test_duplicate_station_readings_are_ignored(self) -> None:
        seed_verified_cities(
            self.db_path,
            registry_path=VERIFIED_CITIES_PATH,
            max_stations_per_city=5,
        )
        first = save_station_reading(
            self.db_path,
            sensor_id=12235361,
            location_id=5548,
            value=31.2,
            unit="µg/m³",
            measured_at_utc="2026-12-18T14:15:00Z",
            fetched_at_utc="2026-12-18T15:00:00Z",
        )
        duplicate = save_station_reading(
            self.db_path,
            sensor_id=12235361,
            location_id=5548,
            value=31.2,
            unit="µg/m³",
            measured_at_utc="2026-12-18T14:15:00Z",
            fetched_at_utc="2026-12-18T15:30:00Z",
        )

        self.assertTrue(first)
        self.assertFalse(duplicate)
        with get_connection(self.db_path) as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM station_readings WHERE location_id = 5548"
            ).fetchone()[0]
        self.assertEqual(count, 1)


class ValidationAndAggregationTests(unittest.TestCase):
    def test_validation_rejects_stale_negative_invalid_and_normalizes_utc(self) -> None:
        now = datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc)

        valid, err = _validate_station_reading(
            {
                "location_id": 10,
                "sensor_id": 20,
                "value": 42.346,
                # +05:30 local offset -> 14:30:00Z (30 min old)
                "measured_at_utc": "2026-12-18T20:00:00+05:30",
            },
            fallback_unit="µg/m³",
            stale_threshold_minutes=180,
            now_utc=now,
        )
        self.assertIsNone(err)
        self.assertEqual(valid["value"], 42.35)
        self.assertEqual(valid["measured_at_utc"], "2026-12-18T14:30:00Z")
        self.assertEqual(valid["age_minutes"], 30)

        for bad_val in (-1.0, float("nan"), float("inf"), True, "12.3", None):
            item, reason = _validate_station_reading(
                {
                    "location_id": 10,
                    "sensor_id": 20,
                    "value": bad_val,
                    "measured_at_utc": "2026-12-18T14:30:00Z",
                },
                fallback_unit="µg/m³",
                stale_threshold_minutes=180,
                now_utc=now,
            )
            self.assertIsNone(item)
            self.assertEqual(reason, "invalid_value")

        stale_ts = (now - timedelta(minutes=181)).strftime("%Y-%m-%dT%H:%M:%SZ")
        stale_item, stale_reason = _validate_station_reading(
            {
                "location_id": 10,
                "sensor_id": 20,
                "value": 15.0,
                "measured_at_utc": stale_ts,
            },
            fallback_unit="µg/m³",
            stale_threshold_minutes=180,
            now_utc=now,
        )
        self.assertIsNone(stale_item)
        self.assertEqual(stale_reason, "stale")

    def test_unit_normalization_and_unsupported_unit_rejection(self) -> None:
        self.assertEqual(normalize_pm25_to_ug_m3(25.0, "µg/m³"), 25.0)
        self.assertEqual(normalize_pm25_to_ug_m3(25.0, "ug/m3"), 25.0)
        self.assertEqual(normalize_pm25_to_ug_m3(0.045, "mg/m³"), 45.0)
        self.assertEqual(normalize_pm25_to_ug_m3(15000.0, "ng/m3"), 15.0)
        self.assertIsNone(normalize_pm25_to_ug_m3(12.0, "ppb"))
        self.assertIsNone(normalize_pm25_to_ug_m3(12.0, "ppm"))
        self.assertIsNone(normalize_pm25_to_ug_m3(12.0, None))

        now = datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc)
        converted, err = _validate_station_reading(
            {
                "location_id": 10,
                "sensor_id": 20,
                "value": 0.032,
                "unit": "mg/m³",
                "measured_at_utc": "2026-12-18T14:40:00Z",
            },
            stale_threshold_minutes=180,
            now_utc=now,
        )
        self.assertIsNone(err)
        self.assertEqual(converted["value"], 32.0)
        self.assertEqual(converted["unit"], "µg/m³")

        rejected, rej_err = _validate_station_reading(
            {
                "location_id": 10,
                "sensor_id": 20,
                "value": 15.0,
                "unit": "ppb",
                "measured_at_utc": "2026-12-18T14:40:00Z",
            },
            stale_threshold_minutes=180,
            now_utc=now,
        )
        self.assertIsNone(rejected)
        self.assertEqual(rej_err, "unsupported_unit")

    def test_future_timestamps_and_clock_skew_edge_cases(self) -> None:
        now = datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc)
        skew_ok, skew_err = _validate_station_reading(
            {
                "location_id": 10,
                "sensor_id": 20,
                "value": 18.0,
                "unit": "µg/m³",
                "measured_at_utc": "2026-12-18T15:03:00Z",
            },
            stale_threshold_minutes=180,
            now_utc=now,
            max_future_skew_minutes=5,
        )
        self.assertIsNone(skew_err)
        self.assertEqual(skew_ok["age_minutes"], 0)

        future_bad, future_err = _validate_station_reading(
            {
                "location_id": 10,
                "sensor_id": 20,
                "value": 18.0,
                "unit": "µg/m³",
                "measured_at_utc": "2026-12-18T15:06:00Z",
            },
            stale_threshold_minutes=180,
            now_utc=now,
            max_future_skew_minutes=5,
        )
        self.assertIsNone(future_bad)
        self.assertEqual(future_err, "future_timestamp")

    def test_median_aggregation_prevents_station_overweighting(self) -> None:
        # Station 1 supplies multiple entries (same weight as station 2 and 3)
        agg = aggregate_city_readings(
            [
                {"location_id": 1, "value": 10.0, "measured_at_utc": "2026-12-18T13:00:00Z"},
                {"location_id": 1, "value": 12.0, "measured_at_utc": "2026-12-18T14:00:00Z"},
                {"location_id": 2, "value": 30.0, "measured_at_utc": "2026-12-18T14:15:00Z"},
                {"location_id": 3, "value": 90.0, "measured_at_utc": "2026-12-18T13:45:00Z"},
            ]
        )
        # Median of [12.0, 30.0, 90.0] = 30.0
        self.assertEqual(agg["median_pm25"], 30.0)
        self.assertEqual(agg["station_count"], 3)
        self.assertEqual(agg["latest_measured_at_utc"], "2026-12-18T14:15:00Z")
        self.assertEqual(agg["status"], "HIGH")

    def test_single_and_zero_station_confidence_statuses(self) -> None:
        limited = aggregate_city_readings(
            [{"location_id": 5, "value": 54.2, "measured_at_utc": "2026-12-18T14:00:00Z"}]
        )
        self.assertEqual(limited["status"], "LIMITED")
        self.assertEqual(limited["confidence_category"], "LIMITED")
        self.assertEqual(limited["median_pm25"], 54.2)

        unavail = aggregate_city_readings([])
        self.assertEqual(unavail["status"], "UNAVAILABLE")
        self.assertEqual(unavail["confidence_category"], "UNAVAILABLE")
        self.assertIsNone(unavail["median_pm25"])
        self.assertEqual(unavail["station_count"], 0)


class LeaderboardRefreshTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.temp_dir.name)
        self.db_path = self.base / "aerodose_test.db"
        self.registry_path = self.base / "registry.json"

        self.registry_path.write_text(
            json.dumps(
                {
                    "search_radius_meters": 25000,
                    "cities": [
                        {
                            "city": "AlphaCity",
                            "country": "CountryA",
                            "region": "RegionA",
                            "coordinates": {"latitude": 10.0, "longitude": 10.0},
                            "stations": [
                                {"location_id": 1001, "name": "Alpha-1", "distance_meters": 500, "pm25_sensor_id": 11, "unit": "µg/m³"},
                                {"location_id": 1002, "name": "Alpha-2", "distance_meters": 1000, "pm25_sensor_id": 12, "unit": "µg/m³"},
                                {"location_id": 1003, "name": "Alpha-3", "distance_meters": 1500, "pm25_sensor_id": 13, "unit": "µg/m³"},
                            ],
                        },
                        {
                            "city": "Hanoi",
                            "country": "Vietnam",
                            "region": "Southeast Asia",
                            "coordinates": {"latitude": 21.0, "longitude": 105.8},
                            "stations": [
                                {"location_id": 2001, "name": "Hanoi-1", "distance_meters": 800, "pm25_sensor_id": 21, "unit": "µg/m³"},
                            ],
                        },
                        {
                            "city": "StaleCity",
                            "country": "CountryC",
                            "region": "RegionC",
                            "coordinates": {"latitude": 30.0, "longitude": 30.0},
                            "stations": [
                                {"location_id": 3001, "name": "Stale-1", "distance_meters": 900, "pm25_sensor_id": 31, "unit": "µg/m³"},
                            ],
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )

        self.settings = Settings(
            openaq_api_key="test-key",
            openaq_base_url="https://api.openaq.org/v3",
            openaq_timeout_seconds=10.0,
            stale_threshold_minutes=180,
            cors_origins=("http://localhost:5173",),
            leaderboard_db_path=self.db_path,
            leaderboard_refresh_minutes=45,
            leaderboard_max_stations_per_city=5,
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    async def test_refresh_handles_partial_failures_stale_and_caching(self) -> None:
        now = datetime(2026, 12, 18, 16, 0, tzinfo=timezone.utc)
        fresh_1 = (now - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
        fresh_2 = (now - timedelta(minutes=45)).strftime("%Y-%m-%dT%H:%M:%SZ")
        stale_ts = (now - timedelta(minutes=300)).strftime("%Y-%m-%dT%H:%M:%SZ")

        sleep_calls: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            sleep_calls.append(seconds)

        stub = StubOpenAQClient(
            responses={
                1001: {"location_id": 1001, "sensor_id": 11, "value": 20.0, "measured_at_utc": fresh_1},
                1002: {"location_id": 1002, "sensor_id": 12, "value": 40.0, "measured_at_utc": fresh_2},
                # Partial API failure on station 1003
                1003: OpenAQUpstreamError("Timeout", status_code=504),
                2001: {"location_id": 2001, "sensor_id": 21, "value": 65.5, "measured_at_utc": fresh_1},
                # Stale reading on station 3001
                3001: {"location_id": 3001, "sensor_id": 31, "value": 99.0, "measured_at_utc": stale_ts},
            },
            rate_remaining=2,
        )

        service = LeaderboardService(self.settings, client=stub, sleep_fn=fake_sleep)
        service.initialize(registry_path=self.registry_path)

        summary = await service.refresh_leaderboard(now_utc=now, registry_path=self.registry_path)
        self.assertEqual(summary["status"], "partial")
        self.assertEqual(summary["requests_made"], 5)
        self.assertEqual(summary["cities_updated"], 3)
        self.assertEqual(summary["station_errors"], 1)
        # Confirmed rate-limit sleep triggered because remaining <= 2
        self.assertTrue(any(s >= 3.0 for s in sleep_calls))

        board = service.get_cached_leaderboard(now_utc=now)
        ranked = board["ranked_cities"]
        limited = board["limited_cities"]
        unavailable = board["unavailable_cities"]

        self.assertEqual([c["city"] for c in ranked], ["AlphaCity"])
        self.assertEqual(ranked[0]["confidence_category"], "HIGH")
        self.assertEqual(ranked[0]["median_pm25"], 30.0)
        self.assertEqual(ranked[0]["selected_station_count"], 3)
        self.assertEqual(ranked[0]["contributing_station_count"], 2)

        self.assertEqual([c["city"] for c in limited], ["Hanoi"])
        self.assertEqual(limited[0]["confidence_category"], "LIMITED")
        self.assertEqual(limited[0]["median_pm25"], 65.5)
        self.assertEqual(limited[0]["selected_station_count"], 1)
        self.assertEqual(limited[0]["contributing_station_count"], 1)

        self.assertEqual(len(unavailable), 1)
        self.assertEqual(unavailable[0]["city"], "StaleCity")
        self.assertEqual(unavailable[0]["selected_station_count"], 1)
        self.assertEqual(unavailable[0]["contributing_station_count"], 0)
        self.assertIsNone(unavailable[0]["median_pm25"])

        # Refresh within 45-min interval should be skipped (0 additional OpenAQ calls)
        prev_calls = len(stub.calls)
        skipped = await service.refresh_if_due(
            now_utc=now + timedelta(minutes=15),
            registry_path=self.registry_path,
        )
        self.assertIsNone(skipped)
        self.assertEqual(len(stub.calls), prev_calls)

        # Refresh after 45-min interval should run
        ran_again = await service.refresh_if_due(
            now_utc=now + timedelta(minutes=46),
            registry_path=self.registry_path,
        )
        self.assertIsNotNone(ran_again)
        self.assertGreater(len(stub.calls), prev_calls)

    async def test_failed_refresh_preserves_prior_cached_snapshots(self) -> None:
        now = datetime(2026, 12, 18, 16, 0, tzinfo=timezone.utc)
        fresh = (now - timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%SZ")

        async def no_sleep(_: float) -> None:
            return None

        good_stub = StubOpenAQClient(
            responses={
                1001: {"location_id": 1001, "sensor_id": 11, "value": 18.0, "measured_at_utc": fresh},
                1002: {"location_id": 1002, "sensor_id": 12, "value": 22.0, "measured_at_utc": fresh},
                1003: {"location_id": 1003, "sensor_id": 13, "value": 20.0, "measured_at_utc": fresh},
                2001: {"location_id": 2001, "sensor_id": 21, "value": 50.0, "measured_at_utc": fresh},
                3001: {"location_id": 3001, "sensor_id": 31, "value": 10.0, "measured_at_utc": fresh},
            }
        )
        service = LeaderboardService(self.settings, client=good_stub, sleep_fn=no_sleep)
        service.initialize(registry_path=self.registry_path)
        await service.refresh_leaderboard(now_utc=now, registry_path=self.registry_path)

        # Subsequent refresh fails due to missing API key -> prior cached snapshots remain intact
        bad_settings = Settings(
            openaq_api_key="",
            openaq_base_url=self.settings.openaq_base_url,
            openaq_timeout_seconds=10.0,
            stale_threshold_minutes=180,
            cors_origins=self.settings.cors_origins,
            leaderboard_db_path=self.db_path,
            leaderboard_refresh_minutes=45,
            leaderboard_max_stations_per_city=5,
        )
        failing_service = LeaderboardService(bad_settings, sleep_fn=no_sleep)
        failed = await failing_service.refresh_leaderboard(
            now_utc=now + timedelta(minutes=50),
            registry_path=self.registry_path,
        )
        self.assertEqual(failed["status"], "failed")

        snapshots = get_latest_city_snapshots(self.db_path)
        self.assertEqual(len(snapshots), 3)
        self.assertTrue(all(s["median_pm25"] is not None for s in snapshots))

    def test_retention_pruning_keeps_latest_snapshot_per_city(self) -> None:
        seed_verified_cities(
            self.db_path,
            registry_path=self.registry_path,
            max_stations_per_city=5,
        )
        now = datetime(2026, 12, 18, 16, 0, tzinfo=timezone.utc)
        old_reading = (now - timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
        recent_reading = (now - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        old_snap = (now - timedelta(days=40)).strftime("%Y-%m-%dT%H:%M:%SZ")
        newer_old_snap = (now - timedelta(days=35)).strftime("%Y-%m-%dT%H:%M:%SZ")

        with get_connection(self.db_path) as conn:
            hanoi_id = conn.execute("SELECT city_id FROM cities WHERE name='Hanoi'").fetchone()[0]
            alpha_id = conn.execute("SELECT city_id FROM cities WHERE name='AlphaCity'").fetchone()[0]

        save_city_refresh_bundle(
            self.db_path,
            city_id=hanoi_id,
            readings=[
                {"sensor_id": 21, "location_id": 2001, "value": 40.0, "unit": "µg/m³", "measured_at_utc": old_reading},
                {"sensor_id": 21, "location_id": 2001, "value": 50.0, "unit": "µg/m³", "measured_at_utc": recent_reading},
            ],
            fetched_at_utc=old_snap,
            median_pm25=40.0,
            selected_station_count=1,
            contributing_station_count=1,
            latest_measured_at_utc=old_reading,
            calculated_at_utc=old_snap,
            status="LIMITED",
            confidence_category="LIMITED",
        )
        # Only old snapshots exist for AlphaCity; pruning must preserve its newest snapshot
        save_city_refresh_bundle(
            self.db_path,
            city_id=alpha_id,
            readings=[],
            fetched_at_utc=old_snap,
            median_pm25=20.0,
            selected_station_count=3,
            contributing_station_count=3,
            latest_measured_at_utc=old_reading,
            calculated_at_utc=old_snap,
            status="HIGH",
            confidence_category="HIGH",
        )
        save_city_refresh_bundle(
            self.db_path,
            city_id=alpha_id,
            readings=[],
            fetched_at_utc=newer_old_snap,
            median_pm25=25.0,
            selected_station_count=3,
            contributing_station_count=3,
            latest_measured_at_utc=old_reading,
            calculated_at_utc=newer_old_snap,
            status="HIGH",
            confidence_category="HIGH",
        )

        pruned = prune_old_records(
            self.db_path,
            reading_retention_days=7,
            snapshot_retention_days=30,
            now_utc=now,
        )
        self.assertEqual(pruned["readings_deleted"], 1)
        self.assertEqual(pruned["snapshots_deleted"], 1)

        with get_connection(self.db_path) as conn:
            remaining_readings = conn.execute("SELECT COUNT(*) FROM station_readings").fetchone()[0]
            alpha_snaps = conn.execute(
                "SELECT median_pm25 FROM city_snapshots WHERE city_id = ?", (alpha_id,)
            ).fetchall()

        self.assertEqual(remaining_readings, 1)
        self.assertEqual(len(alpha_snaps), 1)
        self.assertEqual(alpha_snaps[0]["median_pm25"], 25.0)

    async def test_refresh_rejects_missing_or_unsupported_station_units(self) -> None:
        unit_registry = self.base / "unit_registry.json"
        unit_registry.write_text(
            json.dumps(
                {
                    "search_radius_meters": 25000,
                    "cities": [
                        {
                            "city": "MixedUnitCity",
                            "country": "TestLand",
                            "region": "Test",
                            "coordinates": {"latitude": 5.0, "longitude": 5.0},
                            "stations": [
                                {"location_id": 9001, "name": "Missing-Unit", "distance_meters": 100, "pm25_sensor_id": 91},
                                {"location_id": 9002, "name": "Unsupported-Unit", "distance_meters": 200, "pm25_sensor_id": 92, "unit": "ppb"},
                                {"location_id": 9003, "name": "Mg-Unit", "distance_meters": 300, "pm25_sensor_id": 93, "unit": "mg/m³"},
                            ],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

        now = datetime(2026, 12, 18, 16, 0, tzinfo=timezone.utc)
        fresh = (now - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")

        async def no_sleep(_: float) -> None:
            return None

        stub = StubOpenAQClient(
            responses={
                # Missing unit in both registry and /latest -> must be rejected, NOT assumed µg/m³
                9001: {"location_id": 9001, "sensor_id": 91, "value": 25.0, "measured_at_utc": fresh},
                # Unsupported unit 'ppb' -> must be rejected
                9002: {"location_id": 9002, "sensor_id": 92, "value": 18.0, "measured_at_utc": fresh},
                # Verified 'mg/m³' -> converted to 42.0 µg/m³
                9003: {"location_id": 9003, "sensor_id": 93, "value": 0.042, "measured_at_utc": fresh},
            }
        )

        service = LeaderboardService(self.settings, client=stub, sleep_fn=no_sleep)
        service.initialize(registry_path=unit_registry)
        await service.refresh_leaderboard(now_utc=now, registry_path=unit_registry)

        board = service.get_cached_leaderboard(now_utc=now)
        self.assertEqual(board["ranked_cities"], [])
        self.assertEqual(len(board["limited_cities"]), 1)
        city_entry = board["limited_cities"][0]
        self.assertEqual(city_entry["median_pm25"], 42.0)
        self.assertEqual(city_entry["selected_station_count"], 3)
        self.assertEqual(city_entry["contributing_station_count"], 1)
        self.assertEqual(city_entry["confidence_category"], "LIMITED")

        with get_connection(self.db_path) as conn:
            snap = conn.execute("SELECT error_note FROM city_snapshots").fetchone()
        self.assertIn("station 9001: missing_unit", snap["error_note"])
        self.assertIn("station 9002: unsupported_unit", snap["error_note"])


if __name__ == "__main__":
    unittest.main()
