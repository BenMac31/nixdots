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

    def test_appeal_agent_flow_and_no_raw_cliproxy_http(self) -> None:
        # Guardrail: appeal_judge.py must NEVER call cliproxy as a raw REST API.
        src = (Path(__file__).resolve().parent / "appeal_judge.py").read_text(encoding="utf-8")
        self.assertNotIn("/chat/completions", src)
        self.assertNotIn("urllib.request", src)

        import argparse
        import json
        from unittest import mock
        import wake_agent_cli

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
                if method == "DELETE":
                    deleted_paths.append(path)
                    return 200, {"ok": True}
                if method == "POST" and path == "/api/v1/calendar/events":
                    created_events.append(body)
                    return 201, {"event": {"id": f"new_{len(created_events)}"}}
                return 200, {"ok": True}

        fixed_now = _ts(2026, 12, 12, 8, 30)

        def fake_official_agent(appeal_id, day_key, now_pt_str, reason, requested_minutes, db_str):
            with mock.patch.object(wake_guard, "CommsHubAlarmClient", FakeComms), mock.patch.object(
                wake_agent_cli.time, "time", return_value=fixed_now
            ):
                plan_res = wake_agent_cli.cmd_replace_auto_plan(
                    argparse.Namespace(
                        db=db_str,
                        day=day_key,
                        blocks_json=json.dumps(
                            [
                                {
                                    "start_pt": "11:15",
                                    "end_pt": "12:15",
                                    "title": "Cold Emails Sprint",
                                    "description": "Hit 26 emails",
                                }
                            ]
                        ),
                    )
                )
                wake_agent_cli.cmd_submit_verdict(
                    argparse.Namespace(
                        db=db_str,
                        appeal_id=appeal_id,
                        decision="approve",
                        reason="Poker till 2 AM and morning is open before Fortuna at 10:30 AM PT. Wake at 09:50 PT.",
                        wake_pt="09:50",
                        meds_pt="09:20",
                        checkpoints_pt="10:15,10:30,10:45",
                        plan_blocks_json=json.dumps(plan_res["created"]),
                    )
                )
            return {"harness": "claude-code", "model": "claude-sonnet-5-5", "returncode": 0, "stdout": "{}"}

        res = appeal_judge.submit_appeal(
            self.db_path,
            {"reason": "Poker till 2am", "requested_minutes": 90, "wait_seconds": 5},
            now_ts=fixed_now,
            agent_runner=fake_official_agent,
        )
        self.assertEqual(res["status"], "completed")
        self.assertEqual(res["decision"], "approve")
        self.assertEqual(res["harness"], "claude-code")
        self.assertEqual(res["new_wake_pt"], "09:50")
        self.assertEqual(res["new_meds_pt"], "09:20")
        self.assertEqual(res["new_checkpoints_pt"], ["10:15", "10:30", "10:45"])
        self.assertEqual(deleted_paths, ["/api/v1/calendar/events/old_plan_1"])
        self.assertEqual(len(created_events), 1)
        self.assertTrue(created_events[0]["title"].startswith("[Auto-Plan]"))

        # Confirm today-only override updated today while tomorrow stays default.
        eff = wake_guard.effective_checkpoints_for_day(self.conn, wake_guard.get_config(self.conn), "2026-12-12")
        self.assertEqual(eff, ["10:15", "10:30", "10:45"])
        eff_tomorrow = wake_guard.effective_checkpoints_for_day(self.conn, wake_guard.get_config(self.conn), "2026-12-13")
        self.assertEqual(eff_tomorrow, ["09:00", "09:15", "09:30"])


if __name__ == "__main__":
    unittest.main()
