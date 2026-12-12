#!/usr/bin/env python3
"""Local tool CLI for the official Claude/Codex morning wake-appeal agent.

Runs on ben-comms-hub with direct local access to:
  - telem.sqlite (sleep/phone-off gaps, markers, Wake Guard status, appeals)
  - Comms Hub on 127.0.0.1:8780 (calendar, KPIs, triage cards, raw messages, search, todos, windows)

Subcommands:
  snapshot                          Current PT time, calendar (today+tomorrow), KPIs, Wake Guard,
                                    recent 7d appeals, recent 48h markers, overnight phone activity.
  inbox [--limit N]                 Triage cards, active alarm windows, open work/promises, recent raw messages.
  todos [--limit N]                 Ben's live Comms Hub todos.
  search <query> [--limit N]        Hybrid keyword+semantic search across email, Slack, Discord, LinkedIn, X.
  replace-auto-plan --day YYYY-MM-DD --blocks-json '[...]'
                                    Replace ONLY `[Auto-Plan]` blocks on that day (never touches real meetings).
  submit-verdict --appeal-id ID --decision approve|deny --reason "..." [--wake-pt HH:MM] [--meds-pt HH:MM] [--checkpoints-pt HH:MM,...]
                                    Record final verdict in telem.sqlite and apply approved Wake Guard/marker updates.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
import urllib.parse
from typing import Any
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pk_summary
import wake_guard


PT_TZ = ZoneInfo("America/Los_Angeles")
AUTO_PLAN_PREFIX = "[Auto-Plan]"
DEFAULT_DB = os.environ.get("TELEM_HUB_DB", "/var/lib/telem-hub/telem.sqlite")


def _open_db(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=15000;")
    wake_guard.init_schema(conn)
    return conn


def _parse_hhmm(raw: str | None) -> tuple[int, int] | None:
    if not raw:
        return None
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", str(raw))
    if not m:
        return None
    hh, mm = int(m.group(1)), int(m.group(2))
    if 0 <= hh <= 23 and 0 <= mm <= 59:
        return hh, mm
    return None


def _fmt_hhmm(dt: datetime) -> str:
    return dt.strftime("%H:%M")


def _fetch_calendar_for_day(client: wake_guard.CommsHubAlarmClient, day_key: str) -> list[dict[str, Any]]:
    y, m, d = [int(x) for x in day_key.split("-")]
    start_iso = datetime(y, m, d, 0, 0, tzinfo=PT_TZ).astimezone(ZoneInfo("UTC")).isoformat().replace("+00:00", "Z")
    end_iso = datetime(y, m, d, 23, 59, 59, tzinfo=PT_TZ).astimezone(ZoneInfo("UTC")).isoformat().replace("+00:00", "Z")
    qs = urllib.parse.urlencode({"from": start_iso, "to": end_iso})
    code, res = client._call("GET", f"/api/v1/calendar/events?{qs}")
    if code != 200 or not isinstance(res, dict):
        return []
    out: list[dict[str, Any]] = []
    for ev in res.get("events") or []:
        if not isinstance(ev, dict):
            continue
        st_raw = ev.get("startAt") or ev.get("start") or ""
        en_raw = ev.get("endAt") or ev.get("end") or ""
        st_pt = _iso_to_pt_str(st_raw)
        en_pt = _iso_to_pt_str(en_raw)
        title = str(ev.get("title") or "").strip()
        out.append(
            {
                "id": str(ev.get("id") or ""),
                "title": title[:140],
                "is_auto_plan": title.startswith(AUTO_PLAN_PREFIX),
                "all_day": bool(ev.get("allDay")),
                "status": str(ev.get("status") or ""),
                "start_pt": st_pt,
                "end_pt": en_pt,
                "location": str(ev.get("location") or "")[:100],
                "attendees": [
                    str(a.get("email") or a.get("name") or "")
                    for a in (ev.get("attendees") or [])[:8]
                    if isinstance(a, dict)
                ],
                "description": str(ev.get("description") or "")[:240],
            }
        )
    out.sort(key=lambda x: x["start_pt"])
    return out


def _iso_to_pt_str(raw: str) -> str:
    if not raw:
        return ""
    s = str(raw).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=PT_TZ)
        return dt.astimezone(PT_TZ).strftime("%Y-%m-%d %H:%M PT")
    except Exception:
        return raw


def _overnight_phone_activity(conn: sqlite3.Connection, now_ts: float) -> dict[str, Any]:
    """Summarize last 14h of mobile app events so the agent can see when Ben actually put his phone down."""
    since = now_ts - 14 * 3600.0
    try:
        rows = conn.execute(
            """
            SELECT start_ts, end_ts, package_name, app_label, profile
            FROM mobile_app_events
            WHERE end_ts >= ?
            ORDER BY start_ts ASC
            LIMIT 250
            """,
            (since,),
        ).fetchall()
    except Exception:
        return {"events_count": 0, "note": "mobile_app_events unavailable"}

    if not rows:
        return {"events_count": 0, "last_phone_activity_pt": None, "longest_quiet_gap_hours": None}

    # Find longest quiet gap (proxy for actual sleep window).
    longest_gap = 0.0
    gap_start = None
    gap_end = None
    prev_end = float(rows[0]["end_ts"])
    for r in rows[1:]:
        st = float(r["start_ts"])
        en = float(r["end_ts"])
        if st - prev_end > longest_gap:
            longest_gap = st - prev_end
            gap_start = prev_end
            gap_end = st
        if en > prev_end:
            prev_end = en
    if now_ts - prev_end > longest_gap:
        longest_gap = now_ts - prev_end
        gap_start = prev_end
        gap_end = now_ts

    recent_tail = [
        {
            "start_pt": datetime.fromtimestamp(float(r["start_ts"]), tz=PT_TZ).strftime("%m-%d %H:%M"),
            "end_pt": datetime.fromtimestamp(float(r["end_ts"]), tz=PT_TZ).strftime("%H:%M"),
            "app": r["app_label"] or r["package_name"],
        }
        for r in rows[-12:]
    ]

    return {
        "events_count": len(rows),
        "longest_quiet_gap_hours": round(longest_gap / 3600.0, 2) if longest_gap > 0 else 0.0,
        "quiet_window_pt": (
            f"{datetime.fromtimestamp(gap_start, tz=PT_TZ).strftime('%m-%d %H:%M PT')} -> "
            f"{datetime.fromtimestamp(gap_end, tz=PT_TZ).strftime('%m-%d %H:%M PT')}"
            if gap_start is not None and gap_end is not None
            else None
        ),
        "recent_apps": recent_tail,
    }


def cmd_snapshot(args: argparse.Namespace) -> dict[str, Any]:
    now_ts = time.time()
    now_pt = datetime.fromtimestamp(now_ts, tz=PT_TZ)
    day_key = pk_summary.waking_day_key(now_ts)
    y, m, d = [int(x) for x in day_key.split("-")]
    tomorrow_key = (datetime(y, m, d, 12, 0, tzinfo=PT_TZ) + timedelta(days=1)).strftime("%Y-%m-%d")

    conn = _open_db(args.db)
    client = wake_guard.CommsHubAlarmClient()
    try:
        today_cal = _fetch_calendar_for_day(client, day_key)
        tomorrow_cal = _fetch_calendar_for_day(client, tomorrow_key)

        c_code, kpi_res = client._call("GET", "/api/v1/checkin/state")
        kpis: list[dict[str, Any]] = []
        if c_code == 200 and isinstance(kpi_res, dict):
            ben = (kpi_res.get("people") or {}).get("ben") or {}
            for it in ben.get("items") or []:
                kpis.append(
                    {
                        "id": it.get("id"),
                        "title": it.get("short") or it.get("title"),
                        "value": it.get("value", 0),
                        "target": it.get("target", 0),
                    }
                )

        wg_status = wake_guard.get_status(conn, now_ts)
        recent_appeals = [
            {
                "id": int(r["id"]),
                "day_key": r["day_key"],
                "requested_pt": datetime.fromtimestamp(float(r["requested_at"]), tz=PT_TZ).strftime("%m-%d %H:%M PT"),
                "requested_minutes": int(r["requested_minutes"]),
                "reason": r["reason"],
                "status": r["status"],
                "decision": r["decision"],
                "granted_minutes": int(r["granted_minutes"]),
                "verdict_reason": r["verdict_reason"],
            }
            for r in conn.execute(
                """
                SELECT id, day_key, requested_at, requested_minutes, reason, status, decision, granted_minutes, verdict_reason
                FROM wake_guard_appeals
                WHERE requested_at >= ?
                ORDER BY requested_at DESC
                LIMIT 10
                """,
                (now_ts - 7 * 86400.0,),
            ).fetchall()
        ]
        recent_markers = [
            {
                "time_pt": datetime.fromtimestamp(float(r["ts"]), tz=PT_TZ).strftime("%m-%d %H:%M PT"),
                "tag": r["tag"],
                "note": r["note"],
            }
            for r in conn.execute(
                "SELECT ts, tag, note FROM mobile_markers WHERE ts >= ? ORDER BY ts DESC LIMIT 16",
                (now_ts - 48 * 3600.0,),
            ).fetchall()
        ]
        phone_sleep = _overnight_phone_activity(conn, now_ts)
        return {
            "now_pt": now_pt.strftime("%Y-%m-%d %H:%M PT (%A)"),
            "day_key": day_key,
            "tomorrow_key": tomorrow_key,
            "calendar_today": today_cal,
            "calendar_tomorrow": tomorrow_cal,
            "kpis_today": kpis,
            "wake_guard": {
                "work_met": wg_status.get("work_met"),
                "config_checkpoints_pt": (wg_status.get("config") or {}).get("checkpoints_pt"),
                "day_override": wg_status.get("day_override"),
                "heartbeat": wg_status.get("heartbeat"),
            },
            "recent_appeals_7d": recent_appeals,
            "recent_markers_48h": recent_markers,
            "overnight_phone_activity": phone_sleep,
        }
    finally:
        conn.close()


def cmd_inbox(args: argparse.Namespace) -> dict[str, Any]:
    lim = max(1, min(40, int(args.limit)))
    client = wake_guard.CommsHubAlarmClient()
    _, cards = client._call("GET", f"/api/v1/cards?limit={lim}")
    _, windows = client._call("GET", "/api/v1/windows")
    _, work = client._call("GET", f"/api/v1/agent/work?limit={lim}")
    _, raw = client._call("GET", f"/api/v1/raw?limit={lim}")

    def _trim_items(obj: Any, keys: tuple[str, ...]) -> list[dict[str, Any]]:
        if isinstance(obj, list):
            items = obj
        elif isinstance(obj, dict):
            items = obj.get("items") or obj.get("cards") or obj.get("windows") or obj.get("messages") or obj.get("rows") or []
        else:
            items = []
        out: list[dict[str, Any]] = []
        for it in items[:lim]:
            if not isinstance(it, dict):
                continue
            trimmed = {}
            for k in keys:
                if k in it and it[k] not in (None, "", []):
                    val = it[k]
                    if isinstance(val, str) and len(val) > 240:
                        val = val[:240] + "..."
                    trimmed[k] = val
            if trimmed:
                out.append(trimmed)
        return out

    return {
        "active_windows": _trim_items(windows, ("id", "title", "severity", "status", "source", "createdAt", "summary")),
        "triage_cards": _trim_items(cards, ("id", "lane", "status", "title", "summary", "sender", "channel", "createdAt")),
        "work_items": _trim_items(work, ("id", "kind", "status", "lane", "title", "summary", "dueAt", "createdAt")),
        "recent_messages": _trim_items(
            raw,
            ("id", "channel", "direction", "sender", "senderName", "subject", "snippet", "text", "body", "timestamp", "createdAt"),
        ),
    }


def cmd_todos(args: argparse.Namespace) -> dict[str, Any]:
    lim = max(1, min(50, int(args.limit)))
    client = wake_guard.CommsHubAlarmClient()
    code, res = client._call("GET", f"/api/v1/todos?limit={lim}")
    return {"ok": code == 200, "todos": res}


def cmd_search(args: argparse.Namespace) -> dict[str, Any]:
    client = wake_guard.CommsHubAlarmClient()
    code, res = client._call(
        "POST",
        "/api/v1/agent/search",
        {"query": args.query, "limit": max(1, min(20, int(args.limit)))},
    )
    return {"ok": code == 200, "query": args.query, "results": res}


def cmd_replace_auto_plan(args: argparse.Namespace) -> dict[str, Any]:
    day_key = str(args.day or "").strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", day_key):
        raise ValueError("day must be YYYY-MM-DD")
    blocks = json.loads(args.blocks_json)
    if not isinstance(blocks, list):
        raise ValueError("blocks-json must be a JSON array")

    client = wake_guard.CommsHubAlarmClient()
    existing = _fetch_calendar_for_day(client, day_key)
    deleted: list[str] = []
    for ev in existing:
        if ev.get("is_auto_plan") and ev.get("id"):
            code, _ = client._call("DELETE", f"/api/v1/calendar/events/{urllib.parse.quote(ev['id'])}")
            if 200 <= code < 300:
                deleted.append(ev["id"])

    y, m, d = [int(x) for x in day_key.split("-")]
    created: list[dict[str, Any]] = []
    for blk in blocks[:8]:
        if not isinstance(blk, dict):
            continue
        st_hm = _parse_hhmm(blk.get("start_pt"))
        en_hm = _parse_hhmm(blk.get("end_pt"))
        title = str(blk.get("title") or "").strip()[:120]
        if not st_hm or not en_hm or not title:
            continue
        st_dt = datetime(y, m, d, st_hm[0], st_hm[1], tzinfo=PT_TZ)
        en_dt = datetime(y, m, d, en_hm[0], en_hm[1], tzinfo=PT_TZ)
        if en_dt <= st_dt:
            continue
        full_title = title if title.startswith(AUTO_PLAN_PREFIX) else f"{AUTO_PLAN_PREFIX} {title}"
        desc = str(blk.get("description") or "").strip()[:400]
        code, res = client._call(
            "POST",
            "/api/v1/calendar/events",
            {
                "title": full_title,
                "startAt": st_dt.astimezone(ZoneInfo("UTC")).isoformat().replace("+00:00", "Z"),
                "endAt": en_dt.astimezone(ZoneInfo("UTC")).isoformat().replace("+00:00", "Z"),
                "timezone": "America/Los_Angeles",
                "description": desc,
                "meetingProvider": "none",
            },
        )
        if 200 <= code < 300:
            ev_id = (res.get("event") or {}).get("id") if isinstance(res, dict) else None
            created.append(
                {
                    "id": ev_id,
                    "start_pt": _fmt_hhmm(st_dt),
                    "end_pt": _fmt_hhmm(en_dt),
                    "title": full_title,
                    "description": desc,
                }
            )

    return {"ok": True, "day_key": day_key, "deleted_count": len(deleted), "created": created}


def cmd_submit_verdict(args: argparse.Namespace) -> dict[str, Any]:
    appeal_id = int(args.appeal_id)
    decision = str(args.decision or "").strip().lower()
    if decision not in ("approve", "deny"):
        raise ValueError("decision must be approve or deny")
    reason_text = str(args.reason or "").strip()
    if not reason_text:
        raise ValueError("reason is required")

    now_ts = time.time()
    now_pt = datetime.fromtimestamp(now_ts, tz=PT_TZ)

    conn = _open_db(args.db)
    client = wake_guard.CommsHubAlarmClient()
    try:
        row = conn.execute("SELECT * FROM wake_guard_appeals WHERE id = ?", (appeal_id,)).fetchone()
        if row is None:
            raise ValueError(f"appeal {appeal_id} not found")
        day_key = str(row["day_key"])
        orig_reason = str(row["reason"])

        new_wake_pt: str | None = None
        new_meds_pt: str | None = None
        checkpoints_pt: list[str] = []
        granted_minutes = 0
        plan_blocks: list[dict[str, Any]] = []
        resolved_windows: list[str] = []

        if decision == "approve":
            wk_hm = _parse_hhmm(args.wake_pt)
            if wk_hm is None:
                raise ValueError("--wake-pt HH:MM is required when decision=approve")
            wake_dt = now_pt.replace(hour=wk_hm[0], minute=wk_hm[1], second=0, microsecond=0)
            if wake_dt <= now_pt + timedelta(minutes=2):
                raise ValueError(f"wake-pt {args.wake_pt} must be in the future (now is {_fmt_hhmm(now_pt)} PT)")
            granted_minutes = max(1, int(round((wake_dt - now_pt).total_seconds() / 60.0)))
            new_wake_pt = _fmt_hhmm(wake_dt)

            if args.meds_pt:
                md_hm = _parse_hhmm(args.meds_pt)
                if md_hm is None:
                    raise ValueError(f"invalid --meds-pt: {args.meds_pt}")
                meds_dt = now_pt.replace(hour=md_hm[0], minute=md_hm[1], second=0, microsecond=0)
                if meds_dt <= now_pt + timedelta(minutes=1) or meds_dt > wake_dt:
                    meds_dt = wake_dt
                new_meds_pt = _fmt_hhmm(meds_dt)
            else:
                meds_dt = wake_dt - timedelta(minutes=30) if granted_minutes >= 45 else wake_dt
                if meds_dt <= now_pt + timedelta(minutes=2):
                    meds_dt = wake_dt
                new_meds_pt = _fmt_hhmm(meds_dt)

            if args.checkpoints_pt:
                raw_cps = [c.strip() for c in str(args.checkpoints_pt).split(",") if c.strip()]
                for c in raw_cps:
                    hm = _parse_hhmm(c)
                    if hm is not None:
                        checkpoints_pt.append(f"{hm[0]:02d}:{hm[1]:02d}")
            if not checkpoints_pt:
                checkpoints_pt = [
                    _fmt_hhmm(wake_dt + timedelta(minutes=30)),
                    _fmt_hhmm(wake_dt + timedelta(minutes=45)),
                    _fmt_hhmm(wake_dt + timedelta(minutes=60)),
                ]

            if args.plan_blocks_json:
                try:
                    parsed_blks = json.loads(args.plan_blocks_json)
                    if isinstance(parsed_blks, list):
                        plan_blocks = parsed_blks
                except Exception:
                    pass
            if not plan_blocks:
                # Pull today's current [Auto-Plan] blocks so the phone displays what was actually scheduled.
                for ev in _fetch_calendar_for_day(client, day_key):
                    if ev.get("is_auto_plan"):
                        st_s = str(ev.get("start_pt") or "")
                        en_s = str(ev.get("end_pt") or "")
                        m_st = re.search(r"(\d{2}:\d{2})", st_s)
                        m_en = re.search(r"(\d{2}:\d{2})", en_s)
                        if m_st and m_en:
                            plan_blocks.append(
                                {
                                    "start_pt": m_st.group(1),
                                    "end_pt": m_en.group(1),
                                    "title": ev.get("title") or "",
                                    "description": ev.get("description") or "",
                                }
                            )

            # 1. Save today-only Wake Guard checkpoint override.
            wake_guard.set_day_override(
                conn,
                day_key=day_key,
                checkpoints_pt=checkpoints_pt,
                new_meds_pt=new_meds_pt,
                new_wake_pt=new_wake_pt,
                reason=orig_reason,
                now_ts=now_ts,
            )

            # 2. Resolve any open Wake Guard alarm windows on Comms Hub.
            resolved_windows = wake_guard.resolve_open_events(
                conn,
                day_key,
                now_ts,
                client.resolve_window,
                reason=f"appeal_approved:+{granted_minutes}m",
            )

            # 3. Log `wake-delay` marker into mobile_markers so PK & daily review stay accurate.
            marker_uid = f"appeal_{day_key}_{appeal_id}"
            note = f"+{granted_minutes}m delay -> wake {new_wake_pt} PT ({orig_reason[:120]})"
            conn.execute(
                """
                INSERT OR REPLACE INTO mobile_markers (
                    marker_uid, device_id, profile, ts, tag, note, lat, lon, received_at
                ) VALUES (?, 'wake-guard-agent', 'personal', ?, 'wake-delay', ?, NULL, NULL, ?)
                """,
                (marker_uid, now_ts, note[:300], now_ts),
            )

        conn.execute(
            """
            UPDATE wake_guard_appeals
            SET status = 'completed',
                decision = ?,
                granted_minutes = ?,
                verdict_reason = ?,
                new_meds_pt = ?,
                new_wake_pt = ?,
                plan_json = ?,
                checkpoints_json = ?,
                completed_at = ?
            WHERE id = ?
            """,
            (
                decision,
                granted_minutes,
                reason_text[:400],
                new_meds_pt,
                new_wake_pt,
                json.dumps(plan_blocks, ensure_ascii=False),
                json.dumps(checkpoints_pt, ensure_ascii=False),
                now_ts,
                appeal_id,
            ),
        )
        conn.commit()
        return {
            "ok": True,
            "appeal_id": appeal_id,
            "decision": decision,
            "granted_minutes": granted_minutes,
            "verdict_reason": reason_text[:400],
            "new_meds_pt": new_meds_pt,
            "new_wake_pt": new_wake_pt,
            "new_checkpoints_pt": checkpoints_pt,
            "plan_blocks": plan_blocks,
            "resolved_windows": resolved_windows,
        }
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Tools for the official morning wake-appeal agent")
    parser.add_argument("--db", default=DEFAULT_DB)
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("snapshot")

    p_inbox = sub.add_parser("inbox")
    p_inbox.add_argument("--limit", type=int, default=15)

    p_todos = sub.add_parser("todos")
    p_todos.add_argument("--limit", type=int, default=20)

    p_search = sub.add_parser("search")
    p_search.add_argument("query")
    p_search.add_argument("--limit", type=int, default=8)

    p_plan = sub.add_parser("replace-auto-plan")
    p_plan.add_argument("--day", required=True)
    p_plan.add_argument("--blocks-json", required=True)

    p_verdict = sub.add_parser("submit-verdict")
    p_verdict.add_argument("--appeal-id", type=int, required=True)
    p_verdict.add_argument("--decision", required=True, choices=["approve", "deny"])
    p_verdict.add_argument("--reason", required=True)
    p_verdict.add_argument("--wake-pt", default=None)
    p_verdict.add_argument("--meds-pt", default=None)
    p_verdict.add_argument("--checkpoints-pt", default=None)
    p_verdict.add_argument("--plan-blocks-json", default=None)

    args = parser.parse_args()
    try:
        if args.cmd == "snapshot":
            out = cmd_snapshot(args)
        elif args.cmd == "inbox":
            out = cmd_inbox(args)
        elif args.cmd == "todos":
            out = cmd_todos(args)
        elif args.cmd == "search":
            out = cmd_search(args)
        elif args.cmd == "replace-auto-plan":
            out = cmd_replace_auto_plan(args)
        elif args.cmd == "submit-verdict":
            out = cmd_submit_verdict(args)
        else:
            raise ValueError(f"unknown cmd: {args.cmd}")
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
