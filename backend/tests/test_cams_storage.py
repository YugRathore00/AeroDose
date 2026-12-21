"""Unit tests for CAMS SQLite metadata schema and immutable NetCDF storage (Milestone 6B.1)."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.cams_db import (
    CamsCycleRecord,
    DEFAULT_CAMS_ATTRIBUTION,
    DEFAULT_CAMS_DATASET_ID,
    DEFAULT_CAMS_LICENCE,
    finish_cams_ingestion_run,
    get_cams_cycle_by_id,
    get_last_cams_ingestion_run,
    get_latest_ready_cycle,
    init_cams_db,
    list_cams_cycles,
    start_cams_ingestion_run,
    update_cams_cycle_status,
    upsert_cams_cycle,
)
from app.db import init_db
from app.services.cams_storage import (
    CamsFileExistsError,
    CamsIntegrityError,
    CamsStorageManager,
    UnsafeCamsPathError,
    build_cams_filename,
    compute_sha256,
)


def _sample_record(
    *,
    ref_time: str = "2026-12-18T00:00:00Z",
    file_path: str = "cams_global_20261218_00Z_lt000_024_s1.nc",
    file_bytes: int = 1234,
    file_sha256: str = "a" * 64,
    status: str = "ready",
) -> CamsCycleRecord:
    return CamsCycleRecord(
        dataset_id=DEFAULT_CAMS_DATASET_ID,
        forecast_reference_time_utc=ref_time,
        lead_hours_min=0,
        lead_hours_max=24,
        lead_step_hours=1,
        available_lead_hours=tuple(range(25)),
        valid_time_min_utc="2026-12-18T00:00:00Z",
        valid_time_max_utc="2026-12-19T00:00:00Z",
        file_path=file_path,
        file_bytes=file_bytes,
        file_sha256=file_sha256,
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
        total_cells=405900,
        missing_cells=0,
        min_ug_m3=0.0002,
        max_ug_m3=1032.1756,
        licence=DEFAULT_CAMS_LICENCE,
        attribution=DEFAULT_CAMS_ATTRIBUTION,
        retrieved_at_utc="2026-12-19T09:47:06Z",
        status=status,
    )


class CamsMetadataDbTests(unittest.TestCase):
    def test_schema_creation_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cams_test.db"
            init_cams_db(db_path)
            init_cams_db(db_path)

            conn = sqlite3.connect(db_path)
            try:
                tables = {
                    row[0]
                    for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
            finally:
                conn.close()
            self.assertIn("cams_cycles", tables)
            self.assertIn("cams_ingestion_runs", tables)

    def test_existing_openaq_database_compatibility(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "aerodose.db"
            init_db(db_path)
            init_cams_db(db_path)

            conn = sqlite3.connect(db_path)
            try:
                tables = {
                    row[0]
                    for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
            finally:
                conn.close()
            expected = {
                "cities",
                "stations",
                "station_readings",
                "city_snapshots",
                "refresh_runs",
                "cams_cycles",
                "cams_ingestion_runs",
            }
            self.assertTrue(expected.issubset(tables))

    def test_cycle_metadata_insert_upsert_and_retrieval(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cams_test.db"
            init_cams_db(db_path)

            first = _sample_record(ref_time="2026-12-18T00:00:00Z", file_path="c1.nc")
            second = _sample_record(ref_time="2026-12-18T12:00:00Z", file_path="c2.nc")
            id1 = upsert_cams_cycle(db_path, first)
            id2 = upsert_cams_cycle(db_path, second)
            self.assertNotEqual(id1, id2)

            loaded = get_cams_cycle_by_id(db_path, id1)
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded["dataset_id"], DEFAULT_CAMS_DATASET_ID)
            self.assertEqual(loaded["raw_units"], "kg m**-3")
            self.assertEqual(loaded["lon_convention"], "[-180, 180)")
            self.assertEqual(loaded["available_lead_hours"], list(range(25)))
            self.assertEqual(loaded["licence"], "CC-BY-4.0")

            latest = get_latest_ready_cycle(db_path)
            self.assertIsNotNone(latest)
            self.assertEqual(latest["cycle_id"], id2)

            updated_second = _sample_record(
                ref_time="2026-12-18T12:00:00Z",
                file_path="c2.nc",
                file_bytes=2048,
                file_sha256="b" * 64,
            )
            id2_again = upsert_cams_cycle(db_path, updated_second)
            self.assertEqual(id2_again, id2)
            self.assertEqual(len(list_cams_cycles(db_path)), 2)
            self.assertEqual(get_cams_cycle_by_id(db_path, id2)["file_bytes"], 2048)

            self.assertTrue(
                update_cams_cycle_status(db_path, id2, status="corrupt", error_message="Checksum mismatch")
            )
            self.assertEqual(get_latest_ready_cycle(db_path)["cycle_id"], id1)
            self.assertEqual(len(list_cams_cycles(db_path, status="corrupt")), 1)

    def test_upsert_rejects_absolute_file_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cams_test.db"
            init_cams_db(db_path)
            bad = _sample_record(file_path=str((Path(tmp) / "abs.nc").resolve()))
            with self.assertRaisesRegex(ValueError, "relative"):
                upsert_cams_cycle(db_path, bad)

    def test_ingestion_run_audit_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cams_test.db"
            init_cams_db(db_path)

            run_id = start_cams_ingestion_run(
                db_path,
                dataset_id=DEFAULT_CAMS_DATASET_ID,
                started_at_utc="2026-12-19T09:00:00Z",
                target_reference_time_utc="2026-12-18T12:00:00Z",
            )
            finish_cams_ingestion_run(
                db_path,
                run_id,
                completed_at_utc="2026-12-19T09:00:40Z",
                status="completed",
                ads_request_id="req-123",
                bytes_downloaded=971428,
                duration_seconds=39.91,
            )
            last = get_last_cams_ingestion_run(db_path)
            self.assertIsNotNone(last)
            self.assertEqual(last["run_id"], run_id)
            self.assertEqual(last["status"], "completed")
            self.assertEqual(last["ads_request_id"], "req-123")
            self.assertEqual(last["bytes_downloaded"], 971428)

    def test_timestamp_normalization_and_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cams_test.db"
            init_cams_db(db_path)

            # Non-UTC offset (+05:30) normalizes to canonical UTC 'Z'
            rec = _sample_record(
                ref_time="2026-12-18T05:30:00+05:30",
                file_path="offset.nc",
            )
            cycle_id = upsert_cams_cycle(db_path, rec)
            loaded = get_cams_cycle_by_id(db_path, cycle_id)
            self.assertEqual(loaded["forecast_reference_time_utc"], "2026-12-18T00:00:00Z")

            # Naive and malformed timestamps rejected
            for bad_ts in ["2026-12-18T00:00:00", "not-a-timestamp", "", "   "]:
                with self.subTest(bad_ts=bad_ts):
                    with self.assertRaises(ValueError):
                        upsert_cams_cycle(
                            db_path,
                            _sample_record(ref_time=bad_ts, file_path="bad.nc"),
                        )
                    with self.assertRaises(ValueError):
                        start_cams_ingestion_run(
                            db_path,
                            dataset_id=DEFAULT_CAMS_DATASET_ID,
                            started_at_utc=bad_ts,
                        )

    def test_default_status_is_pending_until_promoted_ready(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cams_test.db"
            init_cams_db(db_path)

            pending_record = CamsCycleRecord(
                dataset_id=DEFAULT_CAMS_DATASET_ID,
                forecast_reference_time_utc="2026-12-18T00:00:00Z",
                lead_hours_min=0,
                lead_hours_max=0,
                lead_step_hours=1,
                available_lead_hours=(0,),
                valid_time_min_utc="2026-12-18T00:00:00Z",
                valid_time_max_utc="2026-12-18T00:00:00Z",
                file_path="pending.nc",
                file_bytes=100,
                file_sha256="c" * 64,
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
                total_cells=405900,
                missing_cells=0,
                retrieved_at_utc="2026-12-19T09:47:06Z",
            )
            self.assertEqual(pending_record.status, "pending")
            cycle_id = upsert_cams_cycle(db_path, pending_record)
            self.assertIsNone(get_latest_ready_cycle(db_path))

            update_cams_cycle_status(db_path, cycle_id, status="ready")
            self.assertEqual(get_latest_ready_cycle(db_path)["cycle_id"], cycle_id)

    def test_database_integrity_constraints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cams_test.db"
            init_cams_db(db_path)

            invalid_cases = [
                ("short_sha", CamsCycleRecord(**{**_sample_record().__dict__, "file_sha256": "abc123", "file_path": "f1.nc"})),
                ("non_hex_sha", CamsCycleRecord(**{**_sample_record().__dict__, "file_sha256": "z" * 64, "file_path": "f2.nc"})),
                ("missing_gt_total", CamsCycleRecord(**{**_sample_record().__dict__, "total_cells": 10, "missing_cells": 11, "file_path": "f3.nc"})),
                ("inverted_valid_times", CamsCycleRecord(**{**_sample_record().__dict__, "valid_time_min_utc": "2026-12-19T00:00:00Z", "valid_time_max_utc": "2026-12-18T00:00:00Z", "file_path": "f4.nc"})),
                ("inverted_min_max_ug", CamsCycleRecord(**{**_sample_record().__dict__, "min_ug_m3": 50.0, "max_ug_m3": 10.0, "file_path": "f5.nc"})),
                ("zero_bytes", CamsCycleRecord(**{**_sample_record().__dict__, "file_bytes": 0, "file_path": "f6.nc"})),
                ("bad_lat_bounds", CamsCycleRecord(**{**_sample_record().__dict__, "lat_min": -95.0, "lat_max": 90.0, "file_path": "f7.nc"})),
            ]
            for label, bad_record in invalid_cases:
                with self.subTest(case=label):
                    with self.assertRaises(sqlite3.IntegrityError):
                        upsert_cams_cycle(db_path, bad_record)


class CamsStorageManagerTests(unittest.TestCase):
    def test_deterministic_filename_generation(self) -> None:
        name_a = build_cams_filename("2026-12-18T00:00:00Z", 0, 24, lead_step_hours=1)
        name_b = build_cams_filename("2026-12-18T00:00:00+00:00", 0, 24, lead_step_hours=1)
        self.assertEqual(name_a, "cams_global_20261218_00Z_lt000_024_s1.nc")
        self.assertEqual(name_a, name_b)

        name_step3 = build_cams_filename("2026-12-18T12:00:00Z", 0, 24, lead_step_hours=3)
        self.assertEqual(name_step3, "cams_global_20261218_12Z_lt000_024_s3.nc")
        self.assertNotEqual(name_step3, name_a)

        with self.assertRaises(ValueError):
            build_cams_filename("2026-12-18T00:00:00", 0, 24)
        with self.assertRaises(ValueError):
            build_cams_filename("2026-12-18T00:00:00Z", 10, 5)
        with self.assertRaises(ValueError):
            build_cams_filename("2026-12-18T00:00:00Z", 0, 24, dataset_prefix="../evil")

    def test_atomic_write_immutability_and_sha256_verification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            storage = CamsStorageManager(Path(tmp) / "cams_store")
            payload = b"CDF\x01synthetic-netcdf-payload-bytes"
            expected_sha = hashlib.sha256(payload).hexdigest()
            filename = build_cams_filename("2026-12-18T00:00:00Z", 0, 0)

            info = storage.write_bytes_atomic(filename, payload)
            self.assertEqual(info.relative_path, filename)
            self.assertEqual(info.file_bytes, len(payload))
            self.assertEqual(info.file_sha256, expected_sha)
            self.assertEqual((storage.base_dir / filename).read_bytes(), payload)
            self.assertEqual(list(storage.base_dir.glob(".cams_tmp_*")), [])

            with self.assertRaises(CamsFileExistsError):
                storage.write_bytes_atomic(filename, b"different-data")
            self.assertEqual((storage.base_dir / filename).read_bytes(), payload)

            verified = storage.verify_file(
                filename,
                expected_sha256=expected_sha,
                expected_bytes=len(payload),
            )
            self.assertEqual(verified, info)

    def test_store_file_atomic_preserves_raw_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "incoming" / "data_sfc.nc"
            src.parent.mkdir(parents=True)
            raw = b"\x89HDF\r\n\x1a\nraw-immutable-content"
            src.write_bytes(raw)

            storage = CamsStorageManager(Path(tmp) / "cams_store")
            filename = build_cams_filename("2026-12-18T12:00:00Z", 0, 24)
            info = storage.store_file_atomic(src, filename)

            self.assertEqual(info.file_bytes, len(raw))
            self.assertEqual(info.file_sha256, compute_sha256(src))
            self.assertEqual((storage.base_dir / filename).read_bytes(), raw)

    def test_verify_detects_missing_and_corrupted_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            storage = CamsStorageManager(Path(tmp) / "cams_store")
            storage.ensure_base_dir()

            with self.assertRaisesRegex(CamsIntegrityError, "missing"):
                storage.verify_file("does_not_exist.nc", expected_sha256="0" * 64)

            filename = "sample.nc"
            info = storage.write_bytes_atomic(filename, b"original-bytes")

            (storage.base_dir / filename).write_bytes(b"corrupted-byte")
            with self.assertRaisesRegex(CamsIntegrityError, "SHA-256 mismatch"):
                storage.verify_file(filename, expected_sha256=info.file_sha256)

            (storage.base_dir / filename).write_bytes(b"short")
            with self.assertRaisesRegex(CamsIntegrityError, "File size mismatch"):
                storage.verify_file(
                    filename,
                    expected_sha256=info.file_sha256,
                    expected_bytes=info.file_bytes,
                )

    def test_path_traversal_and_unsafe_paths_rejected(self) -> None:
        bad_paths = [
            "",
            "   ",
            "../outside.nc",
            "sub/../../outside.nc",
            "/etc/passwd",
            "C:\\Windows\\System32\\evil.nc",
            "cams\x00.nc",
            ".",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            storage = CamsStorageManager(Path(tmp) / "cams_store")
            for bad_path in bad_paths:
                with self.subTest(bad_path=bad_path):
                    with self.assertRaises(UnsafeCamsPathError):
                        storage.resolve_safe_path(bad_path)
                    with self.assertRaises(UnsafeCamsPathError):
                        storage.write_bytes_atomic(bad_path, b"data")

    def test_temp_file_cleaned_up_when_atomic_replace_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            storage = CamsStorageManager(Path(tmp) / "cams_store")
            filename = "fail_replace.nc"
            with patch("app.services.cams_storage.os.replace", side_effect=OSError("simulated replace error")):
                with self.assertRaises(OSError):
                    storage.write_bytes_atomic(filename, b"payload-should-not-persist")

            self.assertFalse((storage.base_dir / filename).exists())
            self.assertEqual(list(storage.base_dir.glob(".cams_tmp_*")), [])

    def test_store_file_missing_source_collision_and_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            storage = CamsStorageManager(Path(tmp) / "cams_store")
            missing_src = Path(tmp) / "missing.nc"
            with self.assertRaisesRegex(CamsIntegrityError, "does not exist"):
                storage.store_file_atomic(missing_src, "target.nc")

            src_v1 = Path(tmp) / "v1.nc"
            src_v1.write_bytes(b"version-one")
            src_v2 = Path(tmp) / "v2.nc"
            src_v2.write_bytes(b"version-two-updated")

            info_v1 = storage.store_file_atomic(src_v1, "cycle.nc")
            with self.assertRaises(CamsFileExistsError):
                storage.store_file_atomic(src_v2, "cycle.nc", overwrite=False)
            self.assertEqual((storage.base_dir / "cycle.nc").read_bytes(), b"version-one")

            info_v2 = storage.store_file_atomic(src_v2, "cycle.nc", overwrite=True)
            self.assertNotEqual(info_v1.file_sha256, info_v2.file_sha256)
            self.assertEqual((storage.base_dir / "cycle.nc").read_bytes(), b"version-two-updated")
            self.assertEqual(list(storage.base_dir.glob(".cams_tmp_*")), [])

    def test_symlink_escape_rejected_when_supported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp) / "outside_secret.txt"
            outside.write_bytes(b"outside")
            storage = CamsStorageManager(Path(tmp) / "cams_store")
            storage.ensure_base_dir()
            link_path = storage.base_dir / "escape.nc"
            try:
                os.symlink(outside, link_path)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"OS does not allow creating symlinks in this environment: {exc}")

            with self.assertRaises(UnsafeCamsPathError):
                storage.resolve_safe_path("escape.nc")


if __name__ == "__main__":
    unittest.main()
