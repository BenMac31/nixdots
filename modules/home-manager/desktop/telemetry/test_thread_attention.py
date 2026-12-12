#!/usr/bin/env python3
"""Unit tests for the unified ThreadAttentionService."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import kpi_gate  # noqa: E402
import thread_attention  # noqa: E402


class FakeKpiService:
    def __init__(self, unlocked: bool = False, effective: dict | None = None):
        self.unlocked = unlocked
        self.effective = effective or {}

    def get_state(self) -> dict:
        return {
            "kpi": {
                "unlocked": self.unlocked,
                "free_for_day": self.unlocked,
                "free_for_week": False,
                "available": True,
                "date": "2026-12-11",
                "items": [],
                "manual_unlock": None,
                "checkin_url": "https://xiaserver.prairiedog-galaxy.ts.net/checkin",
            },
            "effective": dict(self.effective),
            "pending": [],
        }


class ThreadAttentionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "triage.sqlite"
        self.settings = self.root / "settings.json"
        kpi_gate.open_gate_db(self.db).close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_clear_critical_restores_previous_priority(self):
        # high -> critical -> clear_critical restores high
        thread_attention.set_thread_priority("t1", priority="high", source="agent", db_path=self.db)
        res_c = thread_attention.set_thread_priority(
            "t1", priority="critical", reason="Blocked on decision", source="agent", db_path=self.db
        )
        self.assertEqual(res_c["priority"], "critical")
        self.assertEqual(res_c["prevPriority"], "high")

        res_clear = thread_attention.set_thread_priority("t1", priority="clear_critical", db_path=self.db)
        self.assertEqual(res_clear["priority"], "high")
        self.assertNotIn("triggeredAt", res_clear)

        # normal -> critical -> clear_critical restores normal
        thread_attention.set_thread_priority("t2", priority="critical", reason="P0", db_path=self.db)
        res_clear2 = thread_attention.set_thread_priority("t2", priority="clear_critical", db_path=self.db)
        self.assertEqual(res_clear2["priority"], "normal")

    def test_background_toggle_preserves_priority(self):
        thread_attention.set_thread_priority("t1", priority="high", db_path=self.db)
        r1 = thread_attention.set_thread_priority("t1", background=True, db_path=self.db)
        self.assertEqual(r1["priority"], "high")
        self.assertTrue(r1["background"])
        order1 = r1["backgroundOrder"]
        self.assertIsInstance(order1, int)

        # Calling background=True again keeps original stable slot order
        r2 = thread_attention.set_thread_priority("t1", background=True, db_path=self.db)
        self.assertEqual(r2["backgroundOrder"], order1)

        r3 = thread_attention.set_thread_priority("t1", background=False, db_path=self.db)
        self.assertFalse(r3["background"])
        self.assertEqual(r3["priority"], "high")

    def test_kpi_precedence_and_todo_integration(self):
        fake_kpi = FakeKpiService(
            unlocked=False,
            effective={
                "t_p0": {"verdict": "gate_defer", "gated": True, "reason": "non-kpi"},
                "t_p1": {"verdict": "gate_defer", "gated": True, "reason": "non-kpi"},
                "t_crit": {"verdict": "gate_defer", "gated": True, "reason": "non-kpi"},
                "t_bg": {"verdict": "allow_kpi", "gated": False, "reason": "kpi"},
            },
        )
        svc = thread_attention.ThreadAttentionService(
            kpi_service=fake_kpi,
            triage_db=self.db,
            settings_path=self.settings,
        )
        thread_attention.set_thread_priority("t_crit", priority="critical", reason="Prod fire", db_path=self.db)
        thread_attention.set_thread_priority("t_bg", priority="normal", background=True, db_path=self.db)

        svc.apply_todo_snapshot(
            [
                {"id": "td-1", "priority": "p0", "status": "open", "title": "Charge customers", "t3_thread_id": "t_p0", "created_by": "ben"},
                {"id": "td-2", "priority": "p1", "status": "open", "title": "Study repo", "t3_thread_id": "t_p1", "created_by": "ben"},
            ]
        )
        st = svc.get_state()
        attn = st["attention"]

        # P0 open todo -> high + bypasses After KPI + does NOT suppress notifications
        self.assertEqual(attn["t_p0"]["priority"], "high")
        self.assertEqual(attn["t_p0"]["prioritySource"], "todo:p0")
        self.assertFalse(attn["t_p0"]["kpiGated"])
        self.assertFalse(attn["t_p0"]["suppressNotification"])

        # P1 open todo -> high, but respects After KPI when gate_defer
        self.assertEqual(attn["t_p1"]["priority"], "high")
        self.assertTrue(attn["t_p1"]["kpiGated"])
        self.assertTrue(attn["t_p1"]["suppressNotification"])

        # Critical always bypasses After KPI and never suppresses notifications
        self.assertEqual(attn["t_crit"]["priority"], "critical")
        self.assertFalse(attn["t_crit"]["kpiGated"])
        self.assertFalse(attn["t_crit"]["suppressNotification"])

        # Background non-critical suppresses notifications on quiet ticks
        self.assertTrue(attn["t_bg"]["isBackground"])
        self.assertTrue(attn["t_bg"]["suppressNotification"])

        # Closing P0 todo removes standing todo boost immediately
        svc.apply_todo_snapshot([])
        st2 = svc.get_state()
        self.assertEqual(st2["attention"]["t_p0"]["priority"], "normal")
        self.assertTrue(st2["attention"]["t_p0"]["kpiGated"])

    def test_p0_edge_critical_fires_once(self):
        svc = thread_attention.ThreadAttentionService(
            kpi_service=FakeKpiService(unlocked=True),
            triage_db=self.db,
            settings_path=self.settings,
        )
        todos = [
            {
                "id": "td-dan",
                "priority": "p0",
                "status": "open",
                "title": "Fix live billing",
                "t3_thread_id": "t_dan",
                "created_by": "dan",
            }
        ]
        self.assertEqual(svc.apply_todo_snapshot(todos), 1)
        self.assertEqual(svc.get_state()["attention"]["t_dan"]["priority"], "critical")

        # Clearing critical restores normal/high and subsequent polls do NOT re-fire critical
        thread_attention.set_thread_priority("t_dan", priority="clear_critical", db_path=self.db)
        self.assertEqual(svc.apply_todo_snapshot(todos), 0)
        # Still open P0 todo, so it stays promoted to high (not critical)
        self.assertEqual(svc.get_state()["attention"]["t_dan"]["priority"], "high")

    def test_settings_json_founder_alarm_sync_and_cleanup(self):
        self.settings.write_text(
            json.dumps(
                {
                    "criticalPriorityThreads": {
                        "t_alarm": {"triggeredAt": "2026-12-11T20:00:00Z", "reason": "Volaren stuck"}
                    }
                }
            ),
            encoding="utf-8",
        )
        svc = thread_attention.ThreadAttentionService(
            kpi_service=FakeKpiService(unlocked=True),
            triage_db=self.db,
            settings_path=self.settings,
        )
        self.assertEqual(svc.sync_settings_critical(), 1)
        st = svc.get_state()
        self.assertEqual(st["attention"]["t_alarm"]["priority"], "critical")
        self.assertEqual(st["attention"]["t_alarm"]["critical"]["reason"], "Volaren stuck")

        # Clearing critical cleans settings.json and does not re-import
        thread_attention.set_thread_priority(
            "t_alarm", priority="clear_critical", db_path=self.db, settings_path=self.settings
        )
        saved = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertNotIn("t_alarm", saved.get("criticalPriorityThreads", {}))
        self.assertEqual(svc.sync_settings_critical(), 0)
        self.assertEqual(svc.get_state()["attention"]["t_alarm"]["priority"], "normal")


if __name__ == "__main__":
    unittest.main()
