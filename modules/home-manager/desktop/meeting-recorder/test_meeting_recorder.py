#!/usr/bin/env python3
"""Unit tests for meeting_recorder.py."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import meeting_recorder as mr


class MeetingRecorderTests(unittest.TestCase):
    def test_parse_pactl_ignores_meeting_recorder(self):
        sample = """
Source Output #42
    Corked: no
    Properties:
        application.name = "meeting-recorder"
        media.name = "RecordStream"
Source Output #43
    Corked: no
    Properties:
        application.name = "ZOOM VoiceEngine"
        media.name = "recStream"
Source Output #44
    Corked: yes
    Properties:
        application.name = "LibreWolf"
"""
        with mock.patch("subprocess.check_output", side_effect=[sample, ""]):
            mic, sink = mr.read_pactl_streams("pactl")
        self.assertEqual(mic, {"ZOOM VoiceEngine"})
        self.assertEqual(sink, set())

    def test_format_transcript_multichannel_1on1(self):
        dg = {
            "results": {
                "utterances": [
                    {"channel": 0, "speaker": 0, "start": 1.0, "end": 3.0, "transcript": "Hey Alice, thanks for jumping on."},
                    {"channel": 1, "speaker": 0, "start": 3.5, "end": 6.0, "transcript": "Happy to chat about Graphide CI."},
                    {"channel": 1, "speaker": 0, "start": 6.5, "end": 9.0, "transcript": "Our builds take 25 minutes."},
                ]
            }
        }
        meta = {
            "title": "Alice / Ben",
            "started_pt": "2026-12-09 5:00 PM PT",
            "duration_seconds": 90,
            "platform": "google_meet",
            "attendees": ["alice.smith@acme.com"],
        }
        md, merged = mr.format_transcript(dg, meta)
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0]["speaker"], "Ben")
        self.assertEqual(merged[1]["speaker"], "Alice Smith")
        self.assertIn("Our builds take 25 minutes.", merged[1]["text"])
        self.assertIn("**[00:01] Ben:**", md)
        self.assertIn("**[00:03] Alice Smith:**", md)

    def test_calendar_match_skips_all_day_and_picks_call(self):
        now = datetime(2026, 12, 9, 18, 0, tzinfo=timezone.utc)
        cache = mr.CalendarCache()
        cache.fetched_at = 1e12
        cache.events = [
            {
                "id": "all_day",
                "title": "Conference Day",
                "startAt": (now - timedelta(hours=4)).isoformat(),
                "endAt": (now + timedelta(hours=6)).isoformat(),
                "status": "confirmed",
                "attendees": [],
            },
            {
                "id": "call_1",
                "title": "Graphide Demo with Acme",
                "startAt": (now - timedelta(minutes=5)).isoformat(),
                "endAt": (now + timedelta(minutes=25)).isoformat(),
                "status": "confirmed",
                "location": "https://meet.google.com/abc-defg-hij",
                "attendees": ["ben@graphide.com", "cto@acme.com"],
            },
        ]
        matched = cache.match_current(at=now)
        self.assertIsNotNone(matched)
        self.assertEqual(matched["id"], "call_1")

    def test_render_notes_no_em_dashes(self):
        with tempfile.TemporaryDirectory() as tmp:
            mdir = Path(tmp)
            meta = {
                "id": "2026-12-09_17-00_demo",
                "title": "Acme Demo",
                "started_pt": "2026-12-09 5:00 PM PT",
                "started_utc": "2026-12-10T01:00:00Z",
                "duration_seconds": 600,
                "platform": "zoom",
                "attendees": ["cto@acme.com"],
            }
            notes = mr._strip_em_dashes(
                {
                    "title": "Acme Demo",
                    "summary": "Discussed CI speed — they want 5x faster builds.",
                    "key_points": ["Currently 25m on GitHub Actions"],
                    "decisions": ["Run benchmark next week"],
                    "speaker_map": [{"label": "Speaker 0", "name": "CTO"}],
                    "action_items": [
                        {"owner": "Ben", "task": "Send onboarding link", "due": "2026-12-10", "priority": "p1"}
                    ],
                    "follow_ups": ["Email CTO with benchmark plan"],
                }
            )
            md = mr.render_notes_markdown(mdir, meta, notes, "agy:gemini-4-neon")
            self.assertNotIn("\u2014", md)
            self.assertIn("- [ ] **Ben:** Send onboarding link (due: 2026-12-10) [p1]", md)

    def test_yc_crm_appends_without_overwriting_existing_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            mdir = Path(tmp)
            meta = {"title": "Acme Follow-up", "started_pt": "2026-12-09 5:00 PM PT", "attendees": ["cto@acme.com"]}
            notes = {"summary": "Agreed to run 30-day pilot.", "key_points": ["25m CI today"], "decisions": ["Start Monday"]}
            captured = {}

            def fake_run_yc(args, timeout=45.0):
                if "sales_crm.get" in args:
                    return {"customers": [{"id": 99, "customer_name": "Acme", "notes": "Earlier intro note."}]}
                if "sales_crm.update_customer" in args:
                    captured["input"] = args[args.index("--input") + 1]
                    return {"id": 99, "ok": True}
                raise AssertionError(f"unexpected yc call: {args}")

            with mock.patch.object(mr, "_run_yc_json", side_effect=fake_run_yc):
                res = mr.yc_sales_crm_upsert_note(mdir, meta, notes, customer_id=99, customer_name="Acme", stage="pilot")

            self.assertEqual(res["action"], "updated")
            self.assertEqual(res["customer_id"], 99)
            import json

            sent = json.loads(captured["input"])
            self.assertIn("Earlier intro note.", sent["notes"])
            self.assertIn("[2026-12-09] Acme Follow-up", sent["notes"])
            self.assertEqual(sent["relationship_status"], "pilot")

    def test_approve_routes_only_checked_destinations(self):
        with tempfile.TemporaryDirectory() as tmp:
            mdir = Path(tmp) / "2026-12-09_17-00_acme"
            mdir.mkdir()
            mr.write_json_atomic(mdir / "meeting.json", {"id": mdir.name, "title": "Acme", "status": "pending_review"})
            mr.write_json_atomic(mdir / "notes.json", {"title": "Acme", "summary": "Old"})
            (mdir / "transcript.md").write_text("**[00:01] Ben:** Hello\n", encoding="utf-8")

            payload = {
                "title": "Acme Discovery",
                "call_type": "sales",
                "summary": "Great discovery call.",
                "key_points": ["Slow CI"],
                "decisions": ["Run benchmark"],
                "action_items": [
                    {"checked": True, "owner": "Ben", "task": "Send link", "due": "", "priority": "p1"},
                    {"checked": False, "owner": "Ben", "task": "Skip this", "due": "", "priority": "p3"},
                ],
                "destinations": {
                    "comms_hub": True,
                    "yc_sales_feedback": True,
                    "yc_sales_crm": True,
                    "yc_pitch_feedback": False,
                },
                "yc_crm": {"customer_id": 99, "customer_name": "Acme", "stage": "prospect"},
            }
            with (
                mock.patch.object(mr, "sync_to_comms_hub", return_value={"task_id": "t1", "todo_ids": ["td1"]}) as m_ch,
                mock.patch.object(mr, "yc_sales_feedback_upload", return_value="sf_42") as m_sf,
                mock.patch.object(mr, "yc_pitch_feedback_upload") as m_pf,
                mock.patch.object(mr, "yc_sales_crm_upsert_note", return_value={"action": "updated", "customer_id": 99}) as m_crm,
            ):
                res = mr.approve_and_route_meeting(mdir, payload)

            self.assertTrue(res["ok"])
            m_ch.assert_called_once()
            m_sf.assert_called_once()
            m_crm.assert_called_once()
            m_pf.assert_not_called()
            saved = mr.read_json(mdir / "meeting.json")
            self.assertEqual(saved["status"], "reviewed")
            self.assertEqual(saved["call_type"], "sales")
            self.assertEqual(saved["sync_results"]["yc_sales_feedback_id"], "sf_42")


if __name__ == "__main__":
    unittest.main()
