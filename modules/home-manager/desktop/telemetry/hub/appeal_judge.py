#!/usr/bin/env python3
"""LLM Judge + Automatic Day Replanner for morning wake-delay appeals.

Called by telem-hub (`POST /api/v1/wake-guard/appeal`) when Ben requests a
delay from the Grail Mobile ringing alarm screen instead of powering off his
phone. Evaluates:
  - Today's real calendar events (Comms Hub :8780 -> comms-calendar :8783)
  - Today's live KPI targets & remaining counts (Comms Hub :8780 -> checkin)
  - Recent 7-day appeal / sleep / meds markers from telem.sqlite
  - Ben's written reason + requested delay minutes

If DENIED -> returns concise denial reason; Grail keeps ringing.
If APPROVED -> clamps against hard meetings, updates today's Wake Guard
checkpoints, replaces today's `[Auto-Plan]` calendar blocks, logs a `wake-delay`
marker, resolves open watchdog alarms, and returns new Stage 1/Stage 2 alarm
times for Grail Mobile to schedule immediately.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable
from zoneinfo import ZoneInfo

import pk_summary
import wake_guard


PT_TZ = ZoneInfo("America/Los_Angeles")
AUTO_PLAN_PREFIX = "[Auto-Plan]"

DEFAULT_POOL_URL = os.environ.get("GRAPHIDE_POOL_URL", "http://127.0.0.1:8317/v1").rstrip("/")
DEFAULT_POOL_KEY_FILE = Path(os.environ.get("GRAPHIDE_POOL_KEY_FILE", "/etc/comms-hub/secrets/graphide-pool.key"))
DEFAULT_JUDGE_MODELS = ("claude-sonnet-5", "gpt-6-luna")


def _read_secret(env_var: str, path: Path) -> str:
    v = os.environ.get(env_var, "").strip()
    if v:
        return v
    try:
        if path.exists():
            return path.read_text(encoding="utf-8").strip()
    except Exception:
        pass
    return ""


def _parse_iso_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    s = str(raw).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=PT_TZ)
        return dt.astimezone(PT_TZ)
    except Exception:
        return None


def _parse_hhmm(hhmm: str | None) -> tuple[int, int] | None:
    if not hhmm:
        return None
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", str(hhmm))
    if not m:
        return None
    hh, mm = int(m.group(1)), int(m.group(2))
    if 0 <= hh <= 23 and 0 <= mm <= 59:
        return hh, mm
    return None


def _fmt_hhmm(dt: datetime) -> str:
    return dt.strftime("%H:%M")


def _is_hard_meeting(ev: dict[str, Any]) -> bool:
    """Distinguish real scheduled meetings from all-day banners or our own [Auto-Plan] blocks."""
    if ev.get("allDay"):
        return False
    status = str(ev.get("status") or "").lower()
    if status in ("cancelled", "declined"):
        return False
    title = str(ev.get("title") or "").strip()
    if not title or title.startswith(AUTO_PLAN_PREFIX):
        return False
    if title.lower().startswith("kpi sprint"):
        return False
    return True


def fetch_today_context(
    alarm_client: wake_guard.CommsHubAlarmClient,
    conn: sqlite3.Connection,
    day_key: str,
    now_ts: float,
) -> dict[str, Any]:
    y, m, d = [int(x) for x in day_key.split("-")]
    day_start = datetime(y, m, d, 0, 0, tzinfo=PT_TZ).astimezone(ZoneInfo("UTC")).isoformat().replace("+00:00", "Z")
    day_end = datetime(y, m, d, 23, 59, 59, tzinfo=PT_TZ).astimezone(ZoneInfo("UTC")).isoformat().replace("+00:00", "Z")
    qs = urllib.parse.urlencode({"from": day_start, "to": day_end})
    code, ev_res = alarm_client._call("GET", f"/api/v1/calendar/events?{qs}")
    raw_events = (ev_res.get("events") or []) if code == 200 and isinstance(ev_res, dict) else []

    hard_meetings: list[dict[str, Any]] = []
    auto_plan_ids: list[str] = []
    for ev in raw_events:
        title = str(ev.get("title") or "").strip()
        if title.startswith(AUTO_PLAN_PREFIX) and ev.get("id"):
            auto_plan_ids.append(str(ev["id"]))
        if not _is_hard_meeting(ev):
            continue
        st = _parse_iso_dt(ev.get("startAt") or ev.get("start"))
        en = _parse_iso_dt(ev.get("endAt") or ev.get("end"))
        if st is None:
            continue
        hard_meetings.append(
            {
                "id": str(ev.get("id") or ""),
                "title": title[:120],
                "start_pt": _fmt_hhmm(st),
                "end_pt": _fmt_hhmm(en) if en else "",
                "start_ts": st.timestamp(),
                "attendees_count": len(ev.get("attendees") or []),
            }
        )
    hard_meetings.sort(key=lambda x: x["start_ts"])

    c_code, kpi_res = alarm_client._call("GET", "/api/v1/checkin/state")
    kpi_items: list[dict[str, Any]] = []
    if c_code == 200 and isinstance(kpi_res, dict):
        ben = ((kpi_res.get("people") or {}).get("ben") or {})
        for it in (ben.get("items") or []):
            kpi_items.append(
                {
                    "id": it.get("id"),
                    "title": it.get("short") or it.get("title"),
                    "value": it.get("value", 0),
                    "target": it.get("target", 0),
                }
            )

    # Recent 3-day & 7-day appeals + markers.
    cutoff_3d = now_ts - 3 * 86400.0
    cutoff_7d = now_ts - 7 * 86400.0
    recent_appeals = [
        dict(r)
        for r in conn.execute(
            "SELECT day_key, requested_at, requested_minutes, reason, decision, granted_minutes FROM wake_guard_appeals WHERE requested_at >= ? ORDER BY requested_at DESC LIMIT 10",
            (cutoff_7d,),
        ).fetchall()
    ]
    approved_last_3d = sum(
        1 for a in recent_appeals if a.get("decision") == "approve" and float(a.get("requested_at") or 0) >= cutoff_3d
    )

    recent_markers = [
        dict(r)
        for r in conn.execute(
            "SELECT ts, tag, note FROM mobile_markers WHERE ts >= ? ORDER BY ts DESC LIMIT 12",
            (now_ts - 36 * 3600.0,),
        ).fetchall()
    ]

    return {
        "day_key": day_key,
        "now_pt": datetime.fromtimestamp(now_ts, tz=PT_TZ).strftime("%Y-%m-%d %H:%M PT (%A)"),
        "hard_meetings": hard_meetings,
        "auto_plan_ids": auto_plan_ids,
        "kpi_items": kpi_items,
        "approved_delays_last_3d": approved_last_3d,
        "recent_appeals": recent_appeals[:5],
        "recent_markers": [
            {
                "time_pt": datetime.fromtimestamp(float(m["ts"]), tz=PT_TZ).strftime("%m-%d %H:%M"),
                "tag": m["tag"],
                "note": m["note"],
            }
            for m in recent_markers
        ],
    }


def call_llm_judge(
    prompt_context: dict[str, Any],
    reason: str,
    requested_minutes: int,
    pool_url: str = DEFAULT_POOL_URL,
    pool_key_file: Path = DEFAULT_POOL_KEY_FILE,
) -> dict[str, Any]:
    api_key = _read_secret("GRAPHIDE_POOL_KEY", pool_key_file)
    if not api_key:
        raise RuntimeError("missing_graphide_pool_key")

    system_prompt = (
        "You are Ben's strict, pragmatic ADHD morning wake judge and day replanner. "
        "Ben has a morning alarm with a QR challenge so he does not sleep until noon. "
        "Instead of powering off his phone after a late night, he can submit a delay appeal to you.\n\n"
        "DECISION RULES:\n"
        "1. HARD CALENDAR RULE: Never approve a wake time that leaves less than 35 minutes before a real scheduled meeting. "
        "If his requested delay collides with a meeting, either counter-offer a shorter delay that leaves >=35m prep or DENY.\n"
        "2. ABUSE GUARD: If approved_delays_last_3d >= 2, DENY unless there is a clear acute illness or emergency.\n"
        "3. VAGUE/WEAK EXCUSES: If the reason is just 'tired', 'sleepy', 'don't want to get up', '5 more minutes', or blank -> DENY firmly.\n"
        "4. LEGITIMATE RECOVERY: If he had a genuine late night (e.g. poker/event/work/flight past 1 AM, illness) AND his morning calendar is open, "
        "APPROVE a bounded recovery delay (typically 45-120 minutes, never waking past 10:30 AM PT unless severe illness/2-4 AM bedtime) so he sleeps safely with his phone ON rather than powering off until noon.\n"
        "5. REPLANNING: Whenever you APPROVE, compute:\n"
        "   - new_meds_pt (HH:MM in 24h PT, 30m before new_wake_pt, or equal to new_wake_pt if granted_minutes <= 30)\n"
        "   - new_wake_pt (HH:MM in 24h PT)\n"
        "   - plan_blocks: 2 to 4 concrete non-overlapping calendar blocks for today after new_wake_pt, avoiding all hard_meetings, placing highest-priority KPI sprints (Cold Emails, Intros, Ads) inside the Adderall IR peak window (+30m to +150m after new_meds_pt).\n\n"
        "Return ONLY valid JSON matching this exact schema (no markdown fences, no em dashes):\n"
        "{\n"
        '  "decision": "approve" | "deny",\n'
        '  "granted_minutes": <int 0..180>,\n'
        '  "verdict_reason": "<1-2 crisp sentences explaining why and the concrete plan>",\n'
        '  "new_meds_pt": "HH:MM" | null,\n'
        '  "new_wake_pt": "HH:MM" | null,\n'
        '  "plan_blocks": [\n'
        '    {"start_pt": "HH:MM", "end_pt": "HH:MM", "title": "...", "description": "..."}\n'
        "  ]\n"
        "}"
    )

    user_payload = {
        "reason": reason,
        "requested_minutes": requested_minutes,
        "context": {
            "now_pt": prompt_context["now_pt"],
            "hard_meetings_today": [
                {"title": m["title"], "start_pt": m["start_pt"], "end_pt": m["end_pt"]}
                for m in prompt_context["hard_meetings"]
            ],
            "kpis_today": prompt_context["kpi_items"],
            "approved_delays_last_3d": prompt_context["approved_delays_last_3d"],
            "recent_appeals": prompt_context["recent_appeals"],
            "recent_markers": prompt_context["recent_markers"],
        },
    }

    last_err: Exception | None = None
    for model in DEFAULT_JUDGE_MODELS:
        req_body = {
            "model": model,
            "temperature": 0.2,
            "max_tokens": 700,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(user_payload)},
            ],
        }
        req = urllib.request.Request(
            f"{pool_url}/chat/completions",
            data=json.dumps(req_body).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=22) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
            content = str(((raw.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
            # Strip accidental markdown code fences.
            content = re.sub(r"^```(?:json)?\s*", "", content)
            content = re.sub(r"\s*```$", "", content)
            parsed = json.loads(content)
            if isinstance(parsed, dict) and parsed.get("decision") in ("approve", "deny"):
                parsed["model"] = model
                return parsed
        except Exception as exc:
            last_err = exc
            continue
    raise RuntimeError(f"llm_judge_failed: {last_err}")


def enforce_verdict_safety(
    raw_verdict: dict[str, Any],
    context: dict[str, Any],
    now_ts: float,
    requested_minutes: int,
) -> dict[str, Any]:
    """Deterministic guardrails so an LLM verdict can never schedule past a hard meeting."""
    now_pt = datetime.fromtimestamp(now_ts, tz=PT_TZ)
    decision = str(raw_verdict.get("decision") or "deny").strip().lower()
    reason_text = str(raw_verdict.get("verdict_reason") or "").strip()[:320]

    if decision != "approve":
        return {
            "decision": "deny",
            "granted_minutes": 0,
            "verdict_reason": reason_text or "Delay denied. Get vertical and scan your laptop QR.",
            "new_meds_pt": None,
            "new_wake_pt": None,
            "new_checkpoints_pt": [],
            "plan_blocks": [],
            "model": raw_verdict.get("model"),
        }

    granted = int(raw_verdict.get("granted_minutes") or requested_minutes or 60)
    granted = max(15, min(180, granted))
    wake_dt = now_pt + timedelta(minutes=granted)

    # Check if LLM gave an explicit new_wake_pt that is in the future today.
    parsed_wake = _parse_hhmm(raw_verdict.get("new_wake_pt"))
    if parsed_wake is not None:
        cand = now_pt.replace(hour=parsed_wake[0], minute=parsed_wake[1], second=0, microsecond=0)
        if now_pt + timedelta(minutes=10) <= cand <= now_pt + timedelta(minutes=195):
            wake_dt = cand
            granted = int(round((wake_dt - now_pt).total_seconds() / 60.0))

    # Hard meeting clamp: must wake >= 30m before next hard meeting starting after now_ts.
    upcoming_hard = [m for m in context.get("hard_meetings") or [] if float(m["start_ts"]) > now_ts]
    if upcoming_hard:
        first_m = upcoming_hard[0]
        latest_allowed = datetime.fromtimestamp(float(first_m["start_ts"]), tz=PT_TZ) - timedelta(minutes=30)
        if latest_allowed < now_pt + timedelta(minutes=15):
            return {
                "decision": "deny",
                "granted_minutes": 0,
                "verdict_reason": f"Denied: '{first_m['title']}' starts at {first_m['start_pt']} PT, leaving no safe sleep buffer. Get up now.",
                "new_meds_pt": None,
                "new_wake_pt": None,
                "new_checkpoints_pt": [],
                "plan_blocks": [],
                "model": raw_verdict.get("model"),
            }
        if wake_dt > latest_allowed:
            wake_dt = latest_allowed
            granted = max(15, int(round((wake_dt - now_pt).total_seconds() / 60.0)))
            reason_text = (
                f"Approved capped +{granted}m (wake {_fmt_hhmm(wake_dt)} PT to preserve 30m buffer before "
                f"'{first_m['title']}' at {first_m['start_pt']} PT). {reason_text}"
            )[:320]

    meds_dt = wake_dt - timedelta(minutes=30) if granted >= 45 else wake_dt
    if meds_dt < now_pt + timedelta(minutes=5):
        meds_dt = wake_dt

    checkpoints = [
        _fmt_hhmm(wake_dt + timedelta(minutes=30)),
        _fmt_hhmm(wake_dt + timedelta(minutes=45)),
        _fmt_hhmm(wake_dt + timedelta(minutes=60)),
    ]

    clean_blocks: list[dict[str, str]] = []
    for blk in (raw_verdict.get("plan_blocks") or [])[:5]:
        if not isinstance(blk, dict):
            continue
        st_hm = _parse_hhmm(blk.get("start_pt"))
        en_hm = _parse_hhmm(blk.get("end_pt"))
        title = str(blk.get("title") or "").strip()[:120]
        if st_hm and en_hm and title:
            st_str = f"{st_hm[0]:02d}:{st_hm[1]:02d}"
            en_str = f"{en_hm[0]:02d}:{en_hm[1]:02d}"
            if en_str > st_str:
                clean_blocks.append(
                    {
                        "start_pt": st_str,
                        "end_pt": en_str,
                        "title": title if title.startswith(AUTO_PLAN_PREFIX) else f"{AUTO_PLAN_PREFIX} {title}",
                        "description": str(blk.get("description") or "").strip()[:400],
                    }
                )

    return {
        "decision": "approve",
        "granted_minutes": granted,
        "verdict_reason": reason_text or f"Approved +{granted}m recovery. New wake {_fmt_hhmm(wake_dt)} PT.",
        "new_meds_pt": _fmt_hhmm(meds_dt),
        "new_wake_pt": _fmt_hhmm(wake_dt),
        "new_checkpoints_pt": checkpoints,
        "plan_blocks": clean_blocks,
        "model": raw_verdict.get("model"),
    }


def apply_approved_replan(
    conn: sqlite3.Connection,
    alarm_client: wake_guard.CommsHubAlarmClient,
    day_key: str,
    now_ts: float,
    reason: str,
    verdict: dict[str, Any],
    old_auto_plan_ids: list[str],
) -> dict[str, Any]:
    # 1. Save today-only Wake Guard checkpoint override (tomorrow stays normal).
    wake_guard.set_day_override(
        conn,
        day_key=day_key,
        checkpoints_pt=verdict["new_checkpoints_pt"],
        new_meds_pt=verdict["new_meds_pt"],
        new_wake_pt=verdict["new_wake_pt"],
        reason=reason,
        now_ts=now_ts,
    )

    # 2. Resolve any open wake-guard alarm windows on Comms Hub.
    resolved_windows = wake_guard.resolve_open_events(
        conn,
        day_key,
        now_ts,
        alarm_client.resolve_window,
        reason=f"appeal_approved:+{verdict['granted_minutes']}m",
    )

    # 3. Log `wake-delay` marker into mobile_markers so PK & daily-review stay accurate.
    marker_uid = f"appeal_{day_key}_{int(now_ts)}"
    note = f"+{verdict['granted_minutes']}m delay -> wake {verdict['new_wake_pt']} PT ({reason[:120]})"
    conn.execute(
        """
        INSERT OR REPLACE INTO mobile_markers (
            marker_uid, device_id, profile, ts, tag, note, lat, lon, received_at
        ) VALUES (?, 'wake-guard-judge', 'personal', ?, 'wake-delay', ?, NULL, NULL, ?)
        """,
        (marker_uid, now_ts, note[:300], now_ts),
    )
    conn.commit()

    # 4. Replace today's [Auto-Plan] blocks in comms-calendar via Comms Hub.
    for old_id in old_auto_plan_ids:
        alarm_client._call("DELETE", f"/api/v1/calendar/events/{urllib.parse.quote(old_id)}")

    created_events: list[dict[str, Any]] = []
    y, m, d = [int(x) for x in day_key.split("-")]
    for blk in verdict.get("plan_blocks") or []:
        st_hm = _parse_hhmm(blk["start_pt"])
        en_hm = _parse_hhmm(blk["end_pt"])
        if not st_hm or not en_hm:
            continue
        st_dt = datetime(y, m, d, st_hm[0], st_hm[1], tzinfo=PT_TZ)
        en_dt = datetime(y, m, d, en_hm[0], en_hm[1], tzinfo=PT_TZ)
        code, res = alarm_client._call(
            "POST",
            "/api/v1/calendar/events",
            {
                "title": blk["title"],
                "startAt": st_dt.isoformat(),
                "endAt": en_dt.isoformat(),
                "description": blk.get("description") or f"Replanned after approved +{verdict['granted_minutes']}m recovery delay.",
                "timezone": "America/Los_Angeles",
                "reminderMinutes": [5],
            },
        )
        if code in (200, 201):
            created_events.append({"id": res.get("id"), "title": blk["title"], "start_pt": blk["start_pt"], "end_pt": blk["end_pt"]})

    return {
        "resolved_windows": resolved_windows,
        "created_events": created_events,
    }


def process_appeal(
    conn: sqlite3.Connection,
    alarm_client: wake_guard.CommsHubAlarmClient,
    body: dict[str, Any],
    now_ts: float | None = None,
    judge_fn: Callable[[dict[str, Any], str, int], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    now = float(now_ts if now_ts is not None else time.time())
    reason = str(body.get("reason") or "").strip()[:500]
    requested_minutes = max(15, min(180, int(body.get("requested_minutes") or body.get("requestedMinutes") or 60)))
    day_key = pk_summary.waking_day_key(now)

    if len(reason) < 4:
        return {
            "ok": True,
            "decision": "deny",
            "granted_minutes": 0,
            "verdict_reason": "Denied: provide a concrete reason for requesting a delay.",
            "new_meds_pt": None,
            "new_wake_pt": None,
            "new_checkpoints_pt": [],
            "plan_blocks": [],
        }

    context = fetch_today_context(alarm_client, conn, day_key, now)
    raw = (judge_fn or call_llm_judge)(context, reason, requested_minutes)
    verdict = enforce_verdict_safety(raw, context, now, requested_minutes)

    conn.execute(
        """
        INSERT INTO wake_guard_appeals (
            day_key, requested_at, requested_minutes, reason, decision,
            granted_minutes, verdict_reason, new_meds_pt, new_wake_pt, plan_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            day_key,
            now,
            requested_minutes,
            reason,
            verdict["decision"],
            verdict["granted_minutes"],
            verdict["verdict_reason"],
            verdict["new_meds_pt"],
            verdict["new_wake_pt"],
            json.dumps(verdict["plan_blocks"]),
        ),
    )
    conn.commit()

    applied: dict[str, Any] = {"resolved_windows": [], "created_events": []}
    if verdict["decision"] == "approve":
        applied = apply_approved_replan(
            conn,
            alarm_client,
            day_key,
            now,
            reason,
            verdict,
            context.get("auto_plan_ids") or [],
        )

    return {
        "ok": True,
        "day_key": day_key,
        **verdict,
        "resolved_windows": applied["resolved_windows"],
        "created_events": applied["created_events"],
    }
