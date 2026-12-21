"""Deterministic tests for explicit ADS env auth and CAMS retention pruning (Milestone 7C.1).

Zero network calls, zero real credentials, zero changes to production files.
"""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.cams_db import (
    CamsCycleRecord,
    DEFAULT_CAMS_ATTRIBUTION,
    DEFAULT_CAMS_DATASET_ID,
    DEFAULT_CAMS_LICENCE,
    get_cams_cycle_by_id,
    init_cams_db,
    upsert_cams_cycle,
)
from app.services.cams_ingestion import (
    CamsIngestionLock,
    CamsLockError,
    DEFAULT_ADS_API_URL,
    LOCK_FILENAME,
    NetcdfInspection,
    _build_cdsapi_client,
    ingest_cams_cycle,
)
from app.services.cams_retention import prune_expired_cams_cycles
from app.services.cams_storage import CamsStorageManager
import zipfile


def _seed_cycle(
    db_path: Path,
    data_dir: Path,
    *,
    ref_time: str,
    file_name: str,
    status: str = "ready",
    write_file: bool = True,
    payload: bytes = b"synthetic-nc-data",
) -> int:
    init_cams_db(db_path)
    storage = CamsStorageManager(data_dir)
    if write_file:
        info = storage.write_bytes_atomic(file_name, payload, overwrite=True)
        size, sha = info.file_bytes, info.file_sha256
    else:
        size, sha = len(payload), "a" * 64

    rec = CamsCycleRecord(
        dataset_id=DEFAULT_CAMS_DATASET_ID,
        forecast_reference_time_utc=ref_time,
        lead_hours_min=0,
        lead_hours_max=24,
        lead_step_hours=1,
        available_lead_hours=tuple(range(25)),
        valid_time_min_utc=ref_time,
        valid_time_max_utc=ref_time,
        file_path=file_name,
        file_bytes=size,
        file_sha256=sha,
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
        retrieved_at_utc="2026-12-19T00:00:00Z",
        status=status,
    )
    return upsert_cams_cycle(db_path, rec)


class ExplicitAdsAuthTests(unittest.TestCase):
    def test_uses_explicit_env_url_and_key_with_debug_false(self) -> None:
        fake_cdsapi = types.SimpleNamespace(Client=MagicMock())
        with patch.dict(
            os.environ,
            {"CDSAPI_URL": "https://example.ads/api", "CDSAPI_KEY": "uid:secret"},
            clear=True,
        ):
            _build_cdsapi_client(fake_cdsapi)
        fake_cdsapi.Client.assert_called_once_with(
            url="https://example.ads/api",
            key="uid:secret",
            debug=False,
        )

    def test_uses_default_ads_url_when_only_key_env_set(self) -> None:
        fake_cdsapi = types.SimpleNamespace(Client=MagicMock())
        with patch.dict(os.environ, {"ADS_API_KEY": "uid:secret"}, clear=True):
            _build_cdsapi_client(fake_cdsapi)
        fake_cdsapi.Client.assert_called_once_with(
            url=DEFAULT_ADS_API_URL,
            key="uid:secret",
            debug=False,
        )

    def test_falls_back_to_cdsapirc_when_no_env_key(self) -> None:
        fake_cdsapi = types.SimpleNamespace(Client=MagicMock())
        with patch.dict(os.environ, {}, clear=True):
            _build_cdsapi_client(fake_cdsapi)
        fake_cdsapi.Client.assert_called_once_with(debug=False)


class CamsRetentionTests(unittest.TestCase):
    def test_disabled_retention_does_not_delete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cams_meta.db"
            data_dir = Path(tmp) / "cams"
            cid = _seed_cycle(db_path, data_dir, ref_time="2026-01-01T00:00:00Z", file_name="old.nc")

            rep_zero = prune_expired_cams_cycles(db_path, data_dir, retention_days=0)
            rep_none = prune_expired_cams_cycles(db_path, data_dir, retention_days=None)
            self.assertEqual(rep_zero.status, "disabled")
            self.assertEqual(rep_none.status, "disabled")
            self.assertTrue((data_dir / "old.nc").exists())
            self.assertEqual(get_cams_cycle_by_id(db_path, cid)["status"], "ready")

    def test_keeps_newest_ready_recent_pending_and_unrelated_prunes_expired(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cams_meta.db"
            data_dir = Path(tmp) / "cams"
            now = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)

            # Newest ready (even if old -> 10 days old) MUST be kept
            id_newest = _seed_cycle(db_path, data_dir, ref_time="2026-12-10T00:00:00Z", file_name="newest.nc")
            # Expired older ready (12 days old) -> PRUNED
            id_expired = _seed_cycle(db_path, data_dir, ref_time="2026-12-08T00:00:00Z", file_name="expired.nc", payload=b"x" * 200)
            # Pending old cycle -> NEVER pruned
            id_pending = _seed_cycle(db_path, data_dir, ref_time="2026-12-01T00:00:00Z", file_name="pending.nc", status="pending")
            # Unrelated file -> NEVER pruned
            unrelated = data_dir / "keep_me.txt"
            unrelated.write_bytes(b"unrelated")

            report = prune_expired_cams_cycles(db_path, data_dir, retention_days=7, now_utc=now)
            self.assertEqual(report.status, "completed")
            self.assertEqual(report.cycles_kept, 1)
            self.assertEqual(report.cycles_pruned, 1)
            self.assertEqual(report.bytes_freed, 200)
            self.assertEqual(report.errors, ())

            self.assertTrue((data_dir / "newest.nc").exists())
            self.assertEqual(get_cams_cycle_by_id(db_path, id_newest)["status"], "ready")
            self.assertFalse((data_dir / "expired.nc").exists())
            self.assertEqual(get_cams_cycle_by_id(db_path, id_expired)["status"], "pruned")
            self.assertTrue((data_dir / "pending.nc").exists())
            self.assertEqual(get_cams_cycle_by_id(db_path, id_pending)["status"], "pending")
            self.assertTrue(unrelated.exists())

    def test_keeps_recent_cycles_within_retention_window(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cams_meta.db"
            data_dir = Path(tmp) / "cams"
            now = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
            _seed_cycle(db_path, data_dir, ref_time="2026-12-19T12:00:00Z", file_name="c1.nc")
            _seed_cycle(db_path, data_dir, ref_time="2026-12-15T00:00:00Z", file_name="c2.nc")

            report = prune_expired_cams_cycles(db_path, data_dir, retention_days=7, now_utc=now)
            self.assertEqual(report.cycles_kept, 2)
            self.assertEqual(report.cycles_pruned, 0)
            self.assertTrue((data_dir / "c1.nc").exists())
            self.assertTrue((data_dir / "c2.nc").exists())

    def test_handles_missing_file_safely(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cams_meta.db"
            data_dir = Path(tmp) / "cams"
            now = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
            _seed_cycle(db_path, data_dir, ref_time="2026-12-19T00:00:00Z", file_name="new.nc")
            id_missing = _seed_cycle(
                db_path,
                data_dir,
                ref_time="2026-12-01T00:00:00Z",
                file_name="gone.nc",
                write_file=False,
            )

            report = prune_expired_cams_cycles(db_path, data_dir, retention_days=7, now_utc=now)
            self.assertEqual(report.cycles_pruned, 1)
            self.assertEqual(report.missing_files, ("gone.nc",))
            self.assertEqual(get_cams_cycle_by_id(db_path, id_missing)["status"], "pruned")

    def test_db_failure_keeps_file_and_fs_error_keeps_metadata_pruned(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cams_meta.db"
            data_dir = Path(tmp) / "cams"
            now = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
            _seed_cycle(db_path, data_dir, ref_time="2026-12-19T00:00:00Z", file_name="new.nc")
            id_old = _seed_cycle(db_path, data_dir, ref_time="2026-12-01T00:00:00Z", file_name="old.nc")

            with patch(
                "app.services.cams_retention.update_cams_cycle_status",
                side_effect=RuntimeError("db down"),
            ):
                rep_db = prune_expired_cams_cycles(db_path, data_dir, retention_days=7, now_utc=now)
            self.assertEqual(rep_db.cycles_pruned, 0)
            self.assertEqual(len(rep_db.errors), 1)
            self.assertTrue((data_dir / "old.nc").exists())

            orig_unlink = Path.unlink

            def fail_old_only(self_path: Path, missing_ok: bool = False) -> None:
                if self_path.name == "old.nc":
                    raise OSError("permission denied")
                orig_unlink(self_path, missing_ok=missing_ok)

            with patch.object(Path, "unlink", autospec=True, side_effect=fail_old_only):
                rep_fs = prune_expired_cams_cycles(db_path, data_dir, retention_days=7, now_utc=now)
            self.assertEqual(len(rep_fs.errors), 1)
            self.assertEqual(get_cams_cycle_by_id(db_path, id_old)["status"], "pruned")

    def test_lock_contention_raises_without_deleting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cams_meta.db"
            data_dir = Path(tmp) / "cams"
            now = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
            _seed_cycle(db_path, data_dir, ref_time="2026-12-19T00:00:00Z", file_name="new.nc")
            id_old = _seed_cycle(db_path, data_dir, ref_time="2026-12-01T00:00:00Z", file_name="old.nc")

            with CamsIngestionLock(data_dir / LOCK_FILENAME):
                with self.assertRaises(CamsLockError):
                    prune_expired_cams_cycles(db_path, data_dir, retention_days=7, now_utc=now)
            self.assertTrue((data_dir / "old.nc").exists())
            self.assertEqual(get_cams_cycle_by_id(db_path, id_old)["status"], "ready")


def _make_mock_inspection(ref_time: str = "2026-12-19T00:00:00Z") -> NetcdfInspection:
    return NetcdfInspection(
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
        forecast_reference_time_utc=ref_time,
        available_lead_hours=tuple(range(25)),
        valid_time_min_utc=ref_time,
        valid_time_max_utc="2026-12-20T00:00:00Z",
        total_cells=451 * 900 * 25,
        missing_cells=0,
        negative_cells=0,
        non_finite_cells=0,
        min_ug_m3=0.1,
        max_ug_m3=120.0,
        mean_ug_m3=10.0,
        median_ug_m3=7.0,
    )


def _mock_downloader(dataset_id: str, request: dict, dest_zip: Path) -> str:
    with zipfile.ZipFile(dest_zip, "w") as zf:
        zf.writestr("data_sfc.nc", b"synthetic-new-cycle-nc")
    return "req-ret-int"


class RetentionIngestionIntegrationTests(unittest.TestCase):
    def test_successful_ingestion_prunes_expired_without_deadlock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cams_meta.db"
            data_dir = Path(tmp) / "cams"
            now = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)

            id_expired = _seed_cycle(db_path, data_dir, ref_time="2026-12-08T00:00:00Z", file_name="expired.nc")
            id_pending = _seed_cycle(db_path, data_dir, ref_time="2026-12-01T00:00:00Z", file_name="pending.nc", status="pending")
            unrelated = data_dir / "keep.txt"
            unrelated.write_bytes(b"keep")

            result = ingest_cams_cycle(
                forecast_reference_time_utc="2026-12-19T00:00:00Z",
                db_path=db_path,
                data_dir=data_dir,
                retention_days=7,
                retention_now_utc=now,
                downloader=_mock_downloader,
                inspector=lambda _: _make_mock_inspection("2026-12-19T00:00:00Z"),
                credential_checker=lambda: "env_var",
            )
            self.assertEqual(result.status, "completed")
            self.assertEqual(result.retention_report["cycles_pruned"], 1)
            self.assertFalse((data_dir / LOCK_FILENAME).exists())
            self.assertFalse((data_dir / "expired.nc").exists())
            self.assertEqual(get_cams_cycle_by_id(db_path, id_expired)["status"], "pruned")
            self.assertTrue((data_dir / "pending.nc").exists())
            self.assertEqual(get_cams_cycle_by_id(db_path, id_pending)["status"], "pending")
            self.assertTrue(unrelated.exists())
            self.assertEqual(get_cams_cycle_by_id(db_path, result.cycle_id)["status"], "ready")

    def test_idempotent_skip_also_triggers_retention(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cams_meta.db"
            data_dir = Path(tmp) / "cams"
            now = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)

            id_expired = _seed_cycle(db_path, data_dir, ref_time="2026-12-08T00:00:00Z", file_name="expired.nc")
            _seed_cycle(
                db_path,
                data_dir,
                ref_time="2026-12-19T00:00:00Z",
                file_name="cams_global_20261219_00Z_lt000_024_s1.nc",
            )

            result = ingest_cams_cycle(
                forecast_reference_time_utc="2026-12-19T00:00:00Z",
                db_path=db_path,
                data_dir=data_dir,
                retention_days=7,
                retention_now_utc=now,
                downloader=lambda *a: self.fail("Downloader must not be called on duplicate cycle"),
                inspector=lambda _: _make_mock_inspection("2026-12-19T00:00:00Z"),
                credential_checker=lambda: "env_var",
            )
            self.assertEqual(result.status, "skipped")
            self.assertEqual(result.retention_report["cycles_pruned"], 1)
            self.assertFalse((data_dir / "expired.nc").exists())
            self.assertEqual(get_cams_cycle_by_id(db_path, id_expired)["status"], "pruned")

    def test_failed_ingestion_never_prunes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cams_meta.db"
            data_dir = Path(tmp) / "cams"
            now = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)

            _seed_cycle(db_path, data_dir, ref_time="2026-12-18T00:00:00Z", file_name="latest.nc")
            id_expired = _seed_cycle(db_path, data_dir, ref_time="2026-12-08T00:00:00Z", file_name="expired.nc")

            def failing_dl(*args, **kwargs):
                raise RuntimeError("ADS outage")

            with self.assertRaises(RuntimeError):
                ingest_cams_cycle(
                    forecast_reference_time_utc="2026-12-19T00:00:00Z",
                    db_path=db_path,
                    data_dir=data_dir,
                    retention_days=7,
                    retention_now_utc=now,
                    downloader=failing_dl,
                    inspector=lambda _: _make_mock_inspection("2026-12-19T00:00:00Z"),
                    credential_checker=lambda: "env_var",
                )
            self.assertTrue((data_dir / "expired.nc").exists())
            self.assertEqual(get_cams_cycle_by_id(db_path, id_expired)["status"], "ready")

    def test_retention_error_does_not_fail_successful_ingestion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cams_meta.db"
            data_dir = Path(tmp) / "cams"
            now = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)

            with patch(
                "app.services.cams_retention.prune_expired_cams_cycles",
                side_effect=RuntimeError("unexpected retention error"),
            ):
                result = ingest_cams_cycle(
                    forecast_reference_time_utc="2026-12-19T00:00:00Z",
                    db_path=db_path,
                    data_dir=data_dir,
                    retention_days=7,
                    retention_now_utc=now,
                    downloader=_mock_downloader,
                    inspector=lambda _: _make_mock_inspection("2026-12-19T00:00:00Z"),
                    credential_checker=lambda: "env_var",
                )
            self.assertEqual(result.status, "completed")
            self.assertEqual(result.retention_report["status"], "failed")
            self.assertTrue(any("retention" in w.lower() for w in result.warnings))
            self.assertEqual(get_cams_cycle_by_id(db_path, result.cycle_id)["status"], "ready")


if __name__ == "__main__":
    unittest.main()
