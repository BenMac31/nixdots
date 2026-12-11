#!/usr/bin/env python3
"""Live feed for the Graphide shell's workflow widgets.

Started by WorkflowState.qml. Prints one JSON snapshot per line on stdout
whenever a section refreshes, and reads newline-delimited JSON commands on
stdin ({"action": "refresh"} or {"action": "refresh", "section": "t3"}).

Every source is polled on its own thread and its own cadence with a short
timeout. A source that fails keeps its last good data and carries `ok: false`,
`error` and the `updatedAt` of its last success, so the shell shows the age of
a stale section and never waits on it.

Sources, all read-only:
  kpi       xiaserver/checkin `/api/ben/today` (numbers) and `telem kpi --json`
            (the After KPI gate and each T3 thread's verdict)
  t3        ~/.t3/userdata/statev2.sqlite, opened read-only
  comms     Ben's Comms Hub `/api/v1/outbound/stats`; sent per day from
            `/api/v1/outbound/touches` on a slower cadence
  pk        telem-hub `/api/v1/day-summary` (dose windows)
  focus     `telem summary --json` (focus, drift, switches per hour)
  schedule  Ben's Comms Hub `/api/v1/calendar/events`
  ci        `ci-inspect --json now` and a sample of recent jobs, served from
            the CI inspector's copy on XiaServer, never from production

Tokens are read from ~/.config at request time, sent as a Bearer header, and
never printed or put in an error string.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import select
import shutil
import sqlite3
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

PT = ZoneInfo("America/Los_Angeles")
HOME = Path.home()

CHECKIN_URL = os.environ.get("WORKFLOW_CHECKIN_URL", "https://xiaserver.prairiedog-galaxy.ts.net/checkin").rstrip("/")
COMMS_URL = os.environ.get("WORKFLOW_COMMS_URL", "https://ben-comms-hub.prairiedog-galaxy.ts.net:8780").rstrip("/")
TELEM_HUB_URL = os.environ.get("WORKFLOW_TELEM_HUB_URL", "https://ben-comms-hub.prairiedog-galaxy.ts.net:8785").rstrip("/")
COMMS_TOKEN = Path(os.environ.get("WORKFLOW_COMMS_TOKEN", str(HOME / ".config/comms-hub/ben.token")))
TELEM_HUB_TOKEN = Path(os.environ.get("WORKFLOW_TELEM_HUB_TOKEN", str(HOME / ".config/telemetry/hub-token")))
T3_DB = Path(os.environ.get("WORKFLOW_T3_DB", str(HOME / ".t3/userdata/statev2.sqlite")))
# The link `todo open` hands to xdg-open for a T3 Code thread. The environment
# is this machine's own, read from T3 Code's state when a link is made.
T3_ENV_FILE = Path(os.environ.get("WORKFLOW_T3_ENV_FILE", str(HOME / ".t3/userdata/environment-id")))
T3_THREAD_URL = "https://app.t3.codes/threads/{env}/{thread}"
TELEM_BIN = os.environ.get("WORKFLOW_TELEM", str(HOME / ".nix-profile/bin/telem"))
CI_INSPECT_BIN = os.environ.get("WORKFLOW_CI_INSPECT", str(HOME / "Projects/graphide/agent-hq/workspace/bin/ci-inspect"))
# The inspector's web page stands beside the program the ci-inspect shim fetches.
CI_INSPECT_WEB = os.environ.get("WORKFLOW_CI_INSPECT_WEB", "")

# Seconds between polls of each source.
CADENCE = {"kpi": 15, "t3": 15, "schedule": 30, "pk": 30, "focus": 60, "comms": 45, "ci": 120}
# The heavier lists behind two sections are read less often than the section.
TOUCHES_EVERY = 300
CI_BASELINE_EVERY = 600
HTTP_TIMEOUT = 4.0
CLI_TIMEOUT = 5.0

VERDICT_CLASS = {"allow_urgent_fire": "FIRE", "allow_kpi": "KPI", "gate_defer": "DEFER"}
CLASS_ORDER = {"FIRE": 0, "KPI": 1, "": 2, "DEFER": 3}

# A meeting shows in the bar from this many minutes before it starts.
NEXT_WINDOW_MIN = 45
NEXT_SOON_MIN = 15

# The curve drawn for a dose: one compartment, absorbed fast and cleared slowly,
# peaking about an hour in. It is a shape to read the hub's windows against;
# the windows themselves (peak, cliff, trough) are the hub's.
PK_KA = 0.04
PK_KE = 0.004
PK_SPAN_MIN = 300
PK_STEP_MIN = 5
PK_NEAR_CLIFF_MIN = 20

# What counts as a customer CI alert, from the founders' own line: a live job
# queued with no machine for over ten minutes, or red well above the GitHub
# rate. A row queued for more than a day is a leftover row, not a waiting job:
# GitHub cancels a job that has stayed queued for 24 hours.
CI_QUEUED_ALERT_S = 600
CI_QUEUED_STALE_S = 86400
CI_RED_MIN_JOBS = 20
CI_RED_MIN_FAILURES = 5
CI_RED_MARGIN = 0.25
CI_OWN_ORGS = {"graphidehq", "graphide-oss"}


# ---------------------------------------------------------------- time helpers

def parse_iso(value) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def pt_clock(dt: datetime) -> str:
    """4:06 PM, in Pacific time."""
    local = dt.astimezone(PT)
    hour = local.hour % 12 or 12
    return f"{hour}:{local.minute:02d} {'AM' if local.hour < 12 else 'PM'}"


def short_duration(minutes: float) -> str:
    """1h18m, 54m: the bar's form, with no spaces."""
    total = max(0, int(round(minutes)))
    return f"{total // 60}h{total % 60:02d}m" if total >= 60 else f"{total}m"


def number(value, default=0):
    try:
        if value is None or isinstance(value, bool):
            return default
        result = float(value)
        return int(result) if result == int(result) else result
    except (TypeError, ValueError):
        return default


# ------------------------------------------------------------------------- KPI

def parse_kpi(today: dict) -> dict:
    """xiaserver/checkin `/api/ben/today` into the four goals, daily and weekly."""
    if not isinstance(today, dict) or not isinstance(today.get("goals"), list):
        raise ValueError("checkin answer has no goals")
    day = today.get("day") or {}
    week = today.get("week") or {}
    day_items = {str(i.get("id")): i for i in day.get("items") or [] if isinstance(i, dict)}
    week_items = {str(i.get("id")): i for i in week.get("items") or [] if isinstance(i, dict)}
    goals = []
    for goal in today["goals"]:
        if not isinstance(goal, dict):
            continue
        gid = str(goal.get("id") or "")
        d = day_items.get(gid, {})
        w = week_items.get(gid, {})
        daily_target = number(d.get("target"), number(goal.get("daily_target")))
        weekly_target = number(w.get("target"), number(goal.get("weekly_target")))
        daily_actual = number(d.get("actual"))
        goals.append({
            "id": gid,
            "name": str(goal.get("short") or goal.get("title") or gid),
            "unit": str(goal.get("unit") or ""),
            "daily": {"actual": daily_actual, "target": daily_target},
            "weekly": {"actual": number(w.get("actual")), "target": weekly_target},
            "share": min(1.0, daily_actual / daily_target) if daily_target else 0.0,
            "done": bool(d.get("done")),
        })
    done = sum(g["daily"]["actual"] for g in goals)
    target = sum(g["daily"]["target"] for g in goals)
    return {
        "date": str(today.get("date") or day.get("date") or ""),
        "done": done,
        "target": target,
        "percent": int(round(100 * done / target)) if target else 0,
        "allDone": bool(day.get("all_done")),
        "free": bool(day.get("free")) or bool(week.get("free")),
        "goals": goals,
    }


def parse_gate(telem_kpi: dict | None, kpi: dict | None, now: datetime) -> dict:
    """The After KPI gate: locked, unlocked (quotas met or a free day), or a manual override."""
    block = (telem_kpi or {}).get("kpi") if isinstance(telem_kpi, dict) else None
    block = block if isinstance(block, dict) else {}
    manual = block.get("manual_unlock") if isinstance(block.get("manual_unlock"), dict) else {}
    earned = bool(block.get("free_for_day") or block.get("free_for_week") or block.get("all_done"))
    if kpi:
        earned = earned or bool(kpi.get("allDone") or kpi.get("free"))
    gate = {"state": "locked", "remainingMinutes": None, "until": "", "label": "", "reason": ""}
    if manual.get("active"):
        expires = parse_iso(manual.get("expires_at"))
        remaining = None
        if expires is not None:
            remaining = max(0, int(math.ceil((expires - now).total_seconds() / 60)))
        elif manual.get("remaining_seconds") is not None:
            remaining = max(0, int(math.ceil(number(manual.get("remaining_seconds")) / 60)))
        if expires is None or expires > now:
            gate.update({
                "state": "override",
                "remainingMinutes": remaining,
                "until": pt_clock(expires) if expires else "",
                "label": short_duration(remaining) if remaining is not None else str(manual.get("label") or ""),
                "reason": str(manual.get("reason") or ""),
            })
            return gate
    if earned or (block.get("unlocked") and not manual.get("active")):
        gate["state"] = "unlocked"
    return gate


def parse_verdicts(telem_kpi: dict | None) -> dict:
    """thread id -> FIRE, KPI or DEFER, from the gate's own verdicts."""
    effective = (telem_kpi or {}).get("effective") if isinstance(telem_kpi, dict) else None
    out = {}
    for thread_id, row in (effective or {}).items():
        if isinstance(row, dict) and row.get("verdict") in VERDICT_CLASS:
            out[str(thread_id)] = {"class": VERDICT_CLASS[row["verdict"]], "reason": str(row.get("reason") or "")}
    return out


# -------------------------------------------------------------------------- T3

T3_WAITING_SQL = """
WITH active_top AS (
    SELECT thread_id, project_id, title, payload_json
    FROM orchestration_v2_projection_threads
    WHERE deleted_at IS NULL
      AND archived_at IS NULL
      AND COALESCE(json_extract(payload_json, '$.lineage.relationshipToParent'), '') <> 'subagent'
      AND json_extract(payload_json, '$.settledAt') IS NULL
      AND COALESCE(json_extract(payload_json, '$.settledOverride'), '') <> 'settled'
),
latest_run AS (
    SELECT r.thread_id, r.status, r.completed_at,
           ROW_NUMBER() OVER (PARTITION BY r.thread_id ORDER BY r.ordinal DESC) AS rn
    FROM orchestration_v2_projection_runs r
    JOIN active_top a ON a.thread_id = r.thread_id
    WHERE r.status <> 'queued'
),
latest_human AS (
    SELECT m.thread_id, MAX(m.created_at) AS last_human_at
    FROM orchestration_v2_projection_messages m
    JOIN active_top a ON a.thread_id = m.thread_id
    WHERE m.role = 'user'
      AND COALESCE(json_extract(m.payload_json, '$.createdBy'), 'user') = 'user'
    GROUP BY m.thread_id
)
SELECT a.thread_id, a.title, lr.completed_at,
       json_extract(a.payload_json, '$.snoozedUntil') AS snoozed_until,
       COALESCE(p.title, a.project_id, '') AS project
FROM active_top a
JOIN latest_run lr ON lr.thread_id = a.thread_id AND lr.rn = 1
LEFT JOIN latest_human lh ON lh.thread_id = a.thread_id
LEFT JOIN projection_projects p ON p.project_id = a.project_id
WHERE lr.status = 'completed'
  AND lr.completed_at IS NOT NULL
  AND (lh.last_human_at IS NULL OR lh.last_human_at < lr.completed_at)
"""

T3_RUNNING_SQL = """
SELECT COALESCE(json_extract(t.payload_json, '$.lineage.relationshipToParent'), '') AS rel, COUNT(*)
FROM orchestration_v2_projection_runs r
LEFT JOIN orchestration_v2_projection_threads t ON t.thread_id = r.thread_id
WHERE r.status IN ('running', 'starting', 'preparing')
GROUP BY 1
"""


def t3_environment() -> str:
    override = os.environ.get("WORKFLOW_T3_ENV_ID")
    if override:
        return override
    try:
        return T3_ENV_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def read_t3(db_path: Path, now: datetime) -> dict:
    """Running agents and the top-level threads waiting on Ben, read-only.

    Waiting is telem's own definition: not archived, deleted, settled or a
    subagent, the latest run completed, and no message from Ben after it. A
    thread snoozed into the future is left out until it wakes.
    """
    if not db_path.exists():
        raise FileNotFoundError("T3 Code state database not found")
    uri = "file:" + urllib.parse.quote(str(db_path)) + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=1.5)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA busy_timeout = 1000")
        waiting = []
        env = t3_environment()
        for row in conn.execute(T3_WAITING_SQL):
            snoozed = parse_iso(row["snoozed_until"])
            if snoozed is not None and snoozed > now:
                continue
            completed = parse_iso(row["completed_at"])
            waiting.append({
                "threadId": str(row["thread_id"]),
                "title": str(row["title"] or "(untitled)"),
                "project": str(row["project"] or ""),
                "waitMinutes": max(0, int((now - completed).total_seconds() // 60)) if completed else 0,
                # No environment, no link: the row then only brings T3 Code forward.
                "url": T3_THREAD_URL.format(env=env, thread=row["thread_id"]) if env else "",
            })
        top = sub = 0
        for rel, count in conn.execute(T3_RUNNING_SQL):
            if rel == "subagent":
                sub += int(count)
            else:
                top += int(count)
    finally:
        conn.close()
    return {"running": top + sub, "runningTop": top, "runningSub": sub, "waiting": waiting}


def classify_waiting(waiting: list[dict], verdicts: dict, gate_state: str) -> dict:
    """Join waiting threads with the gate's verdicts and apply the gate.

    FIRE first, then KPI, then threads the gate has not judged, each by how
    long it has waited; DEFER last. While the gate is locked the deferred rows
    are held back and only counted; unlocked or overridden, they are shown.
    """
    rows = []
    for item in waiting:
        verdict = verdicts.get(item["threadId"]) or {}
        rows.append(dict(item, **{"class": verdict.get("class", ""), "reason": verdict.get("reason", "")}))
    rows.sort(key=lambda r: (CLASS_ORDER.get(r["class"], 2), -r["waitMinutes"], r["title"]))
    actionable = [r for r in rows if r["class"] != "DEFER"]
    deferred = [r for r in rows if r["class"] == "DEFER"]
    locked = gate_state == "locked"
    return {
        "actionable": actionable,
        "deferred": [] if locked else deferred,
        "actionableCount": len(actionable),
        "deferredCount": len(deferred),
        "deferredHidden": locked,
        # What the bar and the tab count: everything showing right now.
        "count": len(actionable) + (0 if locked else len(deferred)),
    }


# ----------------------------------------------------------------------- comms

def parse_comms_stats(stats: dict) -> dict:
    if not isinstance(stats, dict) or "byStage" not in stats:
        raise ValueError("outbound stats answer has no byStage")
    by_stage = stats.get("byStage") or {}
    senders = [s for s in stats.get("senders") or [] if isinstance(s, dict)]
    pending_by = sorted(
        ({"sender": str(s.get("email") or s.get("label") or ""), "count": int(number(s.get("pendingCount")))}
         for s in senders if number(s.get("pendingCount")) > 0),
        key=lambda s: -s["count"],
    )
    degraded = [
        {"sender": str(s.get("email") or s.get("label") or ""), "health": str(s.get("health") or "")}
        for s in senders if str(s.get("health") or "healthy") != "healthy"
    ]
    return {
        "pendingApprovals": int(number(stats.get("pendingApprovals"), number(by_stage.get("pending_approval")))),
        "pendingBySender": pending_by[:3],
        # Prospects sitting in the replied stage: they answered and nobody has moved them on.
        "repliesWaiting": int(number(by_stage.get("replied"))),
        "repliedTotal": int(number(stats.get("repliedCount"))),
        "degradedSenders": degraded,
    }


def parse_comms_touches(touches: dict, now: datetime) -> dict:
    """Sends today in Pacific time, and the daily average of the seven days before."""
    rows = touches.get("touches") if isinstance(touches, dict) else None
    if not isinstance(rows, list):
        raise ValueError("touches answer has no list")
    today = now.astimezone(PT).date()
    per_day: dict = {}
    for row in rows:
        when = parse_iso(row.get("occurredAt")) if isinstance(row, dict) else None
        if when is not None:
            day = when.astimezone(PT).date()
            per_day[day] = per_day.get(day, 0) + 1
    week = sum(per_day.get(today - timedelta(days=n), 0) for n in range(1, 8))
    return {"sentToday": per_day.get(today, 0), "sent7dAvg": round(week / 7, 1)}


# -------------------------------------------------------------------------- PK

def pk_level(minutes_since_dose: float) -> float:
    if minutes_since_dose <= 0:
        return 0.0
    return math.exp(-PK_KE * minutes_since_dose) - math.exp(-PK_KA * minutes_since_dose)


def pk_curve(dose_times: list[datetime], start: datetime, span_min: int = PK_SPAN_MIN, step: int = PK_STEP_MIN) -> list[list[float]]:
    """[[minute from start, level 0..1], ...]: today's doses added up, the highest point at 1."""
    raw = []
    for minute in range(0, span_min + 1, step):
        at = start + timedelta(minutes=minute)
        raw.append((minute, sum(pk_level((at - d).total_seconds() / 60) for d in dose_times)))
    top = max((level for _, level in raw), default=0.0)
    return [[minute, round(level / top, 4) if top > 0 else 0.0] for minute, level in raw]


def drug_label(drug: str) -> str:
    words = str(drug or "").replace("_", "-").split("-")
    return " ".join(w.upper() if len(w) <= 2 else w.capitalize() for w in words if w)


def parse_pk(summary: dict, now: datetime) -> dict:
    """telem-hub's day summary into the dose on board, its phase and a curve to draw."""
    pk = summary.get("pk") if isinstance(summary, dict) else None
    if not isinstance(pk, dict):
        raise ValueError("day summary has no pk block")
    doses = []
    for dose in pk.get("doses") or []:
        at = parse_iso(dose.get("at")) if isinstance(dose, dict) else None
        if at is not None:
            doses.append((at, dose))
    doses.sort(key=lambda d: d[0])
    none = {"active": False, "phase": "none", "label": "", "minutesToCliff": None, "nearCliff": False,
            "doseCount": len(doses), "curve": [], "nowMin": None, "cliffMin": None, "peakStartMin": None,
            "peakEndMin": None, "spanMin": PK_SPAN_MIN, "startLabel": "", "cliffLabel": ""}
    if not doses:
        return none
    at, dose = doses[-1]
    peak_start = parse_iso(dose.get("peak_start_at")) or at + timedelta(minutes=20)
    peak_end = parse_iso(dose.get("peak_end_at")) or at + timedelta(minutes=150)
    cliff = parse_iso(dose.get("trough_start_at")) or at + timedelta(minutes=160)
    trough_end = parse_iso(dose.get("trough_end_at")) or at + timedelta(minutes=270)
    if now < at or now >= trough_end:
        phase = "none"
    elif now < peak_start:
        phase = "onset"
    elif now < peak_end:
        phase = "peak"
    elif now < cliff:
        phase = "tapering"
    else:
        phase = "trough"
    label = drug_label(dose.get("drug")) or "Dose"
    label += f" · Dose {int(number(dose.get('dose_number'), len(doses)))}"
    if phase == "none":
        return dict(none, label=label)
    start = doses[0][0]
    span = int(math.ceil(((at - start).total_seconds() / 60 + PK_SPAN_MIN) / PK_STEP_MIN) * PK_STEP_MIN)
    minute = lambda t: round((t - start).total_seconds() / 60, 1)
    to_cliff = int(math.ceil((cliff - now).total_seconds() / 60))
    return {
        "active": True,
        "phase": phase,
        "label": label,
        "minutesToCliff": max(0, to_cliff),
        "nearCliff": 0 <= to_cliff <= PK_NEAR_CLIFF_MIN or phase == "tapering",
        "doseCount": len(doses),
        "curve": pk_curve([d[0] for d in doses], start, span),
        "nowMin": minute(now),
        "cliffMin": minute(cliff),
        "peakStartMin": minute(peak_start),
        "peakEndMin": minute(peak_end),
        "spanMin": span,
        "startLabel": pt_clock(start),
        "cliffLabel": pt_clock(cliff),
    }


def parse_focus(summary: dict) -> dict:
    desktop = summary.get("desktop") if isinstance(summary, dict) else None
    if not isinstance(desktop, dict) or not desktop.get("available"):
        raise ValueError("telem summary has no desktop block")
    totals = desktop.get("totals") or {}
    attention = desktop.get("attention") or {}
    return {
        "focusMinutes": int(round(number(totals.get("productive_minutes")))),
        "driftMinutes": int(round(number(totals.get("drift_and_off_task_minutes"), number(totals.get("drift_minutes"))))),
        "activeMinutes": int(round(number(totals.get("active_minutes")))),
        "switchesPerHour": int(round(number(attention.get("switches_per_active_hour")))),
    }


# -------------------------------------------------------------------- schedule

def day_bounds(now: datetime) -> tuple[datetime, datetime]:
    local = now.astimezone(PT)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(timezone.utc), (start + timedelta(days=1)).astimezone(timezone.utc)


def parse_schedule(payload, now: datetime) -> dict:
    """Today's remaining events in Pacific time, and the one the bar should name."""
    events = payload.get("events") if isinstance(payload, dict) else payload
    if not isinstance(events, list):
        raise ValueError("calendar answer has no events")
    day_start, day_end = day_bounds(now)
    seen = set()
    rows = []
    for event in events:
        if not isinstance(event, dict) or event.get("allDay") or str(event.get("status") or "") == "cancelled":
            continue
        start, end = parse_iso(event.get("startAt")), parse_iso(event.get("endAt"))
        if start is None or end is None or end <= now or start >= day_end or end <= day_start:
            continue
        title = str(event.get("title") or "(untitled)").strip()
        # The same meeting arrives once per calendar it was mirrored into.
        key = (title.lower(), start)
        if key in seen:
            continue
        seen.add(key)
        until = int(math.ceil((start - now).total_seconds() / 60))
        rows.append({
            "title": title,
            "start": pt_clock(start),
            "end": pt_clock(end),
            "startAt": start.isoformat().replace("+00:00", "Z"),
            "durationMin": max(0, int(round((end - start).total_seconds() / 60))),
            "minutesUntil": until,
            "inProgress": start <= now < end,
            "minutesLeft": max(0, int(math.ceil((end - now).total_seconds() / 60))),
            "soon": 0 < until <= NEXT_WINDOW_MIN,
        })
    rows.sort(key=lambda r: (r["startAt"], r["title"]))
    upcoming = next((r for r in rows if r["soon"]), None)
    current = next((r for r in rows if r["inProgress"]), None)
    chosen = upcoming or current
    nxt = None
    if chosen:
        nxt = dict(chosen, urgent=bool(chosen["inProgress"] or chosen["minutesUntil"] <= NEXT_SOON_MIN))
    return {"events": rows, "count": len(rows), "next": nxt}


# -------------------------------------------------------------------------- CI

def red_shares(jobs: list[dict]) -> dict:
    """org -> (failures, finished) over jobs that ran to success or failure."""
    out: dict = {}
    for job in jobs:
        if not isinstance(job, dict) or job.get("conclusion") not in ("success", "failure"):
            continue
        org = str(job.get("repo") or "").split("/")[0].lower()
        failed, total = out.get(org, (0, 0))
        out[org] = (failed + (job["conclusion"] == "failure"), total + 1)
    return out


def parse_ci(now_payload: dict, ours_jobs: list[dict] | None, github_jobs: list[dict] | None, now: datetime) -> dict:
    """The CI inspector's live snapshot and a sample of recent jobs into healthy or alert."""
    if not isinstance(now_payload, dict) or "jobs" not in now_payload:
        raise ValueError("ci-inspect now answer has no jobs")
    at = number(now_payload.get("at"), now.timestamp())
    alerts = []
    queued = []
    for job in now_payload.get("jobs") or []:
        if not isinstance(job, dict) or job.get("state") != "queued" or job.get("dry_run"):
            continue
        if job.get("origin") != "live" or job.get("runner") != "ours":
            continue
        if str(job.get("customer") or "").lower() in CI_OWN_ORGS:
            continue
        waited = at - number(job.get("queued_at"), at)
        if CI_QUEUED_ALERT_S < waited < CI_QUEUED_STALE_S:
            queued.append((waited, str(job.get("customer") or "")))
    queued.sort(reverse=True)
    if queued:
        count = len(queued)
        alerts.append({"kind": "queued",
                       "text": f"{count} customer job{'s' if count != 1 else ''} queued {short_duration(queued[0][0] / 60)}",
                       "customers": sorted({c for _, c in queued if c})})
    over = lambda rows: [r for r in rows or [] if isinstance(r, dict) and number(r.get("wait_s")) > CI_QUEUED_ALERT_S]
    stuck = over(now_payload.get("router_waiting"))
    if stuck:
        alerts.append({"kind": "router", "text": f"{len(stuck)} job{'s' if len(stuck) != 1 else ''} waiting on the router over 10m", "customers": []})
    short = over(now_payload.get("shortfalls"))
    if short:
        alerts.append({"kind": "shortfall", "text": f"{len(short)} job{'s' if len(short) != 1 else ''} with no machine over 10m", "customers": []})
    # Open meter alerts are the inspector's own list; named, but not what turns the section red.
    notes = []
    meter = now_payload.get("meter_alerts") or []
    if meter:
        notes.append(f"{len(meter)} open meter alert{'s' if len(meter) != 1 else ''}")

    sample = {"jobs": 0, "green": 0, "failed": 0, "windowMin": None, "pickupP50": None}
    if ours_jobs:
        finished = [j for j in ours_jobs if isinstance(j, dict) and j.get("conclusion") in ("success", "failure", "cancelled")]
        stamps = [number(j.get("completed_at") or j.get("queued_at"), None) for j in finished]
        stamps = [s for s in stamps if s]
        pickups = [number((j.get("queue") or {}).get("total"), None) for j in finished]
        pickups = [p for p in pickups if p is not None and p >= 0]
        sample = {
            "jobs": len(finished),
            "green": sum(1 for j in finished if j["conclusion"] == "success"),
            "failed": sum(1 for j in finished if j["conclusion"] == "failure"),
            "windowMin": int(round((max(stamps) - min(stamps)) / 60)) if len(stamps) > 1 else None,
            "pickupP50": round(statistics.median(pickups), 1) if pickups else None,
        }
        ours = red_shares(ours_jobs)
        base = red_shares(github_jobs or [])
        base_failed = sum(f for f, _ in base.values())
        base_total = sum(t for _, t in base.values())
        overall = base_failed / base_total if base_total else None
        for org, (failed, total) in sorted(ours.items()):
            if org in CI_OWN_ORGS or total < CI_RED_MIN_JOBS or failed < CI_RED_MIN_FAILURES:
                continue
            org_failed, org_total = base.get(org, (0, 0))
            baseline = org_failed / org_total if org_total >= CI_RED_MIN_JOBS else overall
            if baseline is None:
                continue
            if failed / total - baseline >= CI_RED_MARGIN:
                alerts.append({"kind": "red",
                               "text": f"{failed} of {total} red vs {round(100 * baseline)}% GH baseline",
                               "customers": [org]})

    stats = ""
    if sample["jobs"]:
        stats = f"{sample['jobs']} jobs"
        if sample["windowMin"]:
            stats += f" in {short_duration(sample['windowMin'])}"
        if sample["pickupP50"] is not None:
            stats += f" · pickup p50 {sample['pickupP50']:g}s"
    quiet = "all clear" + (" · " + stats if stats else "")
    kinds = {a["kind"] for a in alerts}
    pill = ""
    if alerts:
        if "queued" in kinds:
            pill = f"{len(queued)} queued"
        elif "red" in kinds:
            pill = "red"
        else:
            pill = f"{len(alerts)} alert{'s' if len(alerts) != 1 else ''}"
    return {
        "healthy": not alerts,
        "alerts": alerts,
        "pill": pill,
        "quiet": quiet,
        "stats": stats,
        "notes": notes,
        "sample": sample,
        "snapshotAgeS": max(0, int(now.timestamp() - at)),
        "web": ci_inspect_web(),
    }


# ---------------------------------------------------------------------- fetchers

def http_json(url: str, token_file: Path | None = None, timeout: float = HTTP_TIMEOUT):
    headers = {"Accept": "application/json"}
    if token_file is not None:
        headers["Authorization"] = "Bearer " + token_file.read_text(encoding="utf-8").strip()
    request = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def run_json(argv: list[str], timeout: float = CLI_TIMEOUT):
    done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    if done.returncode != 0:
        raise RuntimeError(f"{Path(argv[0]).name} exited {done.returncode}")
    return json.loads(done.stdout)


def telem(*args: str):
    binary = TELEM_BIN if Path(TELEM_BIN).exists() else (shutil.which("telem") or TELEM_BIN)
    return run_json([binary, *args])


def ci_inspect(*args: str, timeout: float = CLI_TIMEOUT):
    return run_json([CI_INSPECT_BIN, "--json", *args], timeout=timeout)


def ci_inspect_web() -> str:
    """Where the inspector serves its page: the folder of the shim's own source URL."""
    if CI_INSPECT_WEB:
        return CI_INSPECT_WEB
    source = os.environ.get("CI_INSPECT_URL", "")
    if not source:
        try:
            found = re.search(r"CI_INSPECT_URL:-([^}\"\s]+)", Path(CI_INSPECT_BIN).read_text(encoding="utf-8"))
            source = found.group(1) if found else ""
        except OSError:
            source = ""
    return source.rsplit("/", 1)[0] + "/" if source.count("/") >= 3 else ""


def describe(error: BaseException) -> str:
    """A short reason for the widget. Never the request, so never a token."""
    if isinstance(error, subprocess.TimeoutExpired):
        return "timed out"
    if isinstance(error, urllib.error.HTTPError):
        return f"HTTP {error.code}"
    if isinstance(error, urllib.error.URLError):
        reason = getattr(error, "reason", "")
        return "timed out" if "timed out" in str(reason) else "unreachable"
    if isinstance(error, (TimeoutError, sqlite3.OperationalError)):
        return "timed out" if isinstance(error, TimeoutError) else "database busy"
    if isinstance(error, FileNotFoundError):
        return "not found"
    if isinstance(error, json.JSONDecodeError):
        return "unreadable answer"
    if isinstance(error, (ValueError, RuntimeError)):
        return str(error)[:80]
    return type(error).__name__


class Feed:
    """Holds each section's last good data and builds the snapshot the shell reads."""

    def __init__(self, clock=lambda: datetime.now(timezone.utc)):
        self.clock = clock
        self.lock = threading.Lock()
        self.sections = {name: {"ok": False, "updatedAt": None, "checkedAt": None, "error": "starting", "data": None}
                         for name in CADENCE}
        self.verdicts: dict = {}
        self.gate = {"state": "locked", "remainingMinutes": None, "until": "", "label": "", "reason": ""}
        self.telem_kpi = None
        self.touches = None
        self.touches_at = 0.0
        self.ci_baseline = None
        self.ci_baseline_at = 0.0
        self.changed = threading.Event()

    # Each fetch returns the section's data or raises.
    def fetch_kpi(self):
        now = self.clock()
        kpi = None
        errors = []
        try:
            kpi = parse_kpi(http_json(CHECKIN_URL + "/api/ben/today"))
        except Exception as error:  # the gate below is still worth having
            errors.append("checkin " + describe(error))
        try:
            self.telem_kpi = telem("kpi", "--json")
        except Exception as error:
            errors.append("telem " + describe(error))
        if kpi is None and self.telem_kpi is None:
            raise RuntimeError("; ".join(errors))
        with self.lock:
            self.verdicts = parse_verdicts(self.telem_kpi)
            self.gate = parse_gate(self.telem_kpi, kpi, now)
        if kpi is None:
            previous = self.sections["kpi"]["data"]
            if previous is None:
                raise RuntimeError("; ".join(errors))
            kpi = {k: v for k, v in previous.items() if k not in ("gate", "partial")}
        return dict(kpi, gate=self.gate, partial="; ".join(errors))

    def fetch_t3(self):
        return read_t3(T3_DB, self.clock())

    def fetch_comms(self):
        now = self.clock()
        data = parse_comms_stats(http_json(COMMS_URL + "/api/v1/outbound/stats", COMMS_TOKEN))
        if time.monotonic() - self.touches_at >= TOUCHES_EVERY or self.touches is None:
            try:
                self.touches = http_json(COMMS_URL + "/api/v1/outbound/touches?limit=400", COMMS_TOKEN, timeout=6.0)
                self.touches_at = time.monotonic()
            except Exception:
                pass  # the counts above stand; the pace keeps its last reading
        sent = {"sentToday": None, "sent7dAvg": None}
        if self.touches is not None:
            try:
                sent = parse_comms_touches(self.touches, now)
            except ValueError:
                pass
        return dict(data, **sent)

    def fetch_pk(self):
        return parse_pk(http_json(TELEM_HUB_URL + "/api/v1/day-summary", TELEM_HUB_TOKEN), self.clock())

    def fetch_focus(self):
        return parse_focus(telem("summary", "--json"))

    def fetch_schedule(self):
        now = self.clock()
        start, end = day_bounds(now)
        query = urllib.parse.urlencode({"from": start.isoformat().replace("+00:00", "Z"),
                                        "to": end.isoformat().replace("+00:00", "Z")})
        return parse_schedule(http_json(COMMS_URL + "/api/v1/calendar/events?" + query, COMMS_TOKEN), now)

    def fetch_ci(self):
        now = self.clock()
        snapshot = ci_inspect("now")
        ours = None
        try:
            ours = (ci_inspect("jobs", "--runner", "ours", "--window", "1d", "--limit", "1000", timeout=6.0) or {}).get("jobs")
        except Exception:
            pass  # the live snapshot alone still answers "is anything stuck"
        if time.monotonic() - self.ci_baseline_at >= CI_BASELINE_EVERY or self.ci_baseline is None:
            try:
                self.ci_baseline = (ci_inspect("jobs", "--runner", "github", "--window", "7d", "--limit", "1000", timeout=6.0) or {}).get("jobs")
                self.ci_baseline_at = time.monotonic()
            except Exception:
                pass
        return parse_ci(snapshot, ours, self.ci_baseline, now)

    def poll(self, name: str) -> None:
        checked = time.time()
        try:
            data = getattr(self, "fetch_" + name)()
            with self.lock:
                self.sections[name] = {"ok": True, "updatedAt": checked, "checkedAt": checked, "error": "", "data": data}
        except Exception as error:
            with self.lock:
                self.sections[name] = dict(self.sections[name], ok=False, checkedAt=checked, error=describe(error))
        self.changed.set()

    def snapshot(self) -> dict:
        with self.lock:
            now = self.clock()
            out = {"generatedAt": time.time(), "clock": pt_clock(now)}
            for name, section in self.sections.items():
                data = section["data"]
                if name == "t3" and data is not None:
                    data = dict(classify_waiting(data["waiting"], self.verdicts, self.gate["state"]),
                                running=data["running"], runningTop=data["runningTop"], runningSub=data["runningSub"],
                                waitingCount=len(data["waiting"]), gate=self.gate["state"])
                out[name] = dict(data or {}, ok=section["ok"], updatedAt=section["updatedAt"],
                                 checkedAt=section["checkedAt"], error=section["error"], known=data is not None)
            return out


def emit(feed: Feed) -> None:
    sys.stdout.write(json.dumps(feed.snapshot(), ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def run_once(feed: Feed, pretty: bool) -> int:
    threads = [threading.Thread(target=feed.poll, args=(name,), daemon=True) for name in CADENCE]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    snapshot = feed.snapshot()
    print(json.dumps(snapshot, ensure_ascii=False, indent=2 if pretty else None))
    return 0 if all(snapshot[name]["ok"] for name in CADENCE) else 1


def run_forever(feed: Feed) -> int:
    wake = {name: threading.Event() for name in CADENCE}

    def loop(name: str) -> None:
        while True:
            feed.poll(name)
            wake[name].wait(CADENCE[name])
            wake[name].clear()

    for name in CADENCE:
        threading.Thread(target=loop, args=(name,), daemon=True, name="feed-" + name).start()

    last = 0.0
    while True:
        ready, _, _ = select.select([sys.stdin], [], [], 0.5)
        if ready:
            line = sys.stdin.readline()
            if line == "":
                return 0  # the shell closed the pipe
            try:
                command = json.loads(line)
            except json.JSONDecodeError:
                command = {}
            if isinstance(command, dict) and command.get("action") == "refresh":
                only = command.get("section")
                for name, event in wake.items():
                    if only in (None, "", name):
                        event.set()
        # A line a minute even when nothing changed, so the shell knows the feed is alive.
        if feed.changed.is_set() or time.monotonic() - last >= 60:
            feed.changed.clear()
            last = time.monotonic()
            try:
                emit(feed)
            except BrokenPipeError:
                return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--once", action="store_true", help="poll every source once, print one snapshot and exit")
    parser.add_argument("--pretty", action="store_true", help="indent the --once snapshot")
    args = parser.parse_args(argv)
    feed = Feed()
    return run_once(feed, args.pretty) if args.once else run_forever(feed)


if __name__ == "__main__":
    sys.exit(main())
