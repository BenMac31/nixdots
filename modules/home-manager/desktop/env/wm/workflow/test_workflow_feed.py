#!/usr/bin/env python3
"""Tests for workflow_feed.py. Run: python3 -m unittest test_workflow_feed (from this folder)."""

import json
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import workflow_feed as wf  # noqa: E402

NOW = datetime(2026, 12, 11, 23, 0, 0, tzinfo=timezone.utc)  # 3:00 PM PT


def iso(dt):
    return dt.isoformat().replace("+00:00", "Z")


def checkin_today(actuals=(14, 3, 5, 1), all_done=False, free=False):
    goals = [("goal-a", "First Goal", 26, 156), ("goal-b", "Second Goal", 8, 48),
             ("goal-c", "Third Goal", 8, 48), ("goal-d", "Fourth Goal", 2, 12)]
    week = (70, 14, 27, 5)
    return {
        "person": "ben", "date": "2026-12-11",
        "day": {"date": "2026-12-11", "all_done": all_done, "free": free,
                "items": [{"id": g[0], "done": False, "actual": a, "target": g[2]} for g, a in zip(goals, actuals)]},
        "week": {"free": False, "items": [{"id": g[0], "actual": w, "target": g[3]} for g, w in zip(goals, week)]},
        "goals": [{"id": g[0], "short": g[1], "title": g[1] + " (long)", "unit": "x",
                   "daily_target": g[2], "weekly_target": g[3]} for g in goals],
    }


class KpiTest(unittest.TestCase):
    def test_totals_and_goals(self):
        kpi = wf.parse_kpi(checkin_today())
        self.assertEqual((kpi["done"], kpi["target"], kpi["percent"]), (23, 44, 52))
        self.assertEqual([g["name"] for g in kpi["goals"]],
                         ["First Goal", "Second Goal", "Third Goal", "Fourth Goal"])
        cold = kpi["goals"][0]
        self.assertEqual(cold["daily"], {"actual": 14, "target": 26})
        self.assertEqual(cold["weekly"], {"actual": 70, "target": 156})
        self.assertAlmostEqual(cold["share"], 14 / 26)

    def test_share_never_passes_one_and_null_actual_is_zero(self):
        today = checkin_today(actuals=(40, 0, 0, 0))
        today["day"]["items"][1]["actual"] = None
        kpi = wf.parse_kpi(today)
        self.assertEqual(kpi["goals"][0]["share"], 1.0)
        self.assertEqual(kpi["goals"][1]["daily"]["actual"], 0)

    def test_an_answer_without_goals_is_refused(self):
        with self.assertRaises(ValueError):
            wf.parse_kpi({"error": "nope"})


class GateTest(unittest.TestCase):
    def test_locked_by_default(self):
        gate = wf.parse_gate({"kpi": {"unlocked": False}}, wf.parse_kpi(checkin_today()), NOW)
        self.assertEqual(gate["state"], "locked")

    def test_unlocked_when_quotas_met(self):
        gate = wf.parse_gate({"kpi": {"all_done": True, "unlocked": True}}, None, NOW)
        self.assertEqual(gate["state"], "unlocked")
        self.assertEqual(wf.parse_gate(None, wf.parse_kpi(checkin_today(free=True)), NOW)["state"], "unlocked")

    def test_timed_override_counts_down_in_pacific_time(self):
        manual = {"active": True, "mode": "timed", "expires_at": iso(NOW + timedelta(minutes=112)), "reason": "Manual override (2h)"}
        gate = wf.parse_gate({"kpi": {"unlocked": True, "manual_unlock": manual}}, None, NOW)
        self.assertEqual(gate["state"], "override")
        self.assertEqual(gate["remainingMinutes"], 112)
        self.assertEqual(gate["label"], "1h52m")
        self.assertEqual(gate["until"], "4:52 PM")

    def test_an_expired_override_is_locked_again(self):
        manual = {"active": True, "expires_at": iso(NOW - timedelta(minutes=1))}
        gate = wf.parse_gate({"kpi": {"unlocked": True, "manual_unlock": manual}}, None, NOW)
        self.assertEqual(gate["state"], "locked")

    def test_verdicts_map_to_classes(self):
        verdicts = wf.parse_verdicts({"effective": {
            "a": {"verdict": "allow_urgent_fire"}, "b": {"verdict": "allow_kpi", "reason": "quota"},
            "c": {"verdict": "gate_defer"}, "d": {"verdict": "something_new"}}})
        self.assertEqual({k: v["class"] for k, v in verdicts.items()}, {"a": "FIRE", "b": "KPI", "c": "DEFER"})
        self.assertEqual(wf.parse_verdicts(None), {})


def make_t3_db(path, threads):
    """threads: (id, title, payload extras, [(ordinal, status, completed_at)], [human message times])."""
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE orchestration_v2_projection_threads (thread_id TEXT, project_id TEXT, title TEXT,
            archived_at TEXT, deleted_at TEXT, payload_json TEXT);
        CREATE TABLE orchestration_v2_projection_runs (run_id TEXT, thread_id TEXT, ordinal INTEGER,
            status TEXT, completed_at TEXT, payload_json TEXT);
        CREATE TABLE orchestration_v2_projection_messages (message_id TEXT, thread_id TEXT, role TEXT,
            created_at TEXT, payload_json TEXT);
        CREATE TABLE projection_projects (project_id TEXT, title TEXT);
        INSERT INTO projection_projects VALUES ('p1', 'graphide (local)');
    """)
    for thread_id, title, extra, runs, humans in threads:
        payload = {"lineage": {"relationshipToParent": None}, "settledAt": None, "snoozedUntil": None}
        archived = extra.pop("archived", None)
        if "rel" in extra:
            payload["lineage"]["relationshipToParent"] = extra.pop("rel")
        payload.update(extra)
        conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES (?,?,?,?,?,?)",
                     (thread_id, "p1", title, archived, None, json.dumps(payload)))
        for ordinal, status, completed in runs:
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES (?,?,?,?,?,?)",
                         (f"{thread_id}:{ordinal}", thread_id, ordinal, status, completed, "{}"))
        for n, at in enumerate(humans):
            conn.execute("INSERT INTO orchestration_v2_projection_messages VALUES (?,?,?,?,?)",
                         (f"{thread_id}:m{n}", thread_id, "user", at, json.dumps({"createdBy": "user"})))
    conn.commit()
    conn.close()


class T3Test(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.db = Path(self.dir.name) / "statev2.sqlite"
        self.env_file = wf.T3_ENV_FILE
        wf.T3_ENV_FILE = Path(self.dir.name) / "environment-id"
        wf.T3_ENV_FILE.write_text("test-env\n")
        ago = lambda minutes: iso(NOW - timedelta(minutes=minutes))
        make_t3_db(self.db, [
            ("fire", "Something is on fire", {}, [(1, "completed", ago(18))], [ago(40)]),
            ("kpi-old", "An older KPI thread", {}, [(1, "completed", ago(119))], [ago(200)]),
            ("kpi-new", "A newer KPI thread", {}, [(1, "completed", ago(54))], [ago(90)]),
            ("defer", "A deferred thread", {}, [(1, "completed", ago(130))], [ago(300)]),
            ("unjudged", "Something new", {}, [(1, "completed", ago(5))], [ago(20)]),
            ("answered", "Ben replied after the run", {}, [(1, "completed", ago(30))], [ago(10)]),
            ("running", "Agent still working", {}, [(1, "completed", ago(90)), (2, "running", None)], [ago(3)]),
            ("settled", "Done and settled", {"settledAt": ago(1)}, [(1, "completed", ago(50))], [ago(60)]),
            ("archived", "Archived", {"archived": ago(1)}, [(1, "completed", ago(50))], [ago(60)]),
            ("snoozed", "Snoozed until tomorrow", {"snoozedUntil": iso(NOW + timedelta(hours=20))}, [(1, "completed", ago(50))], [ago(60)]),
            ("woke", "Snooze already over", {"snoozedUntil": iso(NOW - timedelta(hours=1))}, [(1, "completed", ago(70))], [ago(80)]),
            ("child", "A subagent", {"rel": "subagent"}, [(1, "running", None)], []),
            ("agent-made", "Todo: prepped by an agent", {}, [(1, "completed", ago(15))], []),
        ])
        self.verdicts = {"fire": {"class": "FIRE", "reason": ""}, "kpi-old": {"class": "KPI", "reason": ""},
                         "kpi-new": {"class": "KPI", "reason": ""}, "defer": {"class": "DEFER", "reason": ""},
                         "woke": {"class": "DEFER", "reason": ""}, "agent-made": {"class": "DEFER", "reason": ""}}

    def tearDown(self):
        wf.T3_ENV_FILE = self.env_file
        self.dir.cleanup()

    def test_waiting_and_running(self):
        t3 = wf.read_t3(self.db, NOW)
        ids = {row["threadId"] for row in t3["waiting"]}
        self.assertEqual(ids, {"fire", "kpi-old", "kpi-new", "defer", "unjudged", "woke", "agent-made"})
        self.assertEqual((t3["running"], t3["runningTop"], t3["runningSub"]), (2, 1, 1))
        fire = next(row for row in t3["waiting"] if row["threadId"] == "fire")
        self.assertEqual(fire["waitMinutes"], 18)
        self.assertTrue(fire["url"].endswith("/test-env/fire"))

    def test_no_environment_means_no_link(self):
        wf.T3_ENV_FILE = Path(self.dir.name) / "absent"
        self.assertEqual({row["url"] for row in wf.read_t3(self.db, NOW)["waiting"]}, {""})

    def test_the_database_is_opened_read_only(self):
        before = self.db.read_bytes()
        wf.read_t3(self.db, NOW)
        self.assertEqual(before, self.db.read_bytes())

    def test_locked_gate_holds_the_deferred_back(self):
        queue = wf.classify_waiting(wf.read_t3(self.db, NOW)["waiting"], self.verdicts, "locked")
        self.assertEqual([r["threadId"] for r in queue["actionable"]], ["fire", "kpi-old", "kpi-new", "unjudged"])
        self.assertEqual([r["class"] for r in queue["actionable"]], ["FIRE", "KPI", "KPI", ""])
        self.assertEqual(queue["deferred"], [])
        self.assertEqual((queue["count"], queue["deferredCount"], queue["deferredHidden"]), (4, 3, True))

    def test_override_shows_the_deferred_rows(self):
        waiting = wf.read_t3(self.db, NOW)["waiting"]
        for state in ("override", "unlocked"):
            queue = wf.classify_waiting(waiting, self.verdicts, state)
            self.assertEqual([r["threadId"] for r in queue["deferred"]], ["defer", "woke", "agent-made"])
            self.assertEqual((queue["count"], queue["actionableCount"], queue["deferredHidden"]), (7, 4, False))

    def test_a_missing_database_is_an_error_not_a_crash(self):
        with self.assertRaises(FileNotFoundError):
            wf.read_t3(Path(self.dir.name) / "absent.sqlite", NOW)


def day_summary(dose_at):
    at = lambda minutes: iso(dose_at + timedelta(minutes=minutes))
    return {"ok": True, "pk": {"doses": [{
        "dose_number": 2, "drug": "sampledrug-ir", "at": iso(dose_at), "peak_start_at": at(20),
        "peak_end_at": at(150), "trough_start_at": at(160), "trough_end_at": at(270)}]}}


class PkTest(unittest.TestCase):
    def test_curve_rises_to_one_then_falls(self):
        curve = wf.pk_curve([NOW], NOW)
        levels = [level for _, level in curve]
        self.assertEqual(curve[0], [0, 0.0])
        self.assertEqual(max(levels), 1.0)
        peak = levels.index(1.0)
        self.assertTrue(40 <= curve[peak][0] <= 90)
        self.assertEqual(levels[:peak + 1], sorted(levels[:peak + 1]))
        self.assertEqual(levels[peak:], sorted(levels[peak:], reverse=True))
        self.assertEqual(curve[-1][0], wf.PK_SPAN_MIN)

    def test_two_doses_add_up(self):
        one = wf.pk_curve([NOW], NOW, 480)
        two = wf.pk_curve([NOW, NOW + timedelta(minutes=180)], NOW, 480)
        late = lambda curve: next(level for minute, level in curve if minute == 240)
        self.assertGreater(late(two), late(one))

    def test_phases_and_minutes_to_the_cliff(self):
        cases = [(10, "onset", 150, False), (82, "peak", 78, False), (145, "peak", 15, True),
                 (155, "tapering", 5, True), (200, "trough", 0, False)]
        for minutes_in, phase, to_cliff, near in cases:
            pk = wf.parse_pk(day_summary(NOW - timedelta(minutes=minutes_in)), NOW)
            self.assertEqual((pk["phase"], pk["minutesToCliff"], pk["nearCliff"], pk["active"]),
                             (phase, to_cliff, near, True), minutes_in)
            self.assertEqual((pk["cliffMin"], pk["peakStartMin"], pk["peakEndMin"]), (160.0, 20.0, 150.0))
            self.assertEqual(pk["nowMin"], float(minutes_in))
            self.assertEqual(pk["label"], "Sampledrug IR · Dose 2")

    def test_no_dose_or_a_spent_dose_is_inactive(self):
        self.assertFalse(wf.parse_pk({"pk": {"doses": []}}, NOW)["active"])
        spent = wf.parse_pk(day_summary(NOW - timedelta(minutes=400)), NOW)
        self.assertEqual((spent["active"], spent["phase"], spent["curve"]), (False, "none", []))

    def test_focus_numbers(self):
        focus = wf.parse_focus({"desktop": {"available": True,
                                            "totals": {"productive_minutes": 220.4, "drift_and_off_task_minutes": 18.2, "active_minutes": 260},
                                            "attention": {"switches_per_active_hour": 41.3}}})
        self.assertEqual(focus, {"focusMinutes": 220, "driftMinutes": 18, "activeMinutes": 260, "switchesPerHour": 41})
        with self.assertRaises(ValueError):
            wf.parse_focus({"desktop": {"available": False}})


def event(title, start_in, minutes=30, **extra):
    start = NOW + timedelta(minutes=start_in)
    return dict({"title": title, "startAt": iso(start), "endAt": iso(start + timedelta(minutes=minutes)),
                 "allDay": False, "status": "confirmed"}, **extra)


class ScheduleTest(unittest.TestCase):
    def test_remaining_events_in_pacific_time(self):
        schedule = wf.parse_schedule([event("Second call", 204), event("Demo Call", 80),
                                      event("Already over", -90), event("Holiday", 0, allDay=True),
                                      event("Called off", 60, status="cancelled"),
                                      event("Tomorrow", 60 * 20)], NOW)
        self.assertEqual([e["title"] for e in schedule["events"]], ["Demo Call", "Second call"])
        demo = schedule["events"][0]
        self.assertEqual((demo["start"], demo["end"], demo["durationMin"], demo["minutesUntil"]), ("4:20 PM", "4:50 PM", 30, 80))
        self.assertIsNone(schedule["next"])

    def test_mirrored_copies_collapse(self):
        schedule = wf.parse_schedule({"events": [event("Demo Call", 14), event("demo call", 14, source="email_ics")]}, NOW)
        self.assertEqual(schedule["count"], 1)

    def test_next_meeting_window(self):
        for start_in, shown, urgent in ((46, False, False), (45, True, False), (16, True, False), (15, True, True), (1, True, True)):
            nxt = wf.parse_schedule([event("Demo Call", start_in)], NOW)["next"]
            self.assertEqual(nxt is not None, shown, start_in)
            if nxt:
                self.assertEqual((nxt["minutesUntil"], nxt["urgent"]), (start_in, urgent))

    def test_a_meeting_in_progress_is_named_unless_one_is_about_to_start(self):
        current = wf.parse_schedule([event("Standing sync", -10, 60)], NOW)["next"]
        self.assertEqual((current["title"], current["inProgress"], current["minutesLeft"], current["urgent"]),
                         ("Standing sync", True, 50, True))
        both = wf.parse_schedule([event("Standing sync", -10, 60), event("Demo Call", 14)], NOW)["next"]
        self.assertEqual(both["title"], "Demo Call")

    def test_empty_day(self):
        self.assertEqual(wf.parse_schedule([], NOW), {"events": [], "count": 0, "next": None})


def queued_job(waited_s, **extra):
    return dict({"state": "queued", "origin": "live", "runner": "ours", "dry_run": False,
                 "customer": "Acme", "queued_at": NOW.timestamp() - waited_s}, **extra)


def finished(repo, conclusion, n, pickup=2.0):
    return [{"repo": repo, "conclusion": conclusion, "completed_at": NOW.timestamp() - 60 * i,
             "queue": {"total": pickup}} for i in range(n)]


class CiTest(unittest.TestCase):
    def snapshot(self, jobs, **extra):
        return dict({"at": NOW.timestamp(), "jobs": jobs, "router_waiting": [], "shortfalls": [], "meter_alerts": []}, **extra)

    def test_quiet_line_when_healthy(self):
        ours = finished("acme/app", "success", 40) + finished("acme/app", "failure", 2) + finished("acme/app", "skipped", 30)
        ci = wf.parse_ci(self.snapshot([]), ours, finished("acme/app", "success", 30), NOW)
        self.assertTrue(ci["healthy"])
        self.assertEqual(ci["pill"], "")
        self.assertEqual(ci["sample"]["jobs"], 42)
        self.assertEqual(ci["quiet"], "all clear · 42 jobs in 39m · pickup p50 2s")

    def test_a_live_job_queued_over_ten_minutes_alerts(self):
        ci = wf.parse_ci(self.snapshot([queued_job(12 * 60), queued_job(5 * 60)]), None, None, NOW)
        self.assertFalse(ci["healthy"])
        self.assertEqual(ci["pill"], "1 queued")
        self.assertEqual(ci["alerts"][0]["text"], "1 customer job queued 12m")
        self.assertEqual(ci["alerts"][0]["customers"], ["Acme"])

    def test_leftover_bench_dry_and_own_rows_never_alert(self):
        jobs = [queued_job(27 * 3600), queued_job(900, origin="bench", runner="fed"), queued_job(900, dry_run=True),
                queued_job(900, customer="GraphideHQ"), queued_job(900, state="running")]
        self.assertTrue(wf.parse_ci(self.snapshot(jobs), None, None, NOW)["healthy"])

    def test_red_well_above_the_github_rate_alerts(self):
        ours = finished("acme/app", "success", 30) + finished("acme/app", "failure", 20)
        base = finished("acme/app", "success", 95) + finished("acme/app", "failure", 5)
        ci = wf.parse_ci(self.snapshot([]), ours, base, NOW)
        self.assertEqual(ci["pill"], "red")
        self.assertEqual(ci["alerts"][0]["text"], "20 of 50 red vs 5% GH baseline")
        self.assertEqual(ci["stats"], "50 jobs in 29m · pickup p50 2s")
        # The customer's usual share of reds, a little above GitHub's, is not an alert.
        usual = finished("acme/app", "success", 90) + finished("acme/app", "failure", 10)
        self.assertTrue(wf.parse_ci(self.snapshot([]), usual, base, NOW)["healthy"])
        # Neither is a handful of jobs.
        few = finished("acme/app", "success", 2) + finished("acme/app", "failure", 6)
        self.assertTrue(wf.parse_ci(self.snapshot([]), few, base, NOW)["healthy"])

    def test_router_and_shortfall_waits(self):
        ci = wf.parse_ci(self.snapshot([], router_waiting=[{"wait_s": 700}, {"wait_s": 20}], shortfalls=[{"wait_s": 30}],
                                       meter_alerts=[{"id": 1}]), None, None, NOW)
        self.assertEqual([a["kind"] for a in ci["alerts"]], ["router"])
        self.assertEqual(ci["pill"], "1 alert")
        self.assertEqual(ci["notes"], ["1 open meter alert"])


class CommsTest(unittest.TestCase):
    STATS = {"byStage": {"pending_approval": 206, "replied": 4}, "pendingApprovals": 210, "repliedCount": 26, "senders": [
        {"email": "ben@example.com", "health": "healthy", "pendingCount": 184},
        {"email": "dan@example.com", "health": "healthy", "pendingCount": 16},
        {"email": "old@example.com", "health": "down", "pendingCount": 0}]}

    def test_stats(self):
        comms = wf.parse_comms_stats(self.STATS)
        self.assertEqual(comms["pendingApprovals"], 210)
        self.assertEqual(comms["pendingBySender"], [{"sender": "ben@example.com", "count": 184}, {"sender": "dan@example.com", "count": 16}])
        self.assertEqual((comms["repliesWaiting"], comms["repliedTotal"]), (4, 26))
        self.assertEqual(comms["degradedSenders"], [{"sender": "old@example.com", "health": "down"}])

    def test_sent_today_and_the_week_before(self):
        touches = {"touches": [{"occurredAt": iso(NOW - timedelta(hours=h))} for h in (1, 2, 3)]
                   + [{"occurredAt": iso(NOW - timedelta(days=d))} for d in (1, 1, 2, 3, 3, 3, 7, 9)]
                   + [{"occurredAt": None}, {}]}
        self.assertEqual(wf.parse_comms_touches(touches, NOW), {"sentToday": 3, "sent7dAvg": 1.0})


class DegradeTest(unittest.TestCase):
    def test_a_failing_source_keeps_its_last_good_data(self):
        feed = wf.Feed(clock=lambda: NOW)
        feed.fetch_focus = lambda: {"focusMinutes": 220}
        feed.poll("focus")
        first = feed.snapshot()["focus"]
        self.assertTrue(first["ok"] and first["known"])

        def down():
            raise urllib.error.URLError(socket.timeout("timed out"))
        feed.fetch_focus = down
        feed.poll("focus")
        stale = feed.snapshot()["focus"]
        self.assertEqual((stale["ok"], stale["error"], stale["focusMinutes"]), (False, "timed out", 220))
        self.assertEqual(stale["updatedAt"], first["updatedAt"])
        self.assertGreaterEqual(stale["checkedAt"], first["checkedAt"])

    def test_every_source_down_still_gives_a_snapshot(self):
        feed = wf.Feed(clock=lambda: NOW)

        def boom():
            raise subprocess.TimeoutExpired(["x"], 3)
        for name in wf.CADENCE:
            setattr(feed, "fetch_" + name, boom)
            feed.poll(name)
        snapshot = feed.snapshot()
        json.dumps(snapshot)
        for name in wf.CADENCE:
            self.assertEqual((snapshot[name]["ok"], snapshot[name]["known"], snapshot[name]["error"]), (False, False, "timed out"))

    def test_the_t3_queue_follows_the_gate_without_a_new_read(self):
        feed = wf.Feed(clock=lambda: NOW)
        feed.fetch_t3 = lambda: {"running": 2, "runningTop": 1, "runningSub": 1, "waiting": [
            {"threadId": "a", "title": "A", "project": "", "waitMinutes": 5, "url": ""},
            {"threadId": "b", "title": "B", "project": "", "waitMinutes": 9, "url": ""}]}
        feed.poll("t3")
        feed.verdicts = {"a": {"class": "KPI", "reason": ""}, "b": {"class": "DEFER", "reason": ""}}
        self.assertEqual(feed.snapshot()["t3"]["count"], 1)
        feed.gate = dict(feed.gate, state="override")
        t3 = feed.snapshot()["t3"]
        self.assertEqual((t3["count"], t3["deferredCount"], t3["running"], t3["gate"]), (2, 1, 2, "override"))

    def test_error_text_never_carries_the_request(self):
        secret = "tok_do_not_print"
        error = urllib.error.HTTPError("https://example.invalid/x?token=" + secret, 401, "Unauthorized", {"Authorization": "Bearer " + secret}, None)
        self.assertEqual(wf.describe(error), "HTTP 401")
        self.assertNotIn(secret, wf.describe(urllib.error.URLError(ConnectionRefusedError(111, secret))))
        self.assertEqual(wf.describe(FileNotFoundError(secret)), "not found")

    def test_kpi_survives_one_of_its_two_sources(self):
        feed = wf.Feed(clock=lambda: NOW)
        real_http, real_telem = wf.http_json, wf.telem
        try:
            wf.http_json = lambda *a, **k: checkin_today()
            wf.telem = lambda *a: (_ for _ in ()).throw(subprocess.TimeoutExpired(["telem"], 5))
            feed.poll("kpi")
            kpi = feed.snapshot()["kpi"]
            self.assertEqual((kpi["ok"], kpi["done"], kpi["gate"]["state"], kpi["partial"]), (True, 23, "locked", "telem timed out"))
            wf.http_json = lambda *a, **k: (_ for _ in ()).throw(urllib.error.URLError("down"))
            wf.telem = lambda *a: {"kpi": {"unlocked": True, "all_done": True}, "effective": {"t": {"verdict": "allow_kpi"}}}
            feed.poll("kpi")
            kpi = feed.snapshot()["kpi"]
            self.assertEqual((kpi["ok"], kpi["done"], kpi["gate"]["state"]), (True, 23, "unlocked"))
            self.assertEqual(feed.verdicts["t"]["class"], "KPI")
        finally:
            wf.http_json, wf.telem = real_http, real_telem


class FormatTest(unittest.TestCase):
    def test_durations_and_clock(self):
        self.assertEqual([wf.short_duration(m) for m in (0, 14, 59.6, 78, 112)], ["0m", "14m", "1h00m", "1h18m", "1h52m"])
        self.assertEqual(wf.pt_clock(NOW), "3:00 PM")
        self.assertEqual(wf.pt_clock(NOW + timedelta(hours=9, minutes=5)), "12:05 AM")

    def test_no_em_dashes_in_the_sources(self):
        for name in ("workflow_feed.py", "test_workflow_feed.py"):
            self.assertNotIn(chr(0x2014), (Path(__file__).resolve().parent / name).read_text(encoding="utf-8"), name)


if __name__ == "__main__":
    unittest.main()
