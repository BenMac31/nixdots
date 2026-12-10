#!/usr/bin/env python3
"""Unit tests for timed After KPI overrides in kpi_gate.py and telem.py."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import kpi_gate  # noqa: E402
import telem  # noqa: E402


class TestKpiGateTimedOverrides(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "triage.sqlite"
        # Fixed reference time: Thu 2026-12-10 13:30:00 PT = 21:30:00Z
        self.now = datetime(2026, 12, 10, 21, 30, 0, tzinfo=timezone.utc)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_parse_durations(self) -> None:
        cases = [
            ("30m", 1800, "30m"),
            ("1h", 3600, "1h"),
            ("1 hour", 3600, "1h"),
            ("an hour", 3600, "1h"),
            ("1h30m", 5400, "1h 30m"),
            ("1.5h", 5400, "1h 30m"),
            ("2 hours", 7200, "2h"),
            ("1d", 86400, "1d"),
            ("day", 86400, "1d"),
            ("3 days", 3 * 86400, "3d"),
            ("1w", 7 * 86400, "1w"),
            ("week", 7 * 86400, "1w"),
        ]
        for spec, expected_sec, expected_label in cases:
            res = kpi_gate.parse_override_duration(spec, now_utc=self.now)
            self.assertEqual(res["mode"], "timed", msg=spec)
            self.assertEqual(res["label"], expected_label, msg=spec)
            self.assertEqual(
                int((res["expires_dt"] - self.now).total_seconds()),
                expected_sec,
                msg=spec,
            )

    def test_parse_calendar_and_clock_boundaries(self) -> None:
        today = kpi_gate.parse_override_duration("today", now_utc=self.now)
        self.assertEqual(today["mode"], "today")
        self.assertEqual(today["expires_dt"].astimezone(kpi_gate.PT_TZ).hour, 0)
        self.assertEqual(today["expires_dt"].astimezone(kpi_gate.PT_TZ).day, 11)

        eow = kpi_gate.parse_override_duration("this-week", now_utc=self.now)
        self.assertEqual(eow["expires_dt"].astimezone(kpi_gate.PT_TZ).weekday(), 0)  # Monday
        self.assertEqual(eow["expires_dt"].astimezone(kpi_gate.PT_TZ).hour, 0)

        five_pm = kpi_gate.parse_override_duration("until 5pm", now_utc=self.now)
        five_pt = five_pm["expires_dt"].astimezone(kpi_gate.PT_TZ)
        self.assertEqual((five_pt.day, five_pt.hour, five_pt.minute), (10, 17, 0))

        # Already passed today (1:30 PM PT > 9:00 AM PT) -> rolls to tomorrow 9:00 AM PT.
        nine_am = kpi_gate.parse_override_duration("until 9am", now_utc=self.now)
        nine_pt = nine_am["expires_dt"].astimezone(kpi_gate.PT_TZ)
        self.assertEqual((nine_pt.day, nine_pt.hour, nine_pt.minute), (11, 9, 0))

        forever = kpi_gate.parse_override_duration("forever", now_utc=self.now)
        self.assertEqual(forever["mode"], "indefinite")
        self.assertIsNone(forever["expires_dt"])

    def test_parse_numeric_and_invalid(self) -> None:
        res_m = kpi_gate.parse_override_duration(minutes=45, now_utc=self.now)
        self.assertEqual(int((res_m["expires_dt"] - self.now).total_seconds()), 2700)

        for bad in ("not-a-duration", "0m", "-1h", "5", "25:00", "2020-01-01T00:00:00Z"):
            with self.assertRaises(ValueError, msg=bad):
                kpi_gate.parse_override_duration(bad, now_utc=self.now)

    def test_timed_unlock_lifecycle_and_expiry(self) -> None:
        rec = kpi_gate.set_manual_unlock(
            "focus break",
            duration="1h",
            db_path=self.db_path,
            now_utc=self.now,
        )
        self.assertTrue(rec["active"])
        self.assertEqual(rec["label"], "1h")
        self.assertEqual(rec["expires_at_pt"], "2:30 PM PT")

        # Active 30 minutes later.
        mid = self.now + timedelta(minutes=30)
        got = kpi_gate.get_manual_unlock(db_path=self.db_path, now_utc=mid)
        self.assertIsNotNone(got)
        assert got is not None
        self.assertEqual(got["remaining_label"], "30m")

        # Expired 61 minutes later (auto-clears).
        after = self.now + timedelta(minutes=61)
        self.assertIsNone(kpi_gate.get_manual_unlock(db_path=self.db_path, now_utc=after))

    def test_indefinite_and_clear(self) -> None:
        rec = kpi_gate.set_manual_unlock(
            "vacation",
            duration="forever",
            db_path=self.db_path,
            now_utc=self.now,
        )
        self.assertEqual(rec["mode"], "indefinite")
        self.assertIsNone(rec["expires_at"])

        far_future = self.now + timedelta(days=30)
        got = kpi_gate.get_manual_unlock(db_path=self.db_path, now_utc=far_future)
        self.assertIsNotNone(got)
        assert got is not None
        self.assertEqual(got["remaining_label"], "manual")

        self.assertTrue(kpi_gate.clear_manual_unlock(db_path=self.db_path))
        self.assertIsNone(kpi_gate.get_manual_unlock(db_path=self.db_path, now_utc=self.now))

    def test_legacy_unlock_fallback(self) -> None:
        conn = kpi_gate.open_gate_db(self.db_path)
        try:
            conn.execute(
                "INSERT INTO kpi_gate_unlocks (date, reason, unlocked_at) VALUES (?, ?, ?)",
                ("2026-12-10", "legacy day unlock", "2026-12-10T20:00:00Z"),
            )
            conn.commit()
        finally:
            conn.close()

        got = kpi_gate.get_manual_unlock("2026-12-10", db_path=self.db_path, now_utc=self.now)
        self.assertIsNotNone(got)
        assert got is not None
        self.assertEqual(got["mode"], "today")
        self.assertEqual(got["reason"], "legacy day unlock")
        self.assertTrue(kpi_gate.clear_manual_unlock(db_path=self.db_path))
        self.assertIsNone(kpi_gate.get_manual_unlock("2026-12-10", db_path=self.db_path, now_utc=self.now))

    def test_cli_off_and_on(self) -> None:
        parser = telem.build_parser()
        with patch.object(telem, "DEFAULT_TRIAGE_DB", self.db_path):
            buf = io.StringIO()
            with patch("sys.stdout", buf):
                rc = telem.cmd_kpi(parser.parse_args(["kpi", "off", "2", "hours", "nixos", "tweak", "--json"]))
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["label"], "2h")
            self.assertEqual(payload["reason"], "nixos tweak")

            buf2 = io.StringIO()
            with patch("sys.stdout", buf2):
                rc2 = telem.cmd_kpi(parser.parse_args(["kpi", "on", "--json"]))
            self.assertEqual(rc2, 0)
            self.assertTrue(json.loads(buf2.getvalue())["cleared"])


if __name__ == "__main__":
    unittest.main()
