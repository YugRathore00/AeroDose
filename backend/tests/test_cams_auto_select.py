"""Deterministic tests for automatic CAMS forecast cycle selection (Milestone 7B.1).

Uses explicit mocked UTC datetimes — never depends on wall-clock time or ADS.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.cams_ingestion import select_latest_eligible_cycle
from scripts import ingest_cams


class AutoCycleSelectionTests(unittest.TestCase):
    def test_all_24_utc_hours_with_default_12h_delay(self) -> None:
        # On 2026-12-19 with 12h delay:
        #   hours 00..11 UTC -> cutoff is 2026-12-18 12..23 UTC -> 2026-12-18T12:00:00Z
        #   hours 12..23 UTC -> cutoff is 2026-12-19 00..11 UTC -> 2026-12-19T00:00:00Z
        for hour in range(24):
            now = datetime(2026, 12, 19, hour, 0, 0, tzinfo=timezone.utc)
            expected = (
                "2026-12-18T12:00:00Z"
                if hour < 12
                else "2026-12-19T00:00:00Z"
            )
            with self.subTest(hour=hour):
                selected = select_latest_eligible_cycle(now, publication_delay_hours=12)
                self.assertEqual(selected, expected)
                selected_dt = datetime.fromisoformat(selected.replace("Z", "+00:00"))
                self.assertLessEqual(selected_dt + timedelta(hours=12), now)

    def test_exact_second_boundaries_around_00z_and_12z(self) -> None:
        cases = [
            (datetime(2026, 12, 19, 11, 59, 59, tzinfo=timezone.utc), "2026-12-18T12:00:00Z"),
            (datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc), "2026-12-19T00:00:00Z"),
            (datetime(2026, 12, 19, 23, 59, 59, tzinfo=timezone.utc), "2026-12-19T00:00:00Z"),
            (datetime(2026, 12, 20, 0, 0, 0, tzinfo=timezone.utc), "2026-12-19T12:00:00Z"),
        ]
        for now, expected in cases:
            with self.subTest(now=now.isoformat()):
                self.assertEqual(
                    select_latest_eligible_cycle(now, publication_delay_hours=12),
                    expected,
                )

    def test_publication_delay_variations_and_non_utc_input(self) -> None:
        # 18:00 IST == 12:30 UTC
        now_ist = datetime(2026, 12, 19, 18, 0, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
        self.assertEqual(select_latest_eligible_cycle(now_ist, publication_delay_hours=12), "2026-12-19T00:00:00Z")
        self.assertEqual(select_latest_eligible_cycle(now_ist, publication_delay_hours=14), "2026-12-18T12:00:00Z")
        self.assertEqual(select_latest_eligible_cycle(now_ist, publication_delay_hours=0), "2026-12-19T12:00:00Z")

    def test_year_rollover_boundary(self) -> None:
        now = datetime(2027, 1, 1, 6, 30, 0, tzinfo=timezone.utc)
        self.assertEqual(
            select_latest_eligible_cycle(now, publication_delay_hours=12),
            "2026-12-31T12:00:00Z",
        )

    def test_no_eligible_cycle_returns_none_and_rejects_invalid_inputs(self) -> None:
        now = datetime(2026, 12, 19, 11, 30, 0, tzinfo=timezone.utc)
        # Latest eligible with 12h delay is 2026-12-18T12:00:00Z < min 2026-12-19T00:00:00Z
        self.assertIsNone(
            select_latest_eligible_cycle(
                now,
                publication_delay_hours=12,
                min_reference_time_utc="2026-12-19T00:00:00Z",
            )
        )
        with self.assertRaises(ValueError):
            select_latest_eligible_cycle(datetime(2026, 12, 19, 12, 0, 0))  # naive
        with self.assertRaises(ValueError):
            select_latest_eligible_cycle(now, publication_delay_hours=-1)


class IngestCliAutoLatestTests(unittest.TestCase):
    def test_explicit_reference_time_preserved(self) -> None:
        args = ingest_cams.parse_args(["--reference-time", "2026-12-18T00:00:00Z"])
        self.assertEqual(ingest_cams.resolve_target_reference_time(args), "2026-12-18T00:00:00Z")

    def test_auto_latest_and_reference_time_mutually_exclusive(self) -> None:
        args = ingest_cams.parse_args(
            ["--auto-latest", "--reference-time", "2026-12-18T00:00:00Z"]
        )
        with self.assertRaisesRegex(ValueError, "cannot be used together"):
            ingest_cams.resolve_target_reference_time(args)

    def test_cli_exits_without_ads_call_when_no_eligible_cycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_now = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc)
            with patch("scripts.ingest_cams.ingest_cams_cycle") as ingest_mock, patch(
                "scripts.ingest_cams.select_latest_eligible_cycle",
                return_value=None,
            ):
                rc = ingest_cams.main(
                    [
                        "--auto-latest",
                        "--min-reference-time",
                        "2026-12-19T00:00:00Z",
                        "--db-path",
                        str(Path(tmp) / "cams_meta.db"),
                        "--data-dir",
                        str(Path(tmp) / "cams"),
                    ]
                )
            self.assertEqual(rc, 2)
            ingest_mock.assert_not_called()
            _ = fake_now


if __name__ == "__main__":
    unittest.main()
