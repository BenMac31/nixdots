#!/usr/bin/env python3
"""Live KPI gate state, xiaserver/checkin poller, and sanctioned T3 thread classifier.

KPI truth comes directly from https://xiaserver.prairiedog-galaxy.ts.net/checkin/api/ben/today:
  unlocked = free_for_day || free_for_week || manual_unlock_for_today

Thread classification uses:
  1. Manual human overrides (`kpi_gate_overrides` in triage.sqlite)
  2. Option A verdicts from T3's own `generateThreadTitle` (POST /api/kpi-gate/verdict)
  3. Deterministic Tier 1 fast rules + parent-thread inheritance for subagents
  4. Sanctioned `codex exec --model gpt-6-luna --output-schema` async fallback
     (for pre-existing threads, linked cloud threads, or mid-thread topic pivots)
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

import triage


PT_TZ = ZoneInfo("America/Los_Angeles")
VALID_VERDICTS = ("allow_kpi", "allow_urgent_fire", "gate_defer")

DEFAULT_CHECKIN_URL = os.environ.get(
    "TELEM_CHECKIN_URL",
    "https://xiaserver.prairiedog-galaxy.ts.net/checkin",
).rstrip("/")
DEFAULT_T3_DB = Path(os.environ.get("TELEM_T3_DB", str(Path.home() / ".t3/userdata/statev2.sqlite")))

# Fast deterministic gate rules for unmistakable non-KPI workspaces/topics.
# Any explicit urgent/outreach/customer keyword overrides Tier 1 so Tier 2 judges by content.
URGENT_OR_KPI_HINTS = (
    "outbound",
    "outreach",
    "cold email",
    "bookface",
    "investor",
    "fundrais",
    "warm intro",
    "yc alum",
    "batchmate",
    "referral",
    "customer",
    "prod outage",
    "production down",
    "runners down",
    "ci is down",
    "p0",
    "urgent",
    "fire",
    "billing",
    "stripe",
    "onboard",
    "torus",
    "volaren",
    "contably",
    "contour",
    "versine",
    "shorebird",
    "demo call",
    "demo day",
    "ads",
    "reddit ads",
    "x ads",
)

TIER1_DEFER_PROJECTS = (
    "mic",
    "nixos",
    "nixdots",
    "securicats",
    "graphy-chan",
    "beatsaber",
)

TIER1_DEFER_HINTS = (
    "/projects/mic",
    "projects/mic",
    "/home/greencheetah/nixos",
    "~/nixos",
    "nixdots",
    "nixos flake",
    "home-manager",
    "hyprland",
    "quickshell",
    "vim-composer",
    "personal telemetry",
    "securicats",
    "beat saber",
    "beatsaber",
    "quest modding",
    "graphy-chan",
    "orbis",
    "deeptime",
    "balatro",
)


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _today_pt() -> str:
    return datetime.now(PT_TZ).strftime("%Y-%m-%d")


def open_gate_db(db_path: Path = triage.DEFAULT_TRIAGE_DB) -> sqlite3.Connection:
    conn = triage.open_triage_db(db_path)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS kpi_gate_verdicts (
            thread_id TEXT PRIMARY KEY,
            environment_id TEXT NOT NULL DEFAULT '',
            project TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL DEFAULT '',
            prompt_count INTEGER NOT NULL DEFAULT 0,
            kpi_date TEXT NOT NULL DEFAULT '',
            goals_hash TEXT NOT NULL DEFAULT '',
            verdict TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT '',
            model TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS kpi_gate_overrides (
            thread_id TEXT PRIMARY KEY,
            verdict TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS kpi_gate_unlocks (
            date TEXT PRIMARY KEY,
            reason TEXT NOT NULL DEFAULT '',
            unlocked_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS kpi_gate_pauses (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            mode TEXT NOT NULL DEFAULT 'timed',
            label TEXT NOT NULL DEFAULT '',
            reason TEXT NOT NULL DEFAULT '',
            unlocked_at TEXT NOT NULL,
            expires_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.commit()
    return conn


def fetch_checkin_today(base_url: str = DEFAULT_CHECKIN_URL, timeout: float = 5.0) -> dict | None:
    url = f"{base_url.rstrip('/')}/api/state"
    req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        if not isinstance(raw, dict):
            return None
        ben = (raw.get("people") or {}).get("ben")
        if not isinstance(ben, dict):
            return None
        items_raw = ben.get("items") or []
        items = []
        for it in items_raw:
            if not isinstance(it, dict):
                continue
            items.append({
                "id": str(it.get("id") or ""),
                "short": str(it.get("short") or it.get("title") or ""),
                "title": str(it.get("title") or it.get("short") or ""),
                "detail": str(it.get("detail") or ""),
                "unit": str(it.get("unit") or ""),
                "lane": str(it.get("lane") or ""),
                "daily_target": it.get("daily_target"),
                "weekly_target": it.get("weekly_target"),
                "value": it.get("value"),
                "week_total": it.get("week_total"),
                "done": bool(it.get("done")),
            })
        return {
            "available": True,
            "date": str(ben.get("date") or raw.get("today") or _today_pt()),
            "free_for_day": bool(ben.get("free_for_day")),
            "free_for_week": bool(ben.get("free_for_week")),
            "all_done": bool(ben.get("all_done")),
            "items": items,
            "checkin_url": base_url.rstrip("/"),
            "fetched_at": _utc_iso(),
        }
    except Exception:
        return None


_DURATION_TOKEN_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(w|wk|wks|week|weeks|d|day|days|h|hr|hrs|hour|hours|m|min|mins|minute|minutes|s|sec|secs|second|seconds)(?![a-zA-Z])",
    re.IGNORECASE,
)
_CLOCK_TIME_RE = re.compile(r"^(?:until\s+|@)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?$", re.IGNORECASE)

_UNIT_SECONDS = {
    "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
    "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
    "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
    "d": 86400, "day": 86400, "days": 86400,
    "w": 604800, "wk": 604800, "wks": 604800, "week": 604800, "weeks": 604800,
}

_FRIENDLY_DURATION_ALIASES = {
    "hour": "1h",
    "an hour": "1h",
    "day": "1d",
    "a day": "1d",
    "week": "1w",
    "a week": "1w",
}


def _parse_utc_iso(ts: str) -> datetime | None:
    s = str(ts or "").strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def format_duration_label(total_seconds: int) -> str:
    sec = max(1, int(total_seconds))
    if sec % 604800 == 0:
        w = sec // 604800
        return f"{w}w"
    if sec % 86400 == 0:
        d = sec // 86400
        return f"{d}d"
    days, rem = divmod(sec, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if mins and not days:
        parts.append(f"{mins}m")
    if not parts:
        return f"{sec}s"
    return " ".join(parts)


def format_remaining(remaining_seconds: int | None) -> str:
    if remaining_seconds is None:
        return "manual"
    sec = max(0, int(remaining_seconds))
    if sec < 60:
        return "<1m"
    mins_total = (sec + 59) // 60
    if mins_total < 60:
        return f"{mins_total}m"
    hours_total, mins = divmod(mins_total, 60)
    if hours_total < 24:
        return f"{hours_total}h {mins}m" if mins else f"{hours_total}h"
    days, hours = divmod(hours_total, 24)
    return f"{days}d {hours}h" if hours else f"{days}d"


def format_pt_time(dt_utc: datetime, now_utc: datetime | None = None) -> str:
    now_ref = (now_utc or datetime.now(timezone.utc)).astimezone(PT_TZ)
    dt_pt = dt_utc.astimezone(PT_TZ)
    hour12 = dt_pt.hour % 12 or 12
    ampm = "AM" if dt_pt.hour < 12 else "PM"
    clock = f"{hour12}:{dt_pt.minute:02d} {ampm} PT"
    day_diff = (dt_pt.date() - now_ref.date()).days
    if day_diff == 0:
        return clock
    if day_diff == 1:
        if dt_pt.hour == 0 and dt_pt.minute == 0:
            return "Midnight PT"
        return f"Tomorrow {clock}"
    return f"{dt_pt.strftime('%a %b')} {dt_pt.day}, {clock}"


def parse_override_duration(
    duration: str | None = None,
    *,
    minutes: float | None = None,
    seconds: float | None = None,
    now_utc: datetime | None = None,
) -> dict:
    """Parse a timed override duration into mode, label, and expires_at (UTC datetime or None)."""
    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    now_pt = now.astimezone(PT_TZ)

    if seconds is not None or minutes is not None:
        raw_sec = float(seconds) if seconds is not None else float(minutes) * 60.0
        total_sec = int(round(raw_sec))
        if total_sec <= 0 or total_sec > 365 * 86400:
            raise ValueError("Override duration must be between 1 second and 365 days.")
        exp = now + timedelta(seconds=total_sec)
        return {
            "mode": "timed",
            "label": format_duration_label(total_sec),
            "expires_dt": exp,
        }

    spec_raw = str(duration if duration is not None else "today").strip()
    spec = re.sub(r"\s+", " ", spec_raw.lower())
    if not spec:
        spec = "today"
    spec = _FRIENDLY_DURATION_ALIASES.get(spec, spec)

    if spec in ("forever", "indefinite", "permanent", "off", "manual", "until-lock", "until_lock", "until-reenabled", "until re-enabled", "none"):
        return {
            "mode": "indefinite",
            "label": "until re-enabled",
            "expires_dt": None,
        }

    if spec in ("today", "eod", "rest-of-day", "rest_of_day", "rest of day", "rest of today", "tonight", "until tomorrow", "until-tomorrow"):
        next_day_pt = (now_pt + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return {
            "mode": "today",
            "label": "rest of today",
            "expires_dt": next_day_pt.astimezone(timezone.utc),
        }

    if spec in ("this-week", "this_week", "eow", "rest-of-week", "rest_of_week", "rest of week"):
        days_ahead = 7 - now_pt.weekday()
        next_mon_pt = (now_pt + timedelta(days=days_ahead)).replace(hour=0, minute=0, second=0, microsecond=0)
        return {
            "mode": "timed",
            "label": "rest of week",
            "expires_dt": next_mon_pt.astimezone(timezone.utc),
        }

    # Compound/simple duration tokens, e.g. "30m", "1h", "1h30m", "2d", "1.5h", "2 hours".
    stripped = re.sub(r"^(?:for\s+)", "", spec)
    matches = list(_DURATION_TOKEN_RE.finditer(stripped))
    if matches:
        # Ensure the whole string consists only of duration tokens and whitespace/commas/and.
        rem = _DURATION_TOKEN_RE.sub("", stripped)
        rem = re.sub(r"[\s,+]|and", "", rem)
        if not rem:
            total = 0.0
            for m in matches:
                val = float(m.group(1))
                unit = m.group(2).lower()
                total += val * _UNIT_SECONDS[unit]
            total_sec = int(round(total))
            if total_sec <= 0 or total_sec > 365 * 86400:
                raise ValueError("Override duration must be between 1 second and 365 days.")
            exp = now + timedelta(seconds=total_sec)
            return {
                "mode": "timed",
                "label": format_duration_label(total_sec),
                "expires_dt": exp,
            }

    # PT wall-clock time, e.g. "until 5pm", "until 17:30", "6:30pm".
    cm = _CLOCK_TIME_RE.match(spec)
    if cm and (cm.group(2) is not None or cm.group(3) is not None):
        hh = int(cm.group(1))
        mm = int(cm.group(2) or 0)
        ampm = (cm.group(3) or "").lower()
        if mm > 59:
            raise ValueError(f"Invalid clock time: {duration!r}")
        if ampm:
            if hh < 1 or hh > 12:
                raise ValueError(f"Invalid 12-hour clock time: {duration!r}")
            if ampm == "pm" and hh != 12:
                hh += 12
            elif ampm == "am" and hh == 12:
                hh = 0
        elif hh > 23:
            raise ValueError(f"Invalid 24-hour clock time: {duration!r}")
        target_pt = now_pt.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if target_pt <= now_pt:
            target_pt += timedelta(days=1)
        exp = target_pt.astimezone(timezone.utc)
        return {
            "mode": "timed",
            "label": f"until {format_pt_time(exp, now)}",
            "expires_dt": exp,
        }

    # Explicit ISO timestamp.
    iso_dt = _parse_utc_iso(spec_raw)
    if iso_dt is not None:
        if iso_dt <= now:
            raise ValueError("Override expiration timestamp must be in the future.")
        return {
            "mode": "timed",
            "label": f"until {format_pt_time(iso_dt, now)}",
            "expires_dt": iso_dt,
        }

    raise ValueError(
        f"Unrecognized override duration: {duration!r}. "
        "Examples: 30m, 1h, 2h, 4h, today, 1d, 3d, 1w, until 5pm, forever."
    )


def _format_unlock_record(
    *,
    mode: str,
    label: str,
    reason: str,
    unlocked_at: str,
    expires_dt: datetime | None,
    now_utc: datetime,
    date_str: str | None = None,
) -> dict:
    day = date_str or now_utc.astimezone(PT_TZ).strftime("%Y-%m-%d")
    if expires_dt is None:
        return {
            "active": True,
            "date": day,
            "mode": mode or "indefinite",
            "label": label or "until re-enabled",
            "reason": reason,
            "unlocked_at": unlocked_at,
            "expires_at": None,
            "expires_at_pt": None,
            "remaining_seconds": None,
            "remaining_label": "manual",
        }
    rem_sec = max(1, int((expires_dt - now_utc).total_seconds()))
    exp_iso = expires_dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return {
        "active": True,
        "date": day,
        "mode": mode or "timed",
        "label": label or format_duration_label(rem_sec),
        "reason": reason,
        "unlocked_at": unlocked_at,
        "expires_at": exp_iso,
        "expires_at_pt": format_pt_time(expires_dt, now_utc),
        "remaining_seconds": rem_sec,
        "remaining_label": format_remaining(rem_sec),
    }


def get_manual_unlock(
    date_str: str | None = None,
    db_path: Path = triage.DEFAULT_TRIAGE_DB,
    *,
    now_utc: datetime | None = None,
) -> dict | None:
    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    day = date_str or now.astimezone(PT_TZ).strftime("%Y-%m-%d")
    conn = open_gate_db(db_path)
    try:
        pause = conn.execute(
            "SELECT mode, label, reason, unlocked_at, expires_at FROM kpi_gate_pauses WHERE id = 1"
        ).fetchone()
        if pause is not None:
            exp_raw = str(pause["expires_at"] or "").strip()
            if not exp_raw:
                return _format_unlock_record(
                    mode=str(pause["mode"] or "indefinite"),
                    label=str(pause["label"] or "until re-enabled"),
                    reason=str(pause["reason"] or ""),
                    unlocked_at=str(pause["unlocked_at"] or ""),
                    expires_dt=None,
                    now_utc=now,
                    date_str=day,
                )
            exp_dt = _parse_utc_iso(exp_raw)
            if exp_dt is not None and exp_dt > now:
                return _format_unlock_record(
                    mode=str(pause["mode"] or "timed"),
                    label=str(pause["label"] or ""),
                    reason=str(pause["reason"] or ""),
                    unlocked_at=str(pause["unlocked_at"] or ""),
                    expires_dt=exp_dt,
                    now_utc=now,
                    date_str=day,
                )
            # Expired pause: clean it up lazily.
            conn.execute("DELETE FROM kpi_gate_pauses WHERE id = 1")
            conn.commit()

        # Legacy per-day unlock table fallback.
        row = conn.execute(
            "SELECT date, reason, unlocked_at FROM kpi_gate_unlocks WHERE date = ?",
            (day,),
        ).fetchone()
        if row is not None:
            try:
                y, m, d = (int(p) for p in str(row["date"]).split("-"))
                exp_dt = (datetime(y, m, d, tzinfo=PT_TZ) + timedelta(days=1)).astimezone(timezone.utc)
            except Exception:
                exp_dt = (now.astimezone(PT_TZ) + timedelta(days=1)).replace(
                    hour=0, minute=0, second=0, microsecond=0
                ).astimezone(timezone.utc)
            if exp_dt > now:
                return _format_unlock_record(
                    mode="today",
                    label="rest of today",
                    reason=str(row["reason"] or ""),
                    unlocked_at=str(row["unlocked_at"] or ""),
                    expires_dt=exp_dt,
                    now_utc=now,
                    date_str=str(row["date"]),
                )
        return None
    finally:
        conn.close()


def set_manual_unlock(
    reason: str = "",
    date_str: str | None = None,
    db_path: Path = triage.DEFAULT_TRIAGE_DB,
    *,
    duration: str | None = None,
    minutes: float | None = None,
    seconds: float | None = None,
    now_utc: datetime | None = None,
) -> dict:
    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    now_iso = now.isoformat().replace("+00:00", "Z")
    day = date_str or now.astimezone(PT_TZ).strftime("%Y-%m-%d")

    if duration is None and minutes is None and seconds is None and date_str is not None:
        # Backwards-compatible explicit date unlock.
        y, m, d = (int(p) for p in date_str.split("-"))
        parsed = {
            "mode": "today",
            "label": f"date {date_str}",
            "expires_dt": (datetime(y, m, d, tzinfo=PT_TZ) + timedelta(days=1)).astimezone(timezone.utc),
        }
    else:
        parsed = parse_override_duration(
            duration=duration,
            minutes=minutes,
            seconds=seconds,
            now_utc=now,
        )

    exp_dt = parsed["expires_dt"]
    exp_iso = exp_dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if exp_dt is not None else ""
    label = parsed["label"]
    mode = parsed["mode"]
    clean_reason = (reason or f"Manual override ({label})").strip()[:200]

    conn = open_gate_db(db_path)
    try:
        conn.execute(
            """
            INSERT INTO kpi_gate_pauses (id, mode, label, reason, unlocked_at, expires_at)
            VALUES (1, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                mode = excluded.mode,
                label = excluded.label,
                reason = excluded.reason,
                unlocked_at = excluded.unlocked_at,
                expires_at = excluded.expires_at
            """,
            (mode, label, clean_reason, now_iso, exp_iso),
        )
        conn.execute("DELETE FROM kpi_gate_unlocks")
        conn.commit()
    finally:
        conn.close()

    return _format_unlock_record(
        mode=mode,
        label=label,
        reason=clean_reason,
        unlocked_at=now_iso,
        expires_dt=exp_dt,
        now_utc=now,
        date_str=day,
    )


def clear_manual_unlock(date_str: str | None = None, db_path: Path = triage.DEFAULT_TRIAGE_DB) -> bool:
    conn = open_gate_db(db_path)
    try:
        cur1 = conn.execute("DELETE FROM kpi_gate_pauses WHERE id = 1")
        if date_str is not None:
            cur2 = conn.execute("DELETE FROM kpi_gate_unlocks WHERE date = ?", (date_str,))
        else:
            cur2 = conn.execute("DELETE FROM kpi_gate_unlocks")
        conn.commit()
        return (cur1.rowcount + cur2.rowcount) > 0
    finally:
        conn.close()


def normalize_verdict(raw: str | None) -> str | None:
    if not raw:
        return None
    v = str(raw).strip().lower().replace("-", "_").replace(" ", "_")
    if v in VALID_VERDICTS:
        return v
    if v in ("allow", "kpi", "critical"):
        return "allow_kpi"
    if v in ("fire", "urgent", "urgent_fire"):
        return "allow_urgent_fire"
    if v in ("gate", "defer", "snooze", "tangential", "off_task", "drift"):
        return "gate_defer"
    return None


def record_verdict(
    thread_id: str,
    verdict: str,
    *,
    reason: str = "",
    source: str = "t3-title",
    model: str = "",
    environment_id: str = "",
    project: str = "",
    title: str = "",
    prompt_count: int = 0,
    kpi_date: str | None = None,
    goals_hash: str = "",
    db_path: Path = triage.DEFAULT_TRIAGE_DB,
) -> dict:
    tid = str(thread_id or "").strip()
    norm = normalize_verdict(verdict)
    if not tid or not norm:
        raise ValueError(f"Invalid thread_id ({thread_id!r}) or verdict ({verdict!r})")
    now = _utc_iso()
    day = kpi_date or _today_pt()
    clean_reason = str(reason or "").strip()[:160]
    conn = open_gate_db(db_path)
    try:
        conn.execute(
            """
            INSERT INTO kpi_gate_verdicts (
                thread_id, environment_id, project, title, prompt_count,
                kpi_date, goals_hash, verdict, reason, source, model, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(thread_id) DO UPDATE SET
                environment_id = CASE WHEN excluded.environment_id <> '' THEN excluded.environment_id ELSE kpi_gate_verdicts.environment_id END,
                project = CASE WHEN excluded.project <> '' THEN excluded.project ELSE kpi_gate_verdicts.project END,
                title = CASE WHEN excluded.title <> '' THEN excluded.title ELSE kpi_gate_verdicts.title END,
                prompt_count = MAX(kpi_gate_verdicts.prompt_count, excluded.prompt_count),
                kpi_date = excluded.kpi_date,
                goals_hash = CASE WHEN excluded.goals_hash <> '' THEN excluded.goals_hash ELSE kpi_gate_verdicts.goals_hash END,
                verdict = excluded.verdict,
                reason = excluded.reason,
                source = excluded.source,
                model = excluded.model,
                updated_at = excluded.updated_at
            """,
            (
                tid,
                str(environment_id or "").strip(),
                str(project or "").strip()[:120],
                str(title or "").strip()[:160],
                max(0, int(prompt_count or 0)),
                day,
                str(goals_hash or "")[:32],
                norm,
                clean_reason,
                str(source or "t3-title")[:32],
                str(model or "")[:64],
                now,
            ),
        )
        conn.commit()
        return {
            "thread_id": tid,
            "verdict": norm,
            "gated": norm == "gate_defer",
            "reason": clean_reason,
            "source": source,
            "model": model,
            "prompt_count": max(0, int(prompt_count or 0)),
            "updated_at": now,
        }
    finally:
        conn.close()


def set_kpi_override(
    thread_id: str,
    verdict: str,
    note: str = "",
    db_path: Path = triage.DEFAULT_TRIAGE_DB,
) -> dict:
    tid = str(thread_id or "").strip()
    if not tid:
        raise ValueError("thread_id is required")
    raw = str(verdict or "").strip().lower()
    conn = open_gate_db(db_path)
    try:
        if raw in ("clear", "reset", "none", "auto"):
            conn.execute("DELETE FROM kpi_gate_overrides WHERE thread_id = ?", (tid,))
            conn.commit()
            return {"thread_id": tid, "cleared": True}
        norm = normalize_verdict(raw)
        if not norm:
            raise ValueError(f"Invalid verdict {verdict!r}. Use allow_kpi, allow_urgent_fire, gate_defer, or clear.")
        now = _utc_iso()
        clean_note = str(note or "").strip()[:160]
        conn.execute(
            """
            INSERT INTO kpi_gate_overrides (thread_id, verdict, note, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(thread_id) DO UPDATE SET
                verdict = excluded.verdict,
                note = excluded.note,
                updated_at = excluded.updated_at
            """,
            (tid, norm, clean_note, now),
        )
        # Keep telem audit overrides in sync for the same thread.
        audit_bucket = "critical" if norm in ("allow_kpi", "allow_urgent_fire") else "tangential"
        conn.execute(
            """
            INSERT INTO triage_overrides (unit_id, bucket, note, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(unit_id) DO UPDATE SET
                bucket = excluded.bucket,
                note = excluded.note,
                updated_at = excluded.updated_at
            """,
            (f"t3:{tid}", audit_bucket, clean_note or f"KPI gate override ({norm})", now),
        )
        conn.commit()
        return {
            "thread_id": tid,
            "verdict": norm,
            "gated": norm == "gate_defer",
            "note": clean_note,
            "updated_at": now,
        }
    finally:
        conn.close()


def build_prompt_context(
    kpi_snapshot: dict | None,
    db_path: Path = triage.DEFAULT_TRIAGE_DB,
    goals_path: Path = triage.DEFAULT_GOALS_FILE,
) -> dict:
    """Compact rubric text injected into T3's generateThreadTitle and codex fallback."""
    goals_text, goals_hash = triage.load_goals(goals_path)
    lines = [
        "Ben's daily KPI gate rubric (default to gate_defer unless clearly allow_kpi or allow_urgent_fire):",
        "- allow_kpi: Directly advances or unblocks TODAY's KPI quotas below (e.g., cold outbound email drafting/trimming/sending, prospect briefs, warm investor referrals, YC alum intros, ads/social actions, or fixing an outage blocking today's outbound sends right now).",
        "- allow_urgent_fire: Active P0/P1 paying-customer CI breakage, production outage, urgent customer unblocker, or time-sensitive investor/demo/billing/legal matter due today.",
        "- gate_defer: Everything else! General engineering features, refactors, NixOS/desktop/T3/Comms Hub/telemetry polish (even if useful later), speculative infra, personal side projects (mic, Beat Saber, SecuriCats, etc.), curiosity research, or model benchmarks.",
    ]
    kpi_date = _today_pt()
    if isinstance(kpi_snapshot, dict) and kpi_snapshot.get("items"):
        kpi_date = str(kpi_snapshot.get("date") or kpi_date)
        lines.append("")
        lines.append(f"Today's live KPIs ({kpi_date}):")
        for it in kpi_snapshot["items"]:
            short = it.get("short") or it.get("id")
            val = it.get("value")
            val_s = "?" if val is None else str(val)
            dt = it.get("daily_target")
            detail = (it.get("detail") or "").strip()
            if len(detail) > 220:
                detail = detail[:217] + "..."
            lines.append(f"- {short} ({val_s}/{dt} {it.get('unit') or ''}, {it.get('lane') or ''}): {detail}")

    conn = open_gate_db(db_path)
    try:
        ovs = conn.execute(
            "SELECT thread_id, verdict, note FROM kpi_gate_overrides ORDER BY updated_at DESC LIMIT 8"
        ).fetchall()
        if ovs:
            lines.append("")
            lines.append("Recent human calibration overrides:")
            for r in ovs:
                note_part = f" ({r['note']})" if r["note"] else ""
                lines.append(f"- {r['thread_id']} => {r['verdict']}{note_part}")
    finally:
        conn.close()

    # Include top P0 summary from goals.md (clipped so prompt stays compact).
    compact_goals = goals_text.strip()[:900]
    if compact_goals:
        lines.append("")
        lines.append("Strategic goals reference:")
        lines.append(compact_goals)

    text = "\n".join(lines)
    ctx_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    return {
        "text": text,
        "kpiDate": kpi_date,
        "goalsHash": goals_hash,
        "contextHash": ctx_hash,
    }


def tier1_gate_classify(project: str, title: str, prompts: list[str] | None = None) -> dict | None:
    proj = str(project or "").strip().lower()
    tit = str(title or "").strip().lower()
    ptext = " ".join(str(p or "") for p in (prompts or [])[:3]).lower()
    blob = f"{proj} {tit} {ptext}"

    has_urgent_or_kpi = any(k in blob for k in URGENT_OR_KPI_HINTS)

    # Clear personal / local desktop infra workspaces with no customer/KPI signal -> instant gate_defer.
    if not has_urgent_or_kpi:
        if proj in TIER1_DEFER_PROJECTS or any(h in blob for h in TIER1_DEFER_HINTS):
            return {
                "verdict": "gate_defer",
                "reason": f"Non-KPI workspace/infra topic ({project or title[:40] or 'local infra'})",
                "source": "tier1",
                "model": "",
            }
    return None


def classify_with_codex(
    *,
    thread_id: str,
    project: str,
    title: str,
    prompts: list[str],
    prompt_context_text: str,
) -> dict | None:
    schema = {
        "type": "object",
        "properties": {
            "verdict": {
                "type": "string",
                "enum": list(VALID_VERDICTS),
            },
            "reason": {"type": "string"},
        },
        "required": ["verdict", "reason"],
        "additionalProperties": False,
    }
    compact_prompts = [str(p or "").strip()[:360] for p in prompts if str(p or "").strip()][:4]
    payload = {
        "thread_id": thread_id,
        "project": project[:120],
        "title": title[:160],
        "user_prompts": compact_prompts,
    }
    full_prompt = (
        "You are a strict ADHD focus gate classifier for a startup founder.\n"
        "Decide whether this T3 Code thread should be allowed in Active right now (`allow_kpi` or `allow_urgent_fire`) "
        "or silently deferred until today's KPI quotas are done (`gate_defer`).\n"
        "Be skeptical of engineering tangents, tooling/infra tweaks, and side projects disguised as urgent work. "
        "When unsure, pick `gate_defer`.\n\n"
        f"{prompt_context_text}\n\n"
        f"Thread to classify:\n{json.dumps(payload, ensure_ascii=False)}\n\n"
        "Return JSON matching the schema with a crisp one-line reason (<=100 chars)."
    )
    parsed, model = triage.run_codex_json(full_prompt, schema, timeout=35.0)
    if not isinstance(parsed, dict):
        return None
    norm = normalize_verdict(parsed.get("verdict"))
    if not norm:
        return None
    return {
        "verdict": norm,
        "reason": str(parsed.get("reason") or f"codex ({norm})").strip()[:140],
        "source": "codex-fallback",
        "model": model,
    }


def read_t3_threads_from_db(
    db_path: Path = DEFAULT_T3_DB,
    limit: int = 40,
    include_settled: bool = False,
) -> list[dict]:
    """Read recent top-level T3 threads + their user prompts from statev2.sqlite (read-only)."""
    if not db_path.exists():
        return []
    uri = f"file:{urllib.parse.quote(str(db_path))}?mode=ro"
    conn = None
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=1.5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON;")
        conn.execute("PRAGMA busy_timeout = 1000;")

        settled_clause = (
            ""
            if include_settled
            else "AND json_extract(t.payload_json, '$.settledAt') IS NULL AND COALESCE(json_extract(t.payload_json, '$.settledOverride'), '') <> 'settled'"
        )
        rows = conn.execute(
            f"""
            SELECT
                t.thread_id,
                t.title,
                COALESCE(p.title, t.project_id, '') AS project,
                json_extract(t.payload_json, '$.lineage.rootThreadId') AS root_thread_id,
                json_extract(t.payload_json, '$.lineage.relationshipToParent') AS rel,
                t.updated_at
            FROM orchestration_v2_projection_threads t
            LEFT JOIN projection_projects p ON p.project_id = t.project_id
            WHERE t.deleted_at IS NULL
              AND t.archived_at IS NULL
              AND COALESCE(json_extract(t.payload_json, '$.lineage.relationshipToParent'), '') <> 'subagent'
              {settled_clause}
            ORDER BY t.updated_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

        out = []
        for r in rows:
            tid = r["thread_id"]
            msgs = conn.execute(
                """
                SELECT COALESCE(json_extract(payload_json, '$.text'), search_text, '') AS text
                FROM orchestration_v2_projection_messages
                WHERE thread_id = ?
                  AND role = 'user'
                  AND COALESCE(json_extract(payload_json, '$.createdBy'), 'user') = 'user'
                ORDER BY created_at ASC
                """,
                (tid,),
            ).fetchall()
            prompts = [str(m["text"] or "").strip() for m in msgs if str(m["text"] or "").strip()]
            first_last = prompts[:2] + (prompts[-2:] if len(prompts) > 2 else [])
            out.append({
                "thread_id": tid,
                "title": str(r["title"] or ""),
                "project": str(r["project"] or ""),
                "root_thread_id": str(r["root_thread_id"] or tid),
                "prompt_count": len(prompts),
                "prompts": first_last,
                "updated_at": str(r["updated_at"] or ""),
            })
        return out
    except Exception:
        return []
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def read_thread_prompts_from_db(thread_id: str, db_path: Path = DEFAULT_T3_DB) -> tuple[str, str, int, list[str], str]:
    """Return (project, title, prompt_count, prompts, root_thread_id) for one local thread."""
    if not db_path.exists() or not thread_id:
        return "", "", 0, [], thread_id
    uri = f"file:{urllib.parse.quote(str(db_path))}?mode=ro"
    conn = None
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=1.5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON;")
        conn.execute("PRAGMA busy_timeout = 1000;")
        row = conn.execute(
            """
            SELECT
                t.title,
                COALESCE(p.title, t.project_id, '') AS project,
                json_extract(t.payload_json, '$.lineage.rootThreadId') AS root_thread_id
            FROM orchestration_v2_projection_threads t
            LEFT JOIN projection_projects p ON p.project_id = t.project_id
            WHERE t.thread_id = ?
            """,
            (thread_id,),
        ).fetchone()
        if not row:
            return "", "", 0, [], thread_id
        msgs = conn.execute(
            """
            SELECT COALESCE(json_extract(payload_json, '$.text'), search_text, '') AS text
            FROM orchestration_v2_projection_messages
            WHERE thread_id = ?
              AND role = 'user'
              AND COALESCE(json_extract(payload_json, '$.createdBy'), 'user') = 'user'
            ORDER BY created_at ASC
            """,
            (thread_id,),
        ).fetchall()
        prompts = [str(m["text"] or "").strip() for m in msgs if str(m["text"] or "").strip()]
        first_last = prompts[:2] + (prompts[-2:] if len(prompts) > 2 else [])
        return (
            str(row["project"] or ""),
            str(row["title"] or ""),
            len(prompts),
            first_last,
            str(row["root_thread_id"] or thread_id),
        )
    except Exception:
        return "", "", 0, [], thread_id
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


class KpiGateService:
    """In-process KPI gate coordinator hosted inside telemetry-enricher."""

    def __init__(
        self,
        *,
        t3_db: Path = DEFAULT_T3_DB,
        triage_db: Path = triage.DEFAULT_TRIAGE_DB,
        goals_path: Path = triage.DEFAULT_GOALS_FILE,
        checkin_url: str = DEFAULT_CHECKIN_URL,
        poll_interval: float = 30.0,
    ):
        self.t3_db = t3_db
        self.triage_db = triage_db
        self.goals_path = goals_path
        self.checkin_url = checkin_url.rstrip("/")
        self.poll_interval = max(10.0, float(poll_interval))

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._kpi_snapshot: dict | None = None
        self._last_poll_ts = 0.0
        self._queue: queue.Queue[dict] = queue.Queue(maxsize=128)
        self._inflight: set[str] = set()
        self._worker_thread: threading.Thread | None = None
        self._poller_thread: threading.Thread | None = None

    def start(self) -> None:
        open_gate_db(self.triage_db).close()
        self._poller_thread = threading.Thread(target=self._poll_loop, daemon=True, name="kpi-gate-poller")
        self._worker_thread = threading.Thread(target=self._classify_loop, daemon=True, name="kpi-gate-worker")
        self._poller_thread.start()
        self._worker_thread.start()

    def stop(self) -> None:
        self._stop.set()

    def refresh_kpi(self) -> dict:
        snap = fetch_checkin_today(self.checkin_url, timeout=5.0)
        with self._lock:
            self._last_poll_ts = time.time()
            if snap is not None:
                self._kpi_snapshot = snap
            current = dict(self._kpi_snapshot) if self._kpi_snapshot else {
                "available": False,
                "date": _today_pt(),
                "free_for_day": False,
                "free_for_week": False,
                "all_done": False,
                "items": [],
                "checkin_url": self.checkin_url,
                "fetched_at": None,
            }
        return self._enrich_kpi_unlock(current)

    def _enrich_kpi_unlock(self, snap: dict) -> dict:
        day = str(snap.get("date") or _today_pt())
        manual = get_manual_unlock(day, self.triage_db)
        out = dict(snap)
        out["manual_unlock"] = manual
        out["unlocked"] = bool(
            out.get("free_for_day")
            or out.get("free_for_week")
            or (manual is not None)
        )
        return out

    def get_kpi_snapshot(self) -> dict:
        with self._lock:
            snap = dict(self._kpi_snapshot) if self._kpi_snapshot else None
        if snap is None:
            return self.refresh_kpi()
        return self._enrich_kpi_unlock(snap)

    def get_prompt_context(self) -> dict:
        snap = self.get_kpi_snapshot()
        return build_prompt_context(snap, db_path=self.triage_db, goals_path=self.goals_path)

    def get_state(self) -> dict:
        kpi = self.get_kpi_snapshot()
        conn = open_gate_db(self.triage_db)
        try:
            verdict_rows = conn.execute(
                """
                SELECT thread_id, environment_id, project, title, prompt_count,
                       kpi_date, verdict, reason, source, model, updated_at
                FROM kpi_gate_verdicts
                ORDER BY updated_at DESC
                LIMIT 500
                """
            ).fetchall()
            override_rows = conn.execute(
                """
                SELECT thread_id, verdict, note, updated_at
                FROM kpi_gate_overrides
                ORDER BY updated_at DESC
                LIMIT 500
                """
            ).fetchall()
        finally:
            conn.close()

        verdicts = {r["thread_id"]: dict(r) for r in verdict_rows}
        overrides = {r["thread_id"]: dict(r) for r in override_rows}

        effective: dict[str, dict] = {}
        for tid, v in verdicts.items():
            effective[tid] = {
                "verdict": v["verdict"],
                "gated": v["verdict"] == "gate_defer",
                "reason": v["reason"],
                "source": v["source"],
                "promptCount": v["prompt_count"],
                "updatedAt": v["updated_at"],
            }
        for tid, ov in overrides.items():
            effective[tid] = {
                "verdict": ov["verdict"],
                "gated": ov["verdict"] == "gate_defer",
                "reason": ov["note"] or "Manual override",
                "source": "override",
                "promptCount": verdicts.get(tid, {}).get("prompt_count", 0),
                "updatedAt": ov["updated_at"],
            }

        with self._lock:
            pending = sorted(self._inflight)

        return {
            "kpi": kpi,
            "effective": effective,
            "pending": pending,
            "generatedAt": _utc_iso(),
        }

    def enqueue_classify(self, item: dict) -> dict:
        tid = str(item.get("threadId") or item.get("thread_id") or "").strip()
        if not tid:
            return {"status": "ignored"}

        env_id = str(item.get("environmentId") or item.get("environment_id") or "").strip()
        project = str(item.get("project") or "").strip()
        title = str(item.get("title") or "").strip()
        prompt_count = int(item.get("promptCount") or item.get("prompt_count") or 0)
        prompts = [str(p) for p in (item.get("prompts") or []) if p]
        parent_id = str(item.get("parentThreadId") or item.get("rootThreadId") or "").strip()

        # Enrich local threads from statev2.sqlite if prompt text wasn't sent by renderer.
        if not prompts:
            db_proj, db_title, db_pcount, db_prompts, db_root = read_thread_prompts_from_db(tid, self.t3_db)
            if db_proj and not project:
                project = db_proj
            if db_title and not title:
                title = db_title
            if db_pcount > prompt_count:
                prompt_count = db_pcount
            if db_prompts:
                prompts = db_prompts
            if db_root and db_root != tid and not parent_id:
                parent_id = db_root

        conn = open_gate_db(self.triage_db)
        try:
            ov = conn.execute(
                "SELECT verdict, note FROM kpi_gate_overrides WHERE thread_id = ?",
                (tid,),
            ).fetchone()
            if ov is not None:
                return {"status": "override", "verdict": ov["verdict"], "gated": ov["verdict"] == "gate_defer"}

            # Subagent inherits parent verdict when available.
            if parent_id and parent_id != tid:
                pov = conn.execute(
                    "SELECT verdict, note FROM kpi_gate_overrides WHERE thread_id = ?",
                    (parent_id,),
                ).fetchone()
                if pov is not None:
                    res = record_verdict(
                        tid, pov["verdict"],
                        reason=f"Inherited from parent ({pov['note'] or 'override'})",
                        source="parent", environment_id=env_id, project=project, title=title,
                        prompt_count=prompt_count, db_path=self.triage_db,
                    )
                    return {"status": "inherited", **res}
                pv = conn.execute(
                    "SELECT verdict, reason FROM kpi_gate_verdicts WHERE thread_id = ?",
                    (parent_id,),
                ).fetchone()
                if pv is not None:
                    res = record_verdict(
                        tid, pv["verdict"],
                        reason=f"Inherited from parent ({pv['reason']})",
                        source="parent", environment_id=env_id, project=project, title=title,
                        prompt_count=prompt_count, db_path=self.triage_db,
                    )
                    return {"status": "inherited", **res}

            existing = conn.execute(
                "SELECT verdict, reason, source, prompt_count FROM kpi_gate_verdicts WHERE thread_id = ?",
                (tid,),
            ).fetchone()
            if existing is not None:
                # Re-classify only if user sent new prompts after an older verdict.
                if prompt_count <= int(existing["prompt_count"] or 0):
                    return {
                        "status": "cached",
                        "verdict": existing["verdict"],
                        "gated": existing["verdict"] == "gate_defer",
                        "source": existing["source"],
                    }
        finally:
            conn.close()

        # Tier 1 fast-path (instant, zero model call).
        t1 = tier1_gate_classify(project, title, prompts)
        if t1 is not None:
            res = record_verdict(
                tid,
                t1["verdict"],
                reason=t1["reason"],
                source="tier1",
                environment_id=env_id,
                project=project,
                title=title,
                prompt_count=prompt_count,
                db_path=self.triage_db,
            )
            return {"status": "tier1", **res}

        # Skip empty/untitled brand-new threads until a prompt exists (Option A will
        # also classify local threads on generateThreadTitle).
        if not prompts and (not title or title.strip().lower() == "new thread"):
            return {"status": "waiting_for_prompt"}

        with self._lock:
            if tid in self._inflight:
                return {"status": "pending"}
            self._inflight.add(tid)

        try:
            self._queue.put_nowait({
                "thread_id": tid,
                "environment_id": env_id,
                "project": project,
                "title": title,
                "prompt_count": prompt_count,
                "prompts": prompts,
            })
            return {"status": "queued"}
        except queue.Full:
            with self._lock:
                self._inflight.discard(tid)
            return {"status": "queue_full"}

    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.refresh_kpi()
            except Exception:
                pass
            self._stop.wait(self.poll_interval)

    def _classify_loop(self) -> None:
        while not self._stop.is_set():
            try:
                job = self._queue.get(timeout=1.0)
            except queue.Empty:
                continue
            tid = job["thread_id"]
            try:
                # Double-check whether Option A (t3-title) already classified it while queued.
                conn = open_gate_db(self.triage_db)
                try:
                    existing = conn.execute(
                        "SELECT source, prompt_count FROM kpi_gate_verdicts WHERE thread_id = ?",
                        (tid,),
                    ).fetchone()
                    if existing and existing["source"] == "t3-title" and job["prompt_count"] <= int(existing["prompt_count"] or 0):
                        continue
                finally:
                    conn.close()

                ctx = self.get_prompt_context()
                res = classify_with_codex(
                    thread_id=tid,
                    project=job["project"],
                    title=job["title"],
                    prompts=job["prompts"],
                    prompt_context_text=ctx["text"],
                )
                if res is not None:
                    record_verdict(
                        tid,
                        res["verdict"],
                        reason=res["reason"],
                        source=res["source"],
                        model=res["model"],
                        environment_id=job["environment_id"],
                        project=job["project"],
                        title=job["title"],
                        prompt_count=job["prompt_count"],
                        kpi_date=ctx["kpiDate"],
                        goals_hash=ctx["goalsHash"],
                        db_path=self.triage_db,
                    )
            except Exception:
                pass
            finally:
                with self._lock:
                    self._inflight.discard(tid)
                self._queue.task_done()
