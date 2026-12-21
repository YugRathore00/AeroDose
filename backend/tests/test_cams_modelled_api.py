"""Tests for CAMS modelled PM2.5 read service and API endpoint (Milestone 6C.1).

Zero network calls — never contacts OpenAQ or Copernicus ADS.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.cams_db import (
    CamsCycleRecord,
    DEFAULT_CAMS_ATTRIBUTION,
    DEFAULT_CAMS_DATASET_ID,
    DEFAULT_CAMS_LICENCE,
    init_cams_db,
    upsert_cams_cycle,
)
from app.config import Settings
from app.main import app
from app.routers.modelled import get_cams_modelled_service
from app.services.cams_reader import (
    CamsModelledService,
    CamsReadError,
    GridCellReading,
    find_nearest_index,
    normalize_longitude_for_grid,
    select_forecast_cycle_and_lead,
)
from app.services.cams_storage import CamsStorageManager


def _make_settings(tmp: str) -> Settings:
    root = Path(tmp)
    return Settings(
        openaq_api_key="unused-should-never-be-called",
        openaq_base_url="https://api.openaq.org/v3",
        openaq_timeout_seconds=5.0,
        stale_threshold_minutes=180,
        cors_origins=("http://localhost:5173",),
        cams_data_dir=root / "cams",
        cams_db_path=root / "cams_meta.db",
        cams_stale_hours=36,
    )


def _seed_ready_cycle(
    settings: Settings,
    *,
    ref_time: str = "2026-12-18T00:00:00Z",
    lead_hours: tuple[int, ...] = tuple(range(25)),
    file_name: str = "cams_global_20261218_00Z_lt000_024_s1.nc",
    payload: bytes = b"synthetic-nc-bytes",
    status: str = "ready",
) -> int:
    init_cams_db(settings.cams_db_path)
    storage = CamsStorageManager(settings.cams_data_dir)
    info = storage.write_bytes_atomic(file_name, payload, overwrite=True)
    record = CamsCycleRecord(
        dataset_id=DEFAULT_CAMS_DATASET_ID,
        forecast_reference_time_utc=ref_time,
        lead_hours_min=min(lead_hours),
        lead_hours_max=max(lead_hours),
        lead_step_hours=1,
        available_lead_hours=lead_hours,
        valid_time_min_utc=ref_time,
        valid_time_max_utc="2026-12-19T00:00:00Z",
        file_path=info.relative_path,
        file_bytes=info.file_bytes,
        file_sha256=info.file_sha256,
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
        total_cells=451 * 900 * len(lead_hours),
        missing_cells=0,
        min_ug_m3=0.0,
        max_ug_m3=1198.3479,
        licence=DEFAULT_CAMS_LICENCE,
        attribution=DEFAULT_CAMS_ATTRIBUTION,
        retrieved_at_utc="2026-12-18T12:15:00Z",
        status=status,
    )
    return upsert_cams_cycle(settings.cams_db_path, record)


class GridMathTests(unittest.TestCase):
    def test_longitude_normalization(self) -> None:
        self.assertAlmostEqual(normalize_longitude_for_grid(180.0, "[-180, 180)"), -180.0)
        self.assertAlmostEqual(normalize_longitude_for_grid(-180.0, "[-180, 180)"), -180.0)
        self.assertAlmostEqual(normalize_longitude_for_grid(179.6, "[-180, 180)"), 179.6)
        self.assertAlmostEqual(normalize_longitude_for_grid(-10.0, "[0, 360)"), 350.0)
        with self.assertRaises(ValueError):
            normalize_longitude_for_grid(10.0, "invalid")

    def test_descending_lat_and_ascending_lon_nearest_index(self) -> None:
        lats_desc = [90.0, 89.6, 89.2, 0.0, -89.6, -90.0]
        self.assertEqual(find_nearest_index(lats_desc, 90.0), 0)
        self.assertEqual(find_nearest_index(lats_desc, 89.3), 2)
        self.assertEqual(find_nearest_index(lats_desc, -90.0), 5)

        lons_asc = [-180.0, -179.6, 0.0, 179.2, 179.6]
        self.assertEqual(find_nearest_index(lons_asc, -180.0, circular=True), 0)
        # 179.9 wraps closest to -180.0 (0.1 deg away vs 0.3 deg to 179.6)
        self.assertEqual(find_nearest_index(lons_asc, 179.9, circular=True), 0)
        self.assertEqual(find_nearest_index(lons_asc, 179.6, circular=True), 4)


class ForecastSelectionTests(unittest.TestCase):
    def test_selects_freshest_cycle_and_latest_non_future_lead(self) -> None:
        cycles = [
            {
                "cycle_id": 1,
                "status": "ready",
                "forecast_reference_time_utc": "2026-12-18T00:00:00Z",
                "available_lead_hours": list(range(25)),
            },
            {
                "cycle_id": 2,
                "status": "ready",
                "forecast_reference_time_utc": "2026-12-18T12:00:00Z",
                "available_lead_hours": list(range(25)),
            },
            {
                "cycle_id": 3,
                "status": "pending",
                "forecast_reference_time_utc": "2026-12-19T00:00:00Z",
                "available_lead_hours": list(range(25)),
            },
        ]
        target = datetime(2026, 12, 18, 15, 30, tzinfo=timezone.utc)
        selected = select_forecast_cycle_and_lead(cycles, target_time_utc=target, now_utc=target)
        self.assertIsNotNone(selected)
        self.assertEqual(selected.cycle["cycle_id"], 2)
        self.assertEqual(selected.lead_time_hours, 3)
        self.assertEqual(selected.valid_time_utc, datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc))
        self.assertEqual(selected.valid_time_offset_minutes, -30)

    def test_returns_none_when_all_valid_times_are_in_future(self) -> None:
        cycles = [
            {
                "cycle_id": 1,
                "status": "ready",
                "forecast_reference_time_utc": "2026-12-18T12:00:00Z",
                "available_lead_hours": list(range(25)),
            }
        ]
        target = datetime(2026, 12, 18, 11, 0, tzinfo=timezone.utc)
        self.assertIsNone(select_forecast_cycle_and_lead(cycles, target_time_utc=target, now_utc=target))


class ModelledApiTests(unittest.TestCase):
    def _client_with_service(self, service: CamsModelledService) -> TestClient:
        app.dependency_overrides[get_cams_modelled_service] = lambda: service
        return TestClient(app)

    def tearDown(self) -> None:
        app.dependency_overrides.clear()

    def test_valid_request_converts_units_labels_modelled_and_skips_openaq(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(tmp)
            _seed_ready_cycle(settings)

            def fake_reader(nc_path, *, variable_name, target_lat, target_lon, lead_time_hours, lon_convention):
                self.assertEqual(variable_name, "pm2p5")
                self.assertEqual(lead_time_hours, 12)
                return GridCellReading(
                    grid_lat=12.8,
                    grid_lon=77.6,
                    raw_value=2.84e-8,
                    raw_unit="kg m**-3",
                    variable_name="pm2p5",
                    actual_lead_hours=12,
                )

            service = CamsModelledService(
                settings,
                cell_reader=fake_reader,
                clock=lambda: datetime(2026, 12, 18, 12, 15, tzinfo=timezone.utc),
            )
            client = self._client_with_service(service)

            with patch("app.services.openaq_client.OpenAQClient.fetch_local_pm25") as openaq_mock:
                resp = client.get("/api/air-quality/modelled?lat=12.9716&lon=77.5946")
                openaq_mock.assert_not_called()

            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertEqual(body["status"], "current")
            self.assertEqual(body["data_type"], "modelled")
            self.assertEqual(body["source"], "Copernicus CAMS Global")
            self.assertEqual(body["pm25"]["value"], 28.4)
            self.assertEqual(body["pm25"]["unit"], "µg/m³")
            self.assertEqual(body["grid_cell"]["latitude"], 12.8)
            self.assertEqual(body["grid_cell"]["longitude"], 77.6)
            self.assertEqual(body["forecast"]["reference_time_utc"], "2026-12-18T00:00:00Z")
            self.assertEqual(body["forecast"]["valid_time_utc"], "2026-12-18T12:00:00Z")
            self.assertEqual(body["forecast"]["lead_time_hours"], 12)
            self.assertIn("Contains modified Copernicus Atmosphere Monitoring Service information", body["attribution"]["text"])

    def test_invalid_coordinates_return_422(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service = CamsModelledService(_make_settings(tmp))
            client = self._client_with_service(service)
            self.assertEqual(client.get("/api/air-quality/modelled?lat=95&lon=77").status_code, 422)
            self.assertEqual(client.get("/api/air-quality/modelled?lat=12&lon=181").status_code, 422)
            self.assertEqual(client.get("/api/air-quality/modelled?lat=-91&lon=0").status_code, 422)

    def test_boundary_coordinates_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(tmp)
            _seed_ready_cycle(settings)
            service = CamsModelledService(
                settings,
                cell_reader=lambda *a, **kw: GridCellReading(90.0, -180.0, 1e-9, "kg m**-3", "pm2p5", 0),
                clock=lambda: datetime(2026, 12, 18, 0, 10, tzinfo=timezone.utc),
            )
            client = self._client_with_service(service)
            resp = client.get("/api/air-quality/modelled?lat=90&lon=180")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json()["pm25"]["value"], 1.0)

    def test_missing_metadata_db_returns_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service = CamsModelledService(_make_settings(tmp))
            client = self._client_with_service(service)
            resp = client.get("/api/air-quality/modelled?lat=12.9&lon=77.6")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json()["status"], "unavailable")
            self.assertIsNone(resp.json()["pm25"])

    def test_missing_and_size_mismatched_file_return_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(tmp)
            _seed_ready_cycle(settings)
            nc_path = settings.cams_data_dir / "cams_global_20261218_00Z_lt000_024_s1.nc"
            nc_path.unlink()

            service = CamsModelledService(
                settings,
                clock=lambda: datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc),
            )
            client = self._client_with_service(service)
            resp = client.get("/api/air-quality/modelled?lat=12.9&lon=77.6")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json()["status"], "unavailable")
            self.assertIn("missing", resp.json()["message"].lower())

            # Size mismatch
            nc_path.write_bytes(b"wrong-size")
            resp2 = client.get("/api/air-quality/modelled?lat=12.9&lon=77.6")
            self.assertEqual(resp2.json()["status"], "unavailable")
            self.assertIn("size", resp2.json()["message"].lower())

    def test_corrupt_file_missing_var_and_invalid_values_return_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(tmp)
            _seed_ready_cycle(settings)

            def corrupt_reader(*a, **kw):
                raise CamsReadError("Forecast file could not be read or appears corrupt.")

            def missing_var_reader(*a, **kw):
                raise CamsReadError("Expected variable 'pm2p5' not found in NetCDF file.")

            bad_cases = [
                corrupt_reader,
                missing_var_reader,
                lambda *a, **kw: GridCellReading(12.8, 77.6, float("nan"), "kg m**-3", "pm2p5", 12),
                lambda *a, **kw: GridCellReading(12.8, 77.6, float("inf"), "kg m**-3", "pm2p5", 12),
                lambda *a, **kw: GridCellReading(12.8, 77.6, -1e-9, "kg m**-3", "pm2p5", 12),
                lambda *a, **kw: GridCellReading(12.8, 77.6, 1e-8, "ug/m3", "pm2p5", 12),
            ]
            for reader in bad_cases:
                with self.subTest(reader=reader):
                    service = CamsModelledService(
                        settings,
                        cell_reader=reader,
                        clock=lambda: datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc),
                    )
                    client = self._client_with_service(service)
                    resp = client.get("/api/air-quality/modelled?lat=12.9&lon=77.6")
                    self.assertEqual(resp.status_code, 200)
                    self.assertEqual(resp.json()["status"], "unavailable")
                    self.assertIsNone(resp.json()["pm25"])

    def test_stale_cycle_marked_stale_not_current(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(tmp)
            _seed_ready_cycle(settings)
            service = CamsModelledService(
                settings,
                cell_reader=lambda *a, **kw: GridCellReading(12.8, 77.6, 1e-8, "kg m**-3", "pm2p5", 24),
                clock=lambda: datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc),
            )
            client = self._client_with_service(service)
            resp = client.get("/api/air-quality/modelled?lat=12.9&lon=77.6")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json()["status"], "stale")
            self.assertEqual(resp.json()["freshness"]["status"], "stale")


if __name__ == "__main__":
    unittest.main()
