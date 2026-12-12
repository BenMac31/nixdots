#!/usr/bin/env python3
"""Unified Thread Attention Controller for T3 Code, Todos, KPI Gate, and Founder Alarms.

Reconciles four attention signals into one resolved state per T3 thread, served
from local telemetry-enricher (http://127.0.0.1:5601/api/thread-attention/*):

  1. Explicit priority & background state (t3_thread_priority MCP, UI toggles, CLI):
       critical > high > normal, plus background_order (Background Agents tab)
       and idle_only ("When clear" shelf).
       `clear_critical` restores `prev_priority` (`high` or `normal`) instead of
       silently demoting active high-priority threads.
  2. Founder alarm compatibility:
       Watches ~/.t3/userdata/settings.json (`criticalPriorityThreads`) so
       `founder-alarm` raises T3 Critical Priority automatically even on stock
       upstream T3 Code, and cleans the entry on `clear_critical`.
  3. XiaServer Todos (/checkin/api/todos?owner=ben&status=open):
       - P0 open todo -> promotes linked thread(s) to at least `high` AND
         bypasses `After KPI`; edge-triggers `critical` once on unblock,
         overdue, or incoming P0 from Dan.
       - P1 open todo -> promotes linked thread(s) to at least `high`
         (respects `After KPI` when classified `gate_defer`).
       - P2/P3 open todo -> attaches badge metadata; respects `After KPI`.
       - Done/deferred todos automatically stop boosting linked threads.
  4. KPI Gate (kpi_gate.KpiGateService):
       `critical` and open `P0` todos always bypass `After KPI`.
       `background` non-critical threads suppress desktop/toast notifications.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from typing import Any
import urllib.parse
import urllib.request

import kpi_gate
import triage


VALID_PRIORITIES = ("critical", "high", "normal", "clear_critical")
DEFAULT_T3_SETTINGS = Path(
    os.environ.get("T3CODE_USERDATA_DIR")
    or os.environ.get("T3_USERDATA_DIR")
    or str(Path.home() / ".t3/userdata")
).expanduser() / "settings.json"


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _now_ms() -> int:
    return int(time.time() * 1000)


def _parse_iso_ts(raw: Any) -> float | None:
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


def _todo_rank(priority: str) -> int:
    p = (priority or "p2").strip().lower()
    return {"p0": 0, "p1": 1, "p2": 2, "p3": 3}.get(p, 2)


def _todo_thread_ids(todo: dict[str, Any]) -> list[str]:
    ids: list[str] = []
    seen: set[str] = set()
    primary = str(todo.get("t3_thread_id") or "").strip()
    if primary:
        seen.add(primary)
        ids.append(primary)
    for th in todo.get("t3_threads") or []:
        if not isinstance(th, dict):
            continue
        tid = str(th.get("thread_id") or th.get("threadId") or "").strip()
        if tid and tid not in seen:
            seen.add(tid)
            ids.append(tid)
    return ids


def open_attention_db(db_path: Path = triage.DEFAULT_TRIAGE_DB) -> sqlite3.Connection:
    conn = kpi_gate.open_gate_db(db_path)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS thread_attention (
            thread_id TEXT PRIMARY KEY,
            priority TEXT NOT NULL DEFAULT 'normal',
            prev_priority TEXT NOT NULL DEFAULT 'normal',
            critical_reason TEXT NOT NULL DEFAULT '',
            critical_triggered_at TEXT NOT NULL DEFAULT '',
            priority_source TEXT NOT NULL DEFAULT 'manual',
            background_order INTEGER,
            idle_only INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS thread_attention_seen_events (
            event_key TEXT PRIMARY KEY,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def _remove_from_t3_settings_critical(thread_id: str, settings_path: Path) -> None:
    """Best-effort cleanup of criticalPriorityThreads[thread_id] in settings.json."""
    if not thread_id or not settings_path.is_file():
        return
    try:
        raw = settings_path.read_text(encoding="utf-8").strip()
        if not raw:
            return
        data = json.loads(raw)
        if not isinstance(data, dict):
            return
        crit = data.get("criticalPriorityThreads")
        if not isinstance(crit, dict) or thread_id not in crit:
            return
        del crit[thread_id]
        data["criticalPriorityThreads"] = crit
        fd, tmp_name = tempfile.mkstemp(prefix=".settings.", suffix=".tmp", dir=str(settings_path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tmpf:
                json.dump(data, tmpf, indent=2)
                tmpf.write("\n")
                tmpf.flush()
            os.replace(tmp_name, settings_path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    except Exception:
        pass


def set_thread_priority(
    thread_id: str,
    *,
    priority: str | None = None,
    reason: str | None = None,
    background: bool | None = None,
    source: str = "agent",
    triggered_at: str | None = None,
    db_path: Path = triage.DEFAULT_TRIAGE_DB,
    settings_path: Path | None = None,
) -> dict[str, Any]:
    tid = str(thread_id or "").strip()
    if not tid:
        raise ValueError("threadId is required")

    norm_pri: str | None = None
    if priority is not None and str(priority).strip() != "":
        norm_pri = str(priority).strip().lower()
        if norm_pri not in VALID_PRIORITIES:
            raise ValueError(f"Invalid priority {priority!r}; expected one of {VALID_PRIORITIES}")

    trimmed_reason = (reason or "").strip()[:240]
    now_iso = _utc_iso()
    now_ms = _now_ms()

    conn = open_attention_db(db_path)
    try:
        row = conn.execute(
            """
            SELECT priority, prev_priority, critical_reason, critical_triggered_at,
                   priority_source, background_order, idle_only
            FROM thread_attention
            WHERE thread_id = ?
            """,
            (tid,),
        ).fetchone()

        cur_pri = row["priority"] if row else "normal"
        cur_prev = row["prev_priority"] if row else "normal"
        cur_reason = row["critical_reason"] if row else ""
        cur_trig = row["critical_triggered_at"] if row else ""
        cur_src = row["priority_source"] if row else "manual"
        cur_bg = row["background_order"] if row else None
        cur_idle = int(row["idle_only"]) if row else 0

        next_pri = cur_pri
        next_prev = cur_prev if cur_prev in ("high", "normal") else "normal"
        next_reason = cur_reason
        next_trig = cur_trig
        next_src = cur_src
        next_bg = cur_bg
        next_idle = cur_idle
        cleared_critical = False

        if norm_pri == "critical":
            if cur_pri in ("high", "normal"):
                next_prev = cur_pri
            next_pri = "critical"
            next_reason = trimmed_reason
            next_trig = (triggered_at or "").strip() or now_iso
            next_src = source or "agent"
            next_idle = 0
        elif norm_pri == "clear_critical":
            if cur_pri == "critical":
                next_pri = next_prev if next_prev in ("high", "normal") else "normal"
                next_reason = ""
                next_trig = ""
                next_src = source or cur_src
                cleared_critical = True
        elif norm_pri == "high":
            cleared_critical = cur_pri == "critical"
            next_pri = "high"
            next_prev = "high"
            next_reason = ""
            next_trig = ""
            next_src = source or "agent"
        elif norm_pri == "normal":
            cleared_critical = cur_pri == "critical"
            next_pri = "normal"
            next_prev = "normal"
            next_reason = ""
            next_trig = ""
            next_src = source or "agent"

        if background is True:
            if next_bg is None:
                next_bg = now_ms
            next_idle = 0
        elif background is False:
            next_bg = None

        conn.execute(
            """
            INSERT INTO thread_attention (
                thread_id, priority, prev_priority, critical_reason,
                critical_triggered_at, priority_source, background_order,
                idle_only, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(thread_id) DO UPDATE SET
                priority = excluded.priority,
                prev_priority = excluded.prev_priority,
                critical_reason = excluded.critical_reason,
                critical_triggered_at = excluded.critical_triggered_at,
                priority_source = excluded.priority_source,
                background_order = excluded.background_order,
                idle_only = excluded.idle_only,
                updated_at = excluded.updated_at
            """,
            (tid, next_pri, next_prev, next_reason, next_trig, next_src, next_bg, next_idle, now_iso),
        )
        conn.commit()
    finally:
        conn.close()

    if cleared_critical and settings_path is not None:
        _remove_from_t3_settings_critical(tid, settings_path)

    res: dict[str, Any] = {
        "threadId": tid,
        "priority": next_pri,
        "prevPriority": next_prev,
        "background": next_bg is not None,
        "backgroundOrder": next_bg,
        "idleOnly": bool(next_idle),
        "source": next_src,
        "updatedAt": now_iso,
    }
    if next_pri == "critical":
        res["triggeredAt"] = next_trig
        if next_reason:
            res["reason"] = next_reason
    return res


def set_threads_idle_only(
    thread_ids: list[str],
    idle_only: bool,
    *,
    db_path: Path = triage.DEFAULT_TRIAGE_DB,
) -> list[dict[str, Any]]:
    now_iso = _utc_iso()
    flag = 1 if idle_only else 0
    out: list[dict[str, Any]] = []
    conn = open_attention_db(db_path)
    try:
        for raw_tid in thread_ids:
            tid = str(raw_tid or "").strip()
            if not tid:
                continue
            row = conn.execute(
                """
                SELECT priority, prev_priority, critical_reason, critical_triggered_at,
                       priority_source, background_order
                FROM thread_attention
                WHERE thread_id = ?
                """,
                (tid,),
            ).fetchone()
            if row is None:
                conn.execute(
                    """
                    INSERT INTO thread_attention (
                        thread_id, priority, prev_priority, critical_reason,
                        critical_triggered_at, priority_source, background_order,
                        idle_only, updated_at
                    )
                    VALUES (?, 'normal', 'normal', '', '', 'manual', NULL, ?, ?)
                    """,
                    (tid, flag, now_iso),
                )
            else:
                conn.execute(
                    "UPDATE thread_attention SET idle_only = ?, updated_at = ? WHERE thread_id = ?",
                    (flag, now_iso, tid),
                )
            out.append({"threadId": tid, "idleOnly": bool(flag)})
        conn.commit()
    finally:
        conn.close()
    return out


def fetch_open_todos(
    checkin_url: str = kpi_gate.DEFAULT_CHECKIN_URL,
    owner: str = "ben",
    timeout: float = 5.0,
) -> list[dict[str, Any]]:
    qs = urllib.parse.urlencode({"owner": owner, "status": "open"})
    url = f"{checkin_url.rstrip('/')}/api/todos?{qs}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if isinstance(data, dict) and isinstance(data.get("todos"), list):
        return [t for t in data["todos"] if isinstance(t, dict)]
    if isinstance(data, list):
        return [t for t in data if isinstance(t, dict)]
    return []


class ThreadAttentionService:
    """Unified controller merging KPI gate, XiaServer todos, priority/background state, and alarms."""

    def __init__(
        self,
        *,
        kpi_service: kpi_gate.KpiGateService | None = None,
        triage_db: Path = triage.DEFAULT_TRIAGE_DB,
        checkin_url: str = kpi_gate.DEFAULT_CHECKIN_URL,
        settings_path: Path = DEFAULT_T3_SETTINGS,
        todo_poll_interval: float = 15.0,
        owner: str = "ben",
    ) -> None:
        self.kpi_service = kpi_service
        self.triage_db = triage_db
        self.checkin_url = checkin_url.rstrip("/")
        self.settings_path = settings_path
        self.todo_poll_interval = max(5.0, float(todo_poll_interval))
        self.owner = owner
        self._lock = threading.Lock()
        self._todos: list[dict[str, Any]] = []
        self._todos_fetched_at: str | None = None
        self._last_settings_mtime: float = -1.0
        self._stop = threading.Event()
        self._poll_thread: threading.Thread | None = None

    def start(self) -> None:
        open_attention_db(self.triage_db).close()
        self.sync_settings_critical()
        self._poll_thread = threading.Thread(
            target=self._poll_loop,
            name="thread-attention-poll",
            daemon=True,
        )
        self._poll_thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _mark_event_once(self, event_key: str) -> bool:
        """Returns True iff event_key has never been seen before."""
        conn = open_attention_db(self.triage_db)
        try:
            cur = conn.execute(
                "INSERT OR IGNORE INTO thread_attention_seen_events (event_key, created_at) VALUES (?, ?)",
                (event_key, _utc_iso()),
            )
            conn.commit()
            return cur.rowcount == 1
        finally:
            conn.close()

    def sync_settings_critical(self) -> int:
        """Import any new criticalPriorityThreads entries written by founder-alarm into settings.json."""
        if not self.settings_path.is_file():
            return 0
        try:
            st = self.settings_path.stat()
            if st.st_mtime == self._last_settings_mtime:
                return 0
            raw = self.settings_path.read_text(encoding="utf-8").strip()
            self._last_settings_mtime = st.st_mtime
            if not raw:
                return 0
            data = json.loads(raw)
        except Exception:
            return 0
        crit = data.get("criticalPriorityThreads") if isinstance(data, dict) else None
        if not isinstance(crit, dict):
            return 0

        imported = 0
        for tid, entry in crit.items():
            if not isinstance(tid, str) or not tid.strip() or not isinstance(entry, dict):
                continue
            trig = str(entry.get("triggeredAt") or "").strip() or _utc_iso()
            reason = str(entry.get("reason") or "").strip()
            event_key = f"settings_critical:{tid}:{trig}"
            if not self._mark_event_once(event_key):
                continue
            set_thread_priority(
                tid,
                priority="critical",
                reason=reason or "Founder alarm triggered",
                source="alarm",
                triggered_at=trig,
                db_path=self.triage_db,
            )
            imported += 1
        return imported

    def apply_todo_snapshot(self, todos: list[dict[str, Any]], *, now_ts: float | None = None) -> int:
        """Store fresh open todos and fire one-time edge-triggered critical alerts for urgent P0 events."""
        now_s = time.time() if now_ts is None else now_ts
        with self._lock:
            self._todos = list(todos)
            self._todos_fetched_at = _utc_iso()

        escalated = 0
        for todo in todos:
            if str(todo.get("status") or "open").lower() != "open":
                continue
            pri = str(todo.get("priority") or "p2").strip().lower()
            if pri != "p0":
                continue
            tids = _todo_thread_ids(todo)
            if not tids:
                continue
            todo_id = str(todo.get("id") or "").strip()
            title = str(todo.get("title") or todo.get("task") or "").strip()[:120]
            unblocked_at = str(todo.get("unblocked_at") or "").strip()
            created_by = str(todo.get("created_by") or "").strip().lower()
            due_raw = str(todo.get("due_at") or todo.get("deadline") or "").strip()
            due_ts = _parse_iso_ts(due_raw)

            edge_key: str | None = None
            edge_reason: str | None = None
            if unblocked_at:
                edge_key = f"todo_unblocked:{todo_id}:{unblocked_at}"
                edge_reason = f"Unblocked P0: {title}"
            elif created_by == "dan":
                edge_key = f"todo_dan_p0:{todo_id}"
                edge_reason = f"P0 from Dan: {title}"
            elif due_ts is not None and due_ts <= now_s:
                edge_key = f"todo_overdue_p0:{todo_id}:{due_raw}"
                edge_reason = f"Overdue P0: {title}"

            if edge_key and self._mark_event_once(edge_key):
                for tid in tids:
                    set_thread_priority(
                        tid,
                        priority="critical",
                        reason=edge_reason,
                        source="todo",
                        db_path=self.triage_db,
                    )
                escalated += 1
        return escalated

    def refresh_todos(self) -> list[dict[str, Any]]:
        try:
            todos = fetch_open_todos(self.checkin_url, owner=self.owner)
            self.apply_todo_snapshot(todos)
            return todos
        except Exception:
            with self._lock:
                return list(self._todos)

    def _todos_by_thread(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            todos = list(self._todos)
        best: dict[str, dict[str, Any]] = {}
        for todo in todos:
            if str(todo.get("status") or "open").lower() != "open":
                continue
            pri = str(todo.get("priority") or "p2").strip().lower()
            rank = _todo_rank(pri)
            badge = {
                "id": str(todo.get("id") or ""),
                "priority": pri,
                "title": str(todo.get("title") or todo.get("task") or "")[:120],
                "t3Status": str(todo.get("t3_status") or ""),
                "dueAt": todo.get("due_at") or todo.get("deadline"),
                "unblockedAt": todo.get("unblocked_at"),
                "createdBy": str(todo.get("created_by") or ""),
            }
            for tid in _todo_thread_ids(todo):
                prev = best.get(tid)
                if prev is None or rank < _todo_rank(prev["priority"]):
                    best[tid] = badge
        return best

    def get_state(self) -> dict[str, Any]:
        self.sync_settings_critical()

        if self.kpi_service is not None:
            kpi_state = self.kpi_service.get_state()
        else:
            kpi_state = {
                "kpi": {
                    "unlocked": True,
                    "available": False,
                    "date": kpi_gate._today_pt(),
                    "items": [],
                    "manual_unlock": None,
                    "checkin_url": self.checkin_url,
                },
                "effective": {},
                "pending": [],
            }

        kpi_snap = kpi_state.get("kpi") or {}
        kpi_unlocked = bool(kpi_snap.get("unlocked"))
        kpi_effective = kpi_state.get("effective") or {}

        conn = open_attention_db(self.triage_db)
        try:
            rows = conn.execute(
                """
                SELECT thread_id, priority, prev_priority, critical_reason,
                       critical_triggered_at, priority_source, background_order,
                       idle_only, updated_at
                FROM thread_attention
                ORDER BY updated_at DESC
                LIMIT 1000
                """
            ).fetchall()
        finally:
            conn.close()

        stored = {r["thread_id"]: dict(r) for r in rows}
        todos_by_thread = self._todos_by_thread()

        all_tids = set(stored.keys()) | set(kpi_effective.keys()) | set(todos_by_thread.keys())
        attention: dict[str, dict[str, Any]] = {}

        for tid in all_tids:
            row = stored.get(tid)
            todo = todos_by_thread.get(tid)
            kpi_entry = kpi_effective.get(tid)

            stored_pri = row["priority"] if row else "normal"
            stored_prev = row["prev_priority"] if row else "normal"
            stored_src = row["priority_source"] if row else ""
            bg_order = row["background_order"] if row else None
            raw_idle = bool(row["idle_only"]) if row else False

            eff_pri = stored_pri
            pri_src = stored_src or "default"
            todo_pri = todo["priority"] if todo else ""

            # Standing promotion from open P0/P1 todo unless thread is already critical
            # or user explicitly demoted it manually to normal.
            if eff_pri == "normal" and todo_pri in ("p0", "p1"):
                explicit_manual_normal = (
                    row is not None
                    and row["priority"] == "normal"
                    and row["priority_source"] == "manual"
                )
                if not explicit_manual_normal:
                    eff_pri = "high"
                    pri_src = f"todo:{todo_pri}"

            is_critical = eff_pri == "critical"
            is_bg = bg_order is not None
            idle_only = raw_idle and (not is_critical) and (not is_bg)

            # Precedence rule (Decision #1 Option A):
            # - Critical ALWAYS bypasses After KPI.
            # - Open P0 todo bypasses After KPI.
            # - P1 todo and manual High stay in After KPI if classified gate_defer
            #   (sorted to the top of After KPI until unlocked or explicitly allowed).
            bypasses_kpi = is_critical or (todo_pri == "p0")
            raw_kpi_gated = bool(kpi_entry and kpi_entry.get("gated"))
            kpi_gated = False if bypasses_kpi else raw_kpi_gated

            # Notification suppression:
            # - Critical NEVER suppressed.
            # - Background agents suppressed on quiet ticks.
            # - KPI-gated threads suppressed while KPI is incomplete.
            if is_critical:
                suppress_notify = False
            elif is_bg:
                suppress_notify = True
            elif (not kpi_unlocked) and kpi_gated:
                suppress_notify = True
            else:
                suppress_notify = False

            entry: dict[str, Any] = {
                "priority": eff_pri,
                "prevPriority": stored_prev,
                "prioritySource": pri_src,
                "backgroundOrder": bg_order,
                "isBackground": is_bg,
                "idleOnly": idle_only,
                "kpiGated": kpi_gated,
                "kpiVerdict": (kpi_entry.get("verdict") if kpi_entry else "") or "",
                "kpiReason": (kpi_entry.get("reason") if kpi_entry else "") or "",
                "suppressNotification": suppress_notify,
            }
            if is_critical and row:
                entry["critical"] = {
                    "triggeredAt": row["critical_triggered_at"] or row["updated_at"],
                    "reason": row["critical_reason"] or "",
                }
            if todo:
                entry["todo"] = todo
            attention[tid] = entry

        return {
            "kpi": kpi_snap,
            "effective": kpi_effective,
            "attention": attention,
            "todosByThread": todos_by_thread,
            "pending": kpi_state.get("pending") or [],
            "todosFetchedAt": self._todos_fetched_at,
            "generatedAt": _utc_iso(),
        }

    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.sync_settings_critical()
                self.refresh_todos()
            except Exception:
                pass
            self._stop.wait(self.todo_poll_interval)
