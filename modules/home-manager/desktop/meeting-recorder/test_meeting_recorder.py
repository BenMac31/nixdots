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


if __name__ == "__main__":
    unittest.main()
