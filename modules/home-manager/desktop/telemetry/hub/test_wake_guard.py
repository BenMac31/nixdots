#!/usr/bin/env python3
"""Unit tests for telem-hub Wake Guard (laptop work watchdog)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sys
import tempfile
import unittest
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))

import appeal_judge
import venues
import wake_guard


PT = ZoneInfo("America/Los_Angeles")


def _ts(y: int, m: int, d: int, hh: int, mm: int) -> float:
    return datetime(y, m, d, hh, mm, tzinfo=PT).timestamp()


class TestWakeGuard(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "telem.sqlite"
        self.conn = venues.init_db(self.db_path)
        wake_guard.init_schema(self.conn)
        wake_guard.update_config(
            self.conn,
            {
                "enabled": True,
                "checkpoints_pt": ["09:00", "09:15", "09:30"],
                "min_work_minutes": 5.0,
                "min_keystrokes": 50,
                "wake_qr_code": "grail-wake:test1234",
                "require_qr_challenge": True,
                "no_snooze": True,
            },
        )

    def tearDown(self) -> None:
        self.conn.close()
        self._tmp.cleanup()

    def test_fires_escalating_checkpoints_and_auto_resolves_when_work_starts(self) -> None:
        raised: list[tuple[str, str, dict]] = []
        resolved: list[tuple[str, str]] = []

        def fake_raise(wid, title, subtitle, body, payload):
            raised.append((wid, title, payload))
            return True

        def fake_resolve(wid, reason):
            resolved.append((wid, reason))
            return True

        # Before 9:00 AM PT: nothing fires.
        r0 = wake_guard.evaluate_checkpoints(self.conn, _ts(2026, 12, 12, 8, 55), fake_raise, fake_resolve)
        self.assertEqual(r0["fired"], [])
        self.assertEqual(len(raised), 0)

        # At 9:01 AM PT with 0 desktop work: 09:00 checkpoint fires with QR + noSnooze.
        r1 = wake_guard.evaluate_checkpoints(self.conn, _ts(2026, 12, 12, 9, 1), fake_raise, fake_resolve)
        self.assertEqual(len(r1["fired"]), 1)
        self.assertEqual(raised[0][0], "win_alarm_wake-guard_20261212_0900")
        self.assertEqual(raised[0][2]["challengeKind"], "barcode")
        self.assertEqual(raised[0][2]["barcodeValue"], "grail-wake:test1234")
        self.assertTrue(raised[0][2]["noSnooze"])

        # Re-evaluating at 9:05 AM PT does NOT duplicate 09:00 alarm.
        r2 = wake_guard.evaluate_checkpoints(self.conn, _ts(2026, 12, 12, 9, 5), fake_raise, fake_resolve)
        self.assertEqual(r2["fired"], [])

        # Unlocked laptop with 0 keystrokes does NOT satisfy work target!
        wake_guard.record_heartbeat(
            self.conn,
            {"day_key": "2026-12-12", "active_work_min": 12.0, "keystrokes": 0},
            now_ts=_ts(2026, 12, 12, 9, 10),
            resolve_alarm_fn=fake_resolve,
        )
        self.assertEqual(len(resolved), 0)

        # At 9:16 AM PT still 0 keystrokes -> 09:15 escalates.
        r3 = wake_guard.evaluate_checkpoints(self.conn, _ts(2026, 12, 12, 9, 16), fake_raise, fake_resolve)
        self.assertEqual(len(r3["fired"]), 1)
        self.assertEqual(raised[1][0], "win_alarm_wake-guard_20261212_0915")

        # Real work starts (6.2m active + 140 keystrokes) -> auto-resolves BOTH open watchdog alarms!
        hb_res = wake_guard.record_heartbeat(
            self.conn,
            {"day_key": "2026-12-12", "active_work_min": 6.2, "keystrokes": 140},
            now_ts=_ts(2026, 12, 12, 9, 22),
            resolve_alarm_fn=fake_resolve,
        )
        self.assertTrue(hb_res["work_met"])
        self.assertEqual(len(resolved), 2)

        # At 9:31 AM PT: work is met, so 09:30 does NOT fire.
        r4 = wake_guard.evaluate_checkpoints(self.conn, _ts(2026, 12, 12, 9, 31), fake_raise, fake_resolve)
        self.assertEqual(r4["action"], "work_met")
        self.assertEqual(len(raised), 2)

    def test_skips_afternoon_window_and_skip_dates(self) -> None:
        raised = []
        # At 3:05 PM PT, 09:00-09:30 checkpoints are >120m old, so nothing fires retroactively.
        r = wake_guard.evaluate_checkpoints(
            self.conn,
            _ts(2026, 12, 12, 15, 5),
            lambda *a: raised.append(a) or True,
            lambda *a: True,
        )
        self.assertEqual(r["fired"], [])
        self.assertEqual(len(raised), 0)

        # Explicit skip_dates skips morning checkpoints.
        wake_guard.update_config(self.conn, {"add_skip_date": "2026-12-13"})
        r_skip = wake_guard.evaluate_checkpoints(
            self.conn,
            _ts(2026, 12, 13, 9, 5),
            lambda *a: raised.append(a) or True,
            lambda *a: True,
        )
        self.assertEqual(r_skip["action"], "skipped_date")
        self.assertEqual(len(raised), 0)

    def test_appeal_judge_clamps_hard_meetings_and_replans_day(self) -> None:
        created_events: list[dict] = []
        deleted_paths: list[str] = []

        class FakeComms(wake_guard.CommsHubAlarmClient):
            def _call(self, method, path, body=None):
                if method == "GET" and path.startswith("/api/v1/calendar/events"):
                    return 200, {
                        "events": [
                            {
                                "id": "old_plan_1",
                                "title": "[Auto-Plan] Morning Cold Emails",
                                "startAt": "2026-12-12T08:45:00-08:00",
                                "endAt": "2026-12-12T09:45:00-08:00",
                            },
                            {
                                "id": "hard_1",
                                "title": "Customer Call: Fortuna",
                                "startAt": "2026-12-12T10:30:00-08:00",
                                "endAt": "2026-12-12T11:00:00-08:00",
                                "attendees": [{"email": "ben@fortuna.com"}],
                            },
                        ]
                    }
                if method == "GET" and path == "/api/v1/checkin/state":
                    return 200, {"people": {"ben": {"items": [{"id": "cold-outreach", "short": "Cold Emails", "value": 0, "target": 26}]}}}
                if method == "DELETE":
                    deleted_paths.append(path)
                    return 200, {"ok": True}
                if method == "POST" and path == "/api/v1/calendar/events":
                    created_events.append(body)
                    return 201, {"id": f"new_{len(created_events)}"}
                return 200, {"ok": True}

        # At 8:30 AM PT, user asks for +150m (would wake at 11:00 AM, AFTER 10:30 AM hard meeting).
        # Even if LLM approves +150m, deterministic safety clamp caps wake at 10:00 AM PT (30m buffer before 10:30)!
        res = appeal_judge.process_appeal(
            self.conn,
            FakeComms(),
            {"reason": "Poker till 2am", "requested_minutes": 150},
            now_ts=_ts(2026, 12, 12, 8, 30),
            judge_fn=lambda ctx, r, m: {
                "decision": "approve",
                "granted_minutes": 150,
                "verdict_reason": "Approved recovery sleep.",
                "new_meds_pt": "10:30",
                "new_wake_pt": "11:00",
                "plan_blocks": [
                    {"start_pt": "11:15", "end_pt": "12:15", "title": "Cold Emails Sprint", "description": "Hit 26 emails"},
                ],
                "model": "test",
            },
        )
        self.assertEqual(res["decision"], "approve")
        self.assertEqual(res["new_wake_pt"], "10:00")
        self.assertEqual(res["new_meds_pt"], "09:30")
        self.assertEqual(res["new_checkpoints_pt"], ["10:30", "10:45", "11:00"])
        self.assertEqual(deleted_paths, ["/api/v1/calendar/events/old_plan_1"])
        self.assertEqual(len(created_events), 1)
        self.assertTrue(created_events[0]["title"].startswith("[Auto-Plan]"))

        # Confirm day override updated today's effective checkpoints while leaving base config untouched.
        eff = wake_guard.effective_checkpoints_for_day(self.conn, wake_guard.get_config(self.conn), "2026-12-12")
        self.assertEqual(eff, ["10:30", "10:45", "11:00"])
        eff_tomorrow = wake_guard.effective_checkpoints_for_day(self.conn, wake_guard.get_config(self.conn), "2026-12-13")
        self.assertEqual(eff_tomorrow, ["09:00", "09:15", "09:30"])


if __name__ == "__main__":
    unittest.main()
