#!/usr/bin/env python3
"""24/7 laptop-work watchdog ("Wake Guard") for telem-hub.

Tracks desktop work heartbeats from nixUltra (real non-drift active work minutes +
keystrokes since 5:00 AM PT) and raises escalating ring-through-DND alarms on
local Comms Hub (:8780) if real work has not started by configured PT checkpoints
(default 09:00, 09:15, 09:30). Auto-resolves any open watchdog alarm the moment
real work is logged.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Callable
from zoneinfo import ZoneInfo

import pk_summary


PT_TZ = ZoneInfo("America/Los_Angeles")
SKIP_MARKER_TAGS = frozenset({"vacation", "day-off", "day_off", "sick", "travel", "meeting-offsite", "wake-skip"})

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": True,
    "checkpoints_pt": ["09:00", "09:15", "09:30"],
    "min_work_minutes": 5.0,
    "min_keystrokes": 50,
    "weekdays_only": False,
    "skip_dates": [],
    "wake_qr_code": "",
    "require_qr_challenge": True,
    "no_snooze": True,
    "checkpoint_window_minutes": 120,
}

WAKE_GUARD_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS desktop_heartbeats (
    day_key TEXT PRIMARY KEY,
    hostname TEXT NOT NULL DEFAULT 'nixUltra',
    updated_at REAL NOT NULL,
    active_work_min REAL NOT NULL DEFAULT 0.0,
    total_active_min REAL NOT NULL DEFAULT 0.0,
    keystrokes INTEGER NOT NULL DEFAULT 0,
    last_input_ts REAL NOT NULL DEFAULT 0.0,
    current_app TEXT NOT NULL DEFAULT '',
    current_bucket TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS wake_guard_config (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    config_json TEXT NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS wake_guard_events (
    event_key TEXT PRIMARY KEY,
    day_key TEXT NOT NULL,
    checkpoint_pt TEXT NOT NULL,
    window_id TEXT NOT NULL,
    fired_at REAL NOT NULL,
    resolved_at REAL,
    reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_wg_events_day ON wake_guard_events(day_key);

CREATE TABLE IF NOT EXISTS wake_guard_day_overrides (
    day_key TEXT PRIMARY KEY,
    checkpoints_json TEXT NOT NULL,
    new_meds_pt TEXT,
    new_wake_pt TEXT,
    reason TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS wake_guard_appeals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day_key TEXT NOT NULL,
    requested_at REAL NOT NULL,
    requested_minutes INTEGER NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'completed',
    decision TEXT NOT NULL DEFAULT 'pending',
    granted_minutes INTEGER NOT NULL DEFAULT 0,
    verdict_reason TEXT NOT NULL DEFAULT '',
    new_meds_pt TEXT,
    new_wake_pt TEXT,
    plan_json TEXT NOT NULL DEFAULT '[]',
    checkpoints_json TEXT NOT NULL DEFAULT '[]',
    harness TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    transcript_json TEXT NOT NULL DEFAULT '',
    completed_at REAL
);
CREATE INDEX IF NOT EXISTS idx_wg_appeals_day ON wake_guard_appeals(day_key);
"""


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(WAKE_GUARD_SCHEMA_SQL)
    existing_cols = {
        str(r["name"]) for r in conn.execute("PRAGMA table_info(wake_guard_appeals)").fetchall()
    }
    migrations = [
        ("status", "TEXT NOT NULL DEFAULT 'completed'"),
        ("checkpoints_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("harness", "TEXT NOT NULL DEFAULT ''"),
        ("model", "TEXT NOT NULL DEFAULT ''"),
        ("transcript_json", "TEXT NOT NULL DEFAULT ''"),
        ("completed_at", "REAL"),
    ]
    for col, ddl in migrations:
        if col not in existing_cols:
            conn.execute(f"ALTER TABLE wake_guard_appeals ADD COLUMN {col} {ddl}")
    row = conn.execute("SELECT 1 FROM wake_guard_config WHERE id = 1").fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO wake_guard_config (id, config_json, updated_at) VALUES (1, ?, ?)",
            (json.dumps(DEFAULT_CONFIG), time.time()),
        )
    conn.commit()


def _normalize_checkpoints(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return list(DEFAULT_CONFIG["checkpoints_pt"])
    out: list[str] = []
    for item in raw:
        s = str(item or "").strip()
        parts = s.split(":")
        if len(parts) != 2:
            continue
        try:
            hh = int(parts[0])
            mm = int(parts[1])
        except ValueError:
            continue
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            norm = f"{hh:02d}:{mm:02d}"
            if norm not in out:
                out.append(norm)
    out.sort()
    return out


def get_config(conn: sqlite3.Connection) -> dict[str, Any]:
    row = conn.execute("SELECT config_json FROM wake_guard_config WHERE id = 1").fetchone()
    cfg = dict(DEFAULT_CONFIG)
    if row is not None:
        try:
            saved = json.loads(row["config_json"])
            if isinstance(saved, dict):
                cfg.update(saved)
        except Exception:
            pass
    cfg["checkpoints_pt"] = _normalize_checkpoints(cfg.get("checkpoints_pt"))
    cfg["skip_dates"] = sorted({str(d).strip() for d in (cfg.get("skip_dates") or []) if str(d).strip()})
    return cfg


def update_config(conn: sqlite3.Connection, patch: dict[str, Any]) -> dict[str, Any]:
    cfg = get_config(conn)
    if "enabled" in patch:
        cfg["enabled"] = bool(patch["enabled"])
    if "checkpoints_pt" in patch:
        cfg["checkpoints_pt"] = _normalize_checkpoints(patch["checkpoints_pt"])
    if "min_work_minutes" in patch:
        cfg["min_work_minutes"] = max(0.0, float(patch["min_work_minutes"]))
    if "min_keystrokes" in patch:
        cfg["min_keystrokes"] = max(0, int(patch["min_keystrokes"]))
    if "weekdays_only" in patch:
        cfg["weekdays_only"] = bool(patch["weekdays_only"])
    if "skip_dates" in patch and isinstance(patch["skip_dates"], list):
        cfg["skip_dates"] = sorted({str(d).strip() for d in patch["skip_dates"] if str(d).strip()})
    if "add_skip_date" in patch:
        d = str(patch["add_skip_date"] or "").strip()
        if d:
            cfg["skip_dates"] = sorted(set(cfg["skip_dates"]) | {d})
    if "remove_skip_date" in patch:
        d = str(patch["remove_skip_date"] or "").strip()
        cfg["skip_dates"] = [x for x in cfg["skip_dates"] if x != d]
    if "wake_qr_code" in patch:
        cfg["wake_qr_code"] = str(patch["wake_qr_code"] or "").strip()
    if "require_qr_challenge" in patch:
        cfg["require_qr_challenge"] = bool(patch["require_qr_challenge"])
    if "no_snooze" in patch:
        cfg["no_snooze"] = bool(patch["no_snooze"])
    if "checkpoint_window_minutes" in patch:
        cfg["checkpoint_window_minutes"] = max(5, min(720, int(patch["checkpoint_window_minutes"])))
    conn.execute(
        "UPDATE wake_guard_config SET config_json = ?, updated_at = ? WHERE id = 1",
        (json.dumps(cfg), time.time()),
    )
    conn.commit()
    return cfg


def is_work_met(heartbeat: dict[str, Any] | None, cfg: dict[str, Any]) -> bool:
    if not heartbeat:
        return False
    return (
        float(heartbeat.get("active_work_min") or 0.0) >= float(cfg.get("min_work_minutes") or 5.0)
        and int(heartbeat.get("keystrokes") or 0) >= int(cfg.get("min_keystrokes") or 50)
    )


def get_heartbeat(conn: sqlite3.Connection, day_key: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM desktop_heartbeats WHERE day_key = ?", (day_key,)).fetchone()
    return dict(row) if row is not None else None


def set_day_override(
    conn: sqlite3.Connection,
    day_key: str,
    checkpoints_pt: list[str],
    new_meds_pt: str | None,
    new_wake_pt: str | None,
    reason: str,
    now_ts: float | None = None,
) -> dict[str, Any]:
    now = float(now_ts if now_ts is not None else time.time())
    norm = _normalize_checkpoints(checkpoints_pt)
    conn.execute(
        """
        INSERT INTO wake_guard_day_overrides (day_key, checkpoints_json, new_meds_pt, new_wake_pt, reason, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(day_key) DO UPDATE SET
            checkpoints_json = excluded.checkpoints_json,
            new_meds_pt = excluded.new_meds_pt,
            new_wake_pt = excluded.new_wake_pt,
            reason = excluded.reason,
            updated_at = excluded.updated_at
        """,
        (day_key, json.dumps(norm), new_meds_pt, new_wake_pt, reason[:300], now),
    )
    conn.commit()
    return {"day_key": day_key, "checkpoints_pt": norm, "new_meds_pt": new_meds_pt, "new_wake_pt": new_wake_pt}


def get_day_override(conn: sqlite3.Connection, day_key: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM wake_guard_day_overrides WHERE day_key = ?", (day_key,)).fetchone()
    if row is None:
        return None
    d = dict(row)
    try:
        d["checkpoints_pt"] = _normalize_checkpoints(json.loads(d.get("checkpoints_json") or "[]"))
    except Exception:
        d["checkpoints_pt"] = []
    return d


def effective_checkpoints_for_day(conn: sqlite3.Connection, cfg: dict[str, Any], day_key: str) -> list[str]:
    ov = get_day_override(conn, day_key)
    if ov and ov.get("checkpoints_pt"):
        return list(ov["checkpoints_pt"])
    return list(cfg.get("checkpoints_pt") or [])


def record_heartbeat(
    conn: sqlite3.Connection,
    body: dict[str, Any],
    now_ts: float | None = None,
    resolve_alarm_fn: Callable[[str, str], bool] | None = None,
) -> dict[str, Any]:
    now = float(now_ts if now_ts is not None else time.time())
    day_key = str(body.get("day_key") or pk_summary.waking_day_key(now)).strip()
    hostname = str(body.get("hostname") or "nixUltra").strip()[:120]
    active_work_min = max(0.0, float(body.get("active_work_min") or 0.0))
    total_active_min = max(active_work_min, float(body.get("total_active_min") or active_work_min))
    keystrokes = max(0, int(body.get("keystrokes") or 0))
    last_input_ts = float(body.get("last_input_ts") or 0.0)
    current_app = str(body.get("current_app") or "").strip()[:120]
    current_bucket = str(body.get("current_bucket") or "").strip()[:40]

    # Monotonic within the waking day so transient zero reads never erase logged progress.
    prev = get_heartbeat(conn, day_key)
    if prev is not None:
        active_work_min = max(active_work_min, float(prev.get("active_work_min") or 0.0))
        total_active_min = max(total_active_min, float(prev.get("total_active_min") or 0.0))
        keystrokes = max(keystrokes, int(prev.get("keystrokes") or 0))
        last_input_ts = max(last_input_ts, float(prev.get("last_input_ts") or 0.0))

    conn.execute(
        """
        INSERT INTO desktop_heartbeats (
            day_key, hostname, updated_at, active_work_min, total_active_min,
            keystrokes, last_input_ts, current_app, current_bucket
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(day_key) DO UPDATE SET
            hostname = excluded.hostname,
            updated_at = excluded.updated_at,
            active_work_min = excluded.active_work_min,
            total_active_min = excluded.total_active_min,
            keystrokes = excluded.keystrokes,
            last_input_ts = excluded.last_input_ts,
            current_app = excluded.current_app,
            current_bucket = excluded.current_bucket
        """,
        (day_key, hostname, now, active_work_min, total_active_min, keystrokes, last_input_ts, current_app, current_bucket),
    )
    conn.commit()
    hb = get_heartbeat(conn, day_key)
    cfg = get_config(conn)
    met = is_work_met(hb, cfg)
    resolved: list[str] = []
    if met and resolve_alarm_fn is not None:
        resolved = resolve_open_events(conn, day_key, now, resolve_alarm_fn, reason="desktop_work_started")
    return {"ok": True, "day_key": day_key, "work_met": met, "heartbeat": hb, "resolved_windows": resolved}


def _has_skip_marker(conn: sqlite3.Connection, day_key: str) -> str | None:
    start_ts, end_ts = pk_summary.waking_day_bounds(day_key)
    rows = conn.execute(
        "SELECT tag FROM mobile_markers WHERE ts >= ? AND ts < ?",
        (start_ts, end_ts),
    ).fetchall()
    for r in rows:
        tag = str(r["tag"] or "").strip().lower()
        if tag in SKIP_MARKER_TAGS:
            return tag
    return None


def _checkpoint_epoch_pt(day_key: str, hhmm: str) -> float:
    y, m, d = [int(x) for x in day_key.split("-")]
    hh, mm = [int(x) for x in hhmm.split(":")]
    dt = datetime(y, m, d, hh, mm, tzinfo=PT_TZ)
    return dt.timestamp()


def build_alarm_payload(cfg: dict[str, Any], event_key: str) -> dict[str, Any]:
    use_qr = bool(cfg.get("require_qr_challenge", True)) and bool(str(cfg.get("wake_qr_code") or "").strip())
    payload: dict[str, Any] = {
        "severity": "critical",
        "ringThroughDnd": True,
        "morningStage": "wake",
        "noSnooze": bool(cfg.get("no_snooze", True)),
        "challengeKind": "barcode" if use_qr else "math",
        "wakeGuardKey": event_key,
    }
    if use_qr:
        payload["barcodeValue"] = str(cfg["wake_qr_code"]).strip()
    return payload


def resolve_open_events(
    conn: sqlite3.Connection,
    day_key: str,
    now_ts: float,
    resolve_alarm_fn: Callable[[str, str], bool],
    reason: str = "desktop_work_started",
) -> list[str]:
    rows = conn.execute(
        "SELECT event_key, window_id FROM wake_guard_events WHERE day_key = ? AND resolved_at IS NULL",
        (day_key,),
    ).fetchall()
    resolved_ids: list[str] = []
    for r in rows:
        wid = str(r["window_id"])
        if resolve_alarm_fn(wid, reason):
            conn.execute(
                "UPDATE wake_guard_events SET resolved_at = ?, reason = ? WHERE event_key = ?",
                (now_ts, reason, r["event_key"]),
            )
            resolved_ids.append(wid)
    if resolved_ids:
        conn.commit()
    return resolved_ids


def evaluate_checkpoints(
    conn: sqlite3.Connection,
    now_ts: float,
    raise_alarm_fn: Callable[[str, str, str, str, dict[str, Any]], bool],
    resolve_alarm_fn: Callable[[str, str], bool],
) -> dict[str, Any]:
    cfg = get_config(conn)
    day_key = pk_summary.waking_day_key(now_ts)
    now_pt = datetime.fromtimestamp(now_ts, tz=PT_TZ)
    hb = get_heartbeat(conn, day_key)
    met = is_work_met(hb, cfg)

    if met:
        resolved = resolve_open_events(conn, day_key, now_ts, resolve_alarm_fn, reason="desktop_work_started")
        return {"day_key": day_key, "action": "work_met", "fired": [], "resolved": resolved}

    if not cfg.get("enabled", True):
        return {"day_key": day_key, "action": "disabled", "fired": [], "resolved": []}

    if day_key in (cfg.get("skip_dates") or []):
        return {"day_key": day_key, "action": "skipped_date", "fired": [], "resolved": []}

    if cfg.get("weekdays_only") and now_pt.weekday() >= 5:
        return {"day_key": day_key, "action": "weekend_skip", "fired": [], "resolved": []}

    skip_tag = _has_skip_marker(conn, day_key)
    if skip_tag:
        return {"day_key": day_key, "action": f"skipped_marker:{skip_tag}", "fired": [], "resolved": []}

    window_sec = int(cfg.get("checkpoint_window_minutes") or 120) * 60
    min_work = float(cfg.get("min_work_minutes") or 5.0)
    min_keys = int(cfg.get("min_keystrokes") or 50)
    logged_min = float((hb or {}).get("active_work_min") or 0.0)
    logged_keys = int((hb or {}).get("keystrokes") or 0)

    fired: list[dict[str, Any]] = []
    for hhmm in effective_checkpoints_for_day(conn, cfg, day_key):
        cp_ts = _checkpoint_epoch_pt(day_key, hhmm)
        if not (cp_ts <= now_ts < cp_ts + window_sec):
            continue
        event_key = f"{day_key}@{hhmm}"
        exists = conn.execute(
            "SELECT 1 FROM wake_guard_events WHERE event_key = ?",
            (event_key,),
        ).fetchone()
        if exists is not None:
            continue

        wid = f"win_alarm_wake-guard_{day_key.replace('-', '')}_{hhmm.replace(':', '')}"
        title = f"Get to your laptop ({hhmm} PT check)"
        subtitle = f"{logged_min:.1f}m / {min_work:.0f}m work, {logged_keys} / {min_keys} keys logged"
        body = (
            f"No real desktop work logged on nixUltra by {hhmm} PT. "
            f"Walk to your laptop, scan the wake QR code, and log {min_work:.0f}m of work. "
            "Auto-clears once work starts."
        )
        payload = build_alarm_payload(cfg, event_key)
        if raise_alarm_fn(wid, title, subtitle, body, payload):
            conn.execute(
                """
                INSERT INTO wake_guard_events (event_key, day_key, checkpoint_pt, window_id, fired_at, resolved_at, reason)
                VALUES (?, ?, ?, ?, ?, NULL, 'no_desktop_work')
                """,
                (event_key, day_key, hhmm, wid, now_ts),
            )
            conn.commit()
            fired.append({"event_key": event_key, "window_id": wid, "checkpoint_pt": hhmm})
    return {"day_key": day_key, "action": "checked", "fired": fired, "resolved": []}


def get_status(conn: sqlite3.Connection, now_ts: float | None = None) -> dict[str, Any]:
    now = float(now_ts if now_ts is not None else time.time())
    cfg = get_config(conn)
    day_key = pk_summary.waking_day_key(now)
    hb = get_heartbeat(conn, day_key)
    met = is_work_met(hb, cfg)
    events = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM wake_guard_events WHERE day_key = ? ORDER BY fired_at ASC",
            (day_key,),
        ).fetchall()
    ]
    day_override = get_day_override(conn, day_key)
    effective_cps = effective_checkpoints_for_day(conn, cfg, day_key)
    next_cp = None
    for hhmm in effective_cps:
        cp_ts = _checkpoint_epoch_pt(day_key, hhmm)
        if cp_ts > now:
            next_cp = {"day_key": day_key, "checkpoint_pt": hhmm, "at_ts": cp_ts}
            break
    if next_cp is None and (cfg.get("checkpoints_pt") or []):
        tomorrow = (datetime.fromisoformat(day_key) + timedelta(days=1)).strftime("%Y-%m-%d")
        hhmm = cfg["checkpoints_pt"][0]
        next_cp = {"day_key": tomorrow, "checkpoint_pt": hhmm, "at_ts": _checkpoint_epoch_pt(tomorrow, hhmm)}

    redacted_cfg = dict(cfg)
    qr = str(cfg.get("wake_qr_code") or "")
    redacted_cfg["wake_qr_registered"] = bool(qr)
    redacted_cfg["wake_qr_suffix"] = f"...{qr[-4:]}" if len(qr) >= 4 else ""
    redacted_cfg.pop("wake_qr_code", None)

    recent_appeals = [
        dict(r)
        for r in conn.execute(
            "SELECT id, day_key, requested_at, requested_minutes, reason, decision, granted_minutes, verdict_reason, new_meds_pt, new_wake_pt FROM wake_guard_appeals WHERE day_key = ? ORDER BY requested_at DESC",
            (day_key,),
        ).fetchall()
    ]

    return {
        "ok": True,
        "day_key": day_key,
        "work_met": met,
        "skip_marker": _has_skip_marker(conn, day_key),
        "config": redacted_cfg,
        "day_override": day_override,
        "heartbeat": hb,
        "events_today": events,
        "appeals_today": recent_appeals,
        "next_checkpoint": next_cp,
    }


class CommsHubAlarmClient:
    """Talks to local Comms Hub (:8780) on ben-comms-hub to raise/resolve wake alarms."""

    def __init__(
        self,
        base_url: str | None = None,
        token_file: str | None = None,
    ):
        self.base_url = (base_url or os.environ.get("COMMS_HUB_URL") or "http://127.0.0.1:8780").rstrip("/")
        self.token_file = Path(token_file or os.environ.get("COMMS_HUB_BEN_TOKEN_FILE") or "/etc/comms-hub/secrets/ben.token")

    def _token(self) -> str:
        env_tok = os.environ.get("COMMS_HUB_TOKEN", "").strip()
        if env_tok:
            return env_tok
        try:
            if self.token_file.exists():
                return self.token_file.read_text(encoding="utf-8").strip()
        except Exception:
            pass
        return ""

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        tok = self._token()
        if not tok:
            return 0, {"error": "missing_comms_hub_token"}
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Authorization": f"Bearer {tok}", "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                raw = resp.read()
                return resp.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")[:300]
            return exc.code, {"error": raw}
        except Exception as exc:
            return 0, {"error": str(exc)}

    def raise_window(self, wid: str, title: str, subtitle: str, body: str, payload: dict[str, Any]) -> bool:
        code, existing = self._call("GET", f"/api/v1/windows/{wid}")
        if code == 200 and existing.get("id") == wid:
            return True
        code, res = self._call(
            "POST",
            "/api/v1/windows",
            {
                "id": wid,
                "kind": "alarm",
                "priority": "p0",
                "title": title[:200],
                "subtitle": subtitle[:120],
                "body": body[:1000],
                "sourceAgent": "telem-wake-guard",
                "ownerFounder": "ben",
                "payload": payload,
            },
        )
        if code not in (200, 201):
            print(f"[wake-guard] Comms Hub POST /api/v1/windows failed ({code}): {res}", file=sys.stderr, flush=True)
            return False
        return True

    def resolve_window(self, wid: str, reason: str) -> bool:
        code, res = self._call(
            "POST",
            f"/api/v1/windows/{wid}/resolve",
            {"status": "acknowledged", "resolution": {"reason": reason, "resolvedBy": "telem-wake-guard"}},
        )
        if code not in (200, 201, 404):
            print(f"[wake-guard] Comms Hub resolve {wid} failed ({code}): {res}", file=sys.stderr, flush=True)
            return False
        return True
