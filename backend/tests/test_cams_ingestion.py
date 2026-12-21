"""Unit tests for CAMS Global ingestion pipeline (Milestone 6B.2).

All tests use synthetic fixtures and mocked ADS interactions — zero network calls.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.cams_db import (
    get_cams_cycle_by_id,
    get_last_cams_ingestion_run,
    get_latest_ready_cycle,
)
from app.services.cams_ingestion import (
    CamsArchiveError,
    CamsCredentialsError,
    CamsIngestionLock,
    CamsLockError,
    CamsValidationError,
    LOCK_FILENAME,
    NetcdfInspection,
    build_cams_request,
    check_ads_credentials,
    ingest_cams_cycle,
    validate_and_extract_netcdf_zip,
    validate_cams_netcdf,
)
from app.services.cams_storage import compute_sha256


def _valid_inspection(
    *,
    ref_time: str = "2026-12-18T00:00:00Z",
    lead_hours: tuple[int, ...] = tuple(range(25)),
    variable_name: str = "pm2p5",
    raw_units: str = "kg m**-3",
    lat_count: int = 451,
    lon_count: int = 900,
    lon_convention: str = "[-180, 180)",
    missing_cells: int = 0,
    negative_cells: int = 0,
    non_finite_cells: int = 0,
    max_ug_m3: float = 1032.17,
) -> NetcdfInspection:
    total = lat_count * lon_count * len(lead_hours)
    return NetcdfInspection(
        variable_name=variable_name,
        raw_units=raw_units,
        lat_count=lat_count,
        lon_count=lon_count,
        resolution_deg=0.4,
        lat_min=-90.0,
        lat_max=90.0,
        lat_ordering="descending",
        lon_min=-180.0,
        lon_max=179.6,
        lon_ordering="ascending",
        lon_convention=lon_convention,
        forecast_reference_time_utc=ref_time,
        available_lead_hours=lead_hours,
        valid_time_min_utc=ref_time,
        valid_time_max_utc="2026-12-19T00:00:00Z",
        total_cells=total,
        missing_cells=missing_cells,
        negative_cells=negative_cells,
        non_finite_cells=non_finite_cells,
        min_ug_m3=0.01,
        max_ug_m3=max_ug_m3,
        mean_ug_m3=9.6,
        median_ug_m3=6.7,
    )


def _write_zip(zip_path: Path, entries: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(zip_path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return zip_path


class RequestAndCredentialsTests(unittest.TestCase):
    def test_build_cams_request_matches_milestone_6a_schema(self) -> None:
        req = build_cams_request("2026-12-18T00:00:00Z", lead_hours_min=0, lead_hours_max=24)
        self.assertEqual(req["variable"], ["particulate_matter_2.5um"])
        self.assertEqual(req["date"], ["2026-12-18/2026-12-18"])
        self.assertEqual(req["time"], ["00:00"])
        self.assertEqual(req["leadtime_hour"], [str(h) for h in range(25)])
        self.assertEqual(req["type"], ["forecast"])
        self.assertEqual(req["data_format"], "netcdf_zip")
        self.assertEqual(req["area"], [90.0, -180.0, -90.0, 180.0])

        with self.assertRaises(ValueError):
            build_cams_request("2026-12-18T06:00:00Z")  # invalid cycle hour
        with self.assertRaises(ValueError):
            build_cams_request("2026-12-18T00:00:00")  # naive timestamp
        with self.assertRaises(ValueError):
            build_cams_request("2026-12-18T00:00:00Z", lead_hours_max=121)

    def test_check_ads_credentials_missing_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            env = {k: v for k, v in os.environ.items() if k not in ("CDSAPI_RC", "CDSAPI_KEY", "ADS_API_KEY")}
            with patch.dict(os.environ, env, clear=True), patch("pathlib.Path.home", return_value=fake_home):
                with self.assertRaises(CamsCredentialsError):
                    check_ads_credentials()

    def test_check_ads_credentials_accepts_missing_rc_override_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does_not_exist.rc"
            with patch.dict(os.environ, {"CDSAPI_RC": str(missing)}, clear=False):
                with self.assertRaises(CamsCredentialsError):
                    check_ads_credentials()


class ZipValidationTests(unittest.TestCase):
    def test_valid_single_nc_zip_extracts_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            zpath = _write_zip(Path(tmp) / "ok.zip", {"data_sfc.nc": b"synthetic-nc-bytes"})
            extracted = validate_and_extract_netcdf_zip(zpath, Path(tmp) / "stage")
            self.assertTrue(extracted.is_file())
            self.assertEqual(extracted.read_bytes(), b"synthetic-nc-bytes")

    def test_rejects_corrupt_empty_multiple_and_non_nc_archives(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            corrupt = root / "corrupt.zip"
            corrupt.write_bytes(b"not-a-zip")
            with self.assertRaises(CamsArchiveError):
                validate_and_extract_netcdf_zip(corrupt, root / "s1")

            empty_zip = _write_zip(root / "empty.zip", {})
            with self.assertRaises(CamsArchiveError):
                validate_and_extract_netcdf_zip(empty_zip, root / "s2")

            multi_zip = _write_zip(root / "multi.zip", {"a.nc": b"1", "b.nc": b"2"})
            with self.assertRaises(CamsArchiveError):
                validate_and_extract_netcdf_zip(multi_zip, root / "s3")

            txt_zip = _write_zip(root / "txt.zip", {"readme.txt": b"hello"})
            with self.assertRaises(CamsArchiveError):
                validate_and_extract_netcdf_zip(txt_zip, root / "s4")

            zero_nc = _write_zip(root / "zero.zip", {"data_sfc.nc": b""})
            with self.assertRaises(CamsArchiveError):
                validate_and_extract_netcdf_zip(zero_nc, root / "s5")

    def test_rejects_unsafe_archive_paths_and_symlink_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for idx, bad_name in enumerate(
                ["../escape.nc", "sub/../../escape.nc", "/etc/evil.nc", "C:\\evil.nc"]
            ):
                with self.subTest(entry=bad_name):
                    zp = _write_zip(root / f"bad_{idx}.zip", {bad_name: b"payload"})
                    with self.assertRaises(CamsArchiveError):
                        validate_and_extract_netcdf_zip(zp, root / f"out_{idx}")

            sym_zip = root / "symlink.zip"
            with zipfile.ZipFile(sym_zip, "w") as zf:
                zi = zipfile.ZipInfo("link.nc")
                zi.external_attr = (stat.S_IFLNK | 0o777) << 16
                zf.writestr(zi, "/etc/passwd")
            with self.assertRaises(CamsArchiveError):
                validate_and_extract_netcdf_zip(sym_zip, root / "out_sym")

    def test_rejects_oversized_uncompressed_archive_entry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            zpath = _write_zip(root / "big.zip", {"data_sfc.nc": b"x" * 1024})
            with self.assertRaisesRegex(CamsArchiveError, "exceeds maximum allowed size"):
                validate_and_extract_netcdf_zip(
                    zpath,
                    root / "out_big",
                    max_uncompressed_bytes=512,
                )
            self.assertEqual(list((root / "out_big").glob("*.nc")), [])


class NetcdfValidationTests(unittest.TestCase):
    def test_validation_accepts_expected_structure_and_warns_on_missing_or_high(self) -> None:
        res_ok = validate_cams_netcdf(
            Path("dummy.nc"),
            expected_reference_time_utc="2026-12-18T00:00:00Z",
            expected_lead_hours=tuple(range(25)),
            inspector=lambda _: _valid_inspection(),
        )
        self.assertEqual(res_ok.errors, ())
        self.assertEqual(res_ok.warnings, ())

        res_warn = validate_cams_netcdf(
            Path("dummy.nc"),
            expected_reference_time_utc="2026-12-18T00:00:00Z",
            expected_lead_hours=tuple(range(25)),
            inspector=lambda _: _valid_inspection(missing_cells=5, max_ug_m3=2500.0),
        )
        self.assertEqual(res_warn.errors, ())
        self.assertEqual(len(res_warn.warnings), 2)

        # Audit diagnostic: >1000 ug/m3 emits non-fatal warning while preserving raw data
        res_diag = validate_cams_netcdf(
            Path("dummy.nc"),
            expected_reference_time_utc="2026-12-18T00:00:00Z",
            expected_lead_hours=tuple(range(25)),
            inspector=lambda _: NetcdfInspection(
                **{**_valid_inspection(max_ug_m3=1198.3479).__dict__, "cells_gt_1000_ug_m3": 18}
            ),
        )
        self.assertEqual(res_diag.errors, ())
        self.assertEqual(len(res_diag.warnings), 1)
        self.assertIn("18 cells exceed 1000", res_diag.warnings[0])

    def test_validation_rejects_misaligned_valid_times(self) -> None:
        bad_time = NetcdfInspection(
            **{
                **_valid_inspection().__dict__,
                "valid_times_aligned": False,
                "valid_time_alignment_error": "Timestep 2: valid_time != reference_time+lead.",
            }
        )
        res = validate_cams_netcdf(
            Path("dummy.nc"),
            expected_reference_time_utc="2026-12-18T00:00:00Z",
            expected_lead_hours=tuple(range(25)),
            inspector=lambda _: bad_time,
        )
        self.assertTrue(any("Forecast timestamp inconsistency" in err for err in res.errors))

    def test_validation_rejects_bad_units_dims_negative_nonfinite_and_leads(self) -> None:
        cases = [
            ("wrong_var", _valid_inspection(variable_name="pm10")),
            ("wrong_units", _valid_inspection(raw_units="ug/m3")),
            ("wrong_dims", _valid_inspection(lat_count=100, lon_count=200)),
            ("wrong_lon_conv", _valid_inspection(lon_convention="[0, 360)")),
            ("wrong_leads", _valid_inspection(lead_hours=(0, 3, 6))),
            ("negative_vals", _valid_inspection(negative_cells=2)),
            ("non_finite_vals", _valid_inspection(non_finite_cells=1)),
        ]
        for label, insp in cases:
            with self.subTest(case=label):
                res = validate_cams_netcdf(
                    Path("dummy.nc"),
                    expected_reference_time_utc="2026-12-18T00:00:00Z",
                    expected_lead_hours=tuple(range(25)),
                    inspector=lambda _, i=insp: i,
                )
                self.assertTrue(len(res.errors) > 0)


class LockTests(unittest.TestCase):
    def test_lock_prevents_concurrent_access_and_cleans_up_on_exception(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / LOCK_FILENAME
            with CamsIngestionLock(lock_path):
                self.assertTrue(lock_path.exists())
                with self.assertRaises(CamsLockError):
                    CamsIngestionLock(lock_path).acquire()
            self.assertFalse(lock_path.exists())

            with self.assertRaises(RuntimeError):
                with CamsIngestionLock(lock_path):
                    raise RuntimeError("boom")
            self.assertFalse(lock_path.exists())

    def test_lock_never_steals_stale_or_unreadable_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / LOCK_FILENAME
            lock_path.write_text(
                json.dumps({"pid": 999999, "host": "other-host", "acquired_at_utc": "2026-12-18T00:00:00Z"}),
                encoding="utf-8",
            )
            with self.assertRaises(CamsLockError):
                CamsIngestionLock(lock_path).acquire()
            self.assertTrue(lock_path.exists())

            lock_path.write_text("{corrupt", encoding="utf-8")
            with self.assertRaises(CamsLockError):
                CamsIngestionLock(lock_path).acquire()
            self.assertTrue(lock_path.exists())


class EndToEndIngestionTests(unittest.TestCase):
    def test_mocked_ingestion_lifecycle_and_duplicate_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "cams_meta.db"
            data_dir = root / "cams"
            raw_nc = b"CDF\x01mock-global-netcdf-content"
            dl_calls = {"count": 0}

            def fake_downloader(dataset_id: str, request: dict, dest_zip: Path) -> str:
                dl_calls["count"] += 1
                _write_zip(dest_zip, {"data_sfc.nc": raw_nc})
                return "mock-req-001"

            res1 = ingest_cams_cycle(
                forecast_reference_time_utc="2026-12-18T00:00:00Z",
                db_path=db_path,
                data_dir=data_dir,
                downloader=fake_downloader,
                inspector=lambda _: _valid_inspection(),
                credential_checker=lambda: "env_var",
            )
            self.assertEqual(res1.status, "completed")
            self.assertEqual(res1.ads_request_id, "mock-req-001")
            self.assertEqual(dl_calls["count"], 1)
            self.assertFalse((data_dir / LOCK_FILENAME).exists())

            cycle = get_cams_cycle_by_id(db_path, res1.cycle_id)
            self.assertEqual(cycle["status"], "ready")
            self.assertEqual(cycle["file_sha256"], compute_sha256(data_dir / res1.relative_path))
            self.assertEqual((data_dir / res1.relative_path).read_bytes(), raw_nc)

            # Second identical run skips without invoking downloader again
            res2 = ingest_cams_cycle(
                forecast_reference_time_utc="2026-12-18T00:00:00Z",
                db_path=db_path,
                data_dir=data_dir,
                downloader=fake_downloader,
                inspector=lambda _: _valid_inspection(),
                credential_checker=lambda: "env_var",
            )
            self.assertEqual(res2.status, "skipped")
            self.assertEqual(dl_calls["count"], 1)
            self.assertEqual(get_last_cams_ingestion_run(db_path)["status"], "skipped")

    def test_failed_download_and_validation_never_mark_ready(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "cams_meta.db"
            data_dir = root / "cams"

            def failing_dl(dataset_id: str, request: dict, dest_zip: Path) -> str:
                raise RuntimeError("ADS queue error")

            with self.assertRaises(RuntimeError):
                ingest_cams_cycle(
                    forecast_reference_time_utc="2026-12-18T00:00:00Z",
                    db_path=db_path,
                    data_dir=data_dir,
                    downloader=failing_dl,
                    inspector=lambda _: _valid_inspection(),
                    credential_checker=lambda: "env_var",
                )
            self.assertIsNone(get_latest_ready_cycle(db_path))
            self.assertEqual(get_last_cams_ingestion_run(db_path)["status"], "failed")
            self.assertFalse((data_dir / LOCK_FILENAME).exists())

            def ok_dl(dataset_id: str, request: dict, dest_zip: Path) -> str:
                _write_zip(dest_zip, {"data_sfc.nc": b"bad-units-nc"})
                return "mock-req-bad"

            with self.assertRaises(CamsValidationError):
                ingest_cams_cycle(
                    forecast_reference_time_utc="2026-12-18T00:00:00Z",
                    db_path=db_path,
                    data_dir=data_dir,
                    downloader=ok_dl,
                    inspector=lambda _: _valid_inspection(raw_units="ug/m3"),
                    credential_checker=lambda: "env_var",
                )
            self.assertIsNone(get_latest_ready_cycle(db_path))
            self.assertEqual(list(data_dir.glob("*.nc")), [])
            self.assertFalse((data_dir / LOCK_FILENAME).exists())

    def test_orphan_cleanup_on_db_failure_allows_clean_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "cams_meta.db"
            data_dir = root / "cams"
            raw_nc = b"CDF\x01mock-global-netcdf-retry"

            def ok_dl(dataset_id: str, request: dict, dest_zip: Path) -> str:
                _write_zip(dest_zip, {"data_sfc.nc": raw_nc})
                return "mock-req-retry"

            with patch(
                "app.services.cams_ingestion.upsert_cams_cycle",
                side_effect=RuntimeError("simulated sqlite failure"),
            ):
                with self.assertRaisesRegex(RuntimeError, "simulated sqlite failure"):
                    ingest_cams_cycle(
                        forecast_reference_time_utc="2026-12-18T00:00:00Z",
                        db_path=db_path,
                        data_dir=data_dir,
                        downloader=ok_dl,
                        inspector=lambda _: _valid_inspection(),
                        credential_checker=lambda: "env_var",
                    )

            # Orphaned file created by the failed run must have been removed
            self.assertEqual(list(data_dir.glob("*.nc")), [])
            self.assertIsNone(get_latest_ready_cycle(db_path))

            # Retry now succeeds cleanly without filename collision
            res = ingest_cams_cycle(
                forecast_reference_time_utc="2026-12-18T00:00:00Z",
                db_path=db_path,
                data_dir=data_dir,
                downloader=ok_dl,
                inspector=lambda _: _valid_inspection(),
                credential_checker=lambda: "env_var",
            )
            self.assertEqual(res.status, "completed")
            self.assertEqual(get_cams_cycle_by_id(db_path, res.cycle_id)["status"], "ready")

    def test_failure_never_deletes_preexisting_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "cams_meta.db"
            data_dir = root / "cams"
            data_dir.mkdir(parents=True)
            preexisting = data_dir / "cams_global_20261218_00Z_lt000_024_s1.nc"
            preexisting.write_bytes(b"preexisting-precious-data")

            def ok_dl(dataset_id: str, request: dict, dest_zip: Path) -> str:
                _write_zip(dest_zip, {"data_sfc.nc": b"new-data"})
                return "mock-req-collision"

            with self.assertRaises(Exception):
                ingest_cams_cycle(
                    forecast_reference_time_utc="2026-12-18T00:00:00Z",
                    db_path=db_path,
                    data_dir=data_dir,
                    downloader=ok_dl,
                    inspector=lambda _: _valid_inspection(),
                    credential_checker=lambda: "env_var",
                )
            self.assertTrue(preexisting.exists())
            self.assertEqual(preexisting.read_bytes(), b"preexisting-precious-data")


if __name__ == "__main__":
    unittest.main()
