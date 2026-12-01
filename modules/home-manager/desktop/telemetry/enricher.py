#!/usr/bin/env python3
"""Passive enricher daemon for ActivityWatch on NixOS/Hyprland.

Publishes lightweight heartbeats to local aw-server for:
- Session lock / suspend state (hyprlock + logind PrepareForSleep + clock jump)
- Active calls and media playback (PipeWire mic/sink via pactl + playerctl)
- Pomodoro focus clock state (~/.local/state/graphide-shell/pomodoro.json)
- Live T3 Code agent activity (~/.t3/userdata/statev2.sqlite, read-only)
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


RUNNING = True


def _handle_stop(_signum, _frame):
    global RUNNING
    RUNNING = False


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(dt: datetime | None = None) -> str:
    return (dt or utc_now()).isoformat().replace("+00:00", "Z")


class AWClient:
    def __init__(self, host: str, port: int, hostname: str):
        self.base = f"http://{host}:{port}/api/0"
        self.hostname = hostname
        self.created: set[str] = set()

    def _req(self, method: str, path: str, body: dict | None = None, timeout: float = 3.0):
        url = f"{self.base}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return json.loads(raw.decode("utf-8")) if raw else None

    def ensure_bucket(self, bucket_id: str, event_type: str, client_name: str = "telemetry-enricher") -> bool:
        if bucket_id in self.created:
            return True
        payload = {
            "client": client_name,
            "type": event_type,
            "hostname": self.hostname,
        }
        try:
            self._req("POST", f"/buckets/{urllib.parse.quote(bucket_id, safe='')}", payload)
            self.created.add(bucket_id)
            return True
        except urllib.error.HTTPError as exc:
            if exc.code in (304, 409):
                self.created.add(bucket_id)
                return True
            return False
        except Exception:
            return False

    def heartbeat(self, bucket_id: str, event_type: str, data: dict, pulsetime: float, timestamp: datetime | None = None) -> bool:
        if not self.ensure_bucket(bucket_id, event_type):
            return False
        payload = {
            "timestamp": iso_utc(timestamp),
            "duration": 0,
            "data": data,
        }
        try:
            path = f"/buckets/{urllib.parse.quote(bucket_id, safe='')}/heartbeat?pulsetime={pulsetime}"
            self._req("POST", path, payload)
            return True
        except Exception:
            # Drop cache so next tick re-checks server availability.
            self.created.discard(bucket_id)
            return False

    def post_event(self, bucket_id: str, event_type: str, start: datetime, duration: float, data: dict) -> bool:
        if not self.ensure_bucket(bucket_id, event_type):
            return False
        payload = {
            "timestamp": iso_utc(start),
            "duration": max(0.0, float(duration)),
            "data": data,
        }
        try:
            path = f"/buckets/{urllib.parse.quote(bucket_id, safe='')}/events"
            self._req("POST", path, payload)
            return True
        except Exception:
            self.created.discard(bucket_id)
            return False


class SleepWatcher:
    def __init__(self, dbus_monitor_bin: str):
        self.dbus_monitor_bin = dbus_monitor_bin
        self.sleeping = False
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None

    def start(self):
        if not self.dbus_monitor_bin:
            return
        t = threading.Thread(target=self._run, daemon=True)
        t.start()

    def _run(self):
        cmd = [
            self.dbus_monitor_bin,
            "--system",
            "type='signal',interface='org.freedesktop.login1.Manager',member='PrepareForSleep'",
        ]
        while RUNNING:
            try:
                self._proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                )
                assert self._proc.stdout is not None
                for line in self._proc.stdout:
                    if not RUNNING:
                        break
                    s = line.strip()
                    if "boolean true" in s:
                        with self._lock:
                            self.sleeping = True
                    elif "boolean false" in s:
                        with self._lock:
                            self.sleeping = False
            except Exception:
                pass
            time.sleep(2)

    def is_sleeping(self) -> bool:
        with self._lock:
            return self.sleeping

    def stop(self):
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.terminate()
            except Exception:
                pass


def is_locked(pgrep_bin: str) -> bool:
    try:
        res = subprocess.run([pgrep_bin, "-x", "hyprlock"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5)
        return res.returncode == 0
    except Exception:
        return False


def _parse_pactl_blocks(raw: str) -> list[dict[str, str]]:
    blocks: list[dict[str, str]] = []
    cur: dict[str, str] = {}
    for line in raw.splitlines():
        if re.match(r"^(Source Output|Sink Input) #\d+", line):
            if cur:
                blocks.append(cur)
            cur = {}
            continue
        s = line.strip()
        if s.startswith("Corked:"):
            cur["corked"] = s.split(":", 1)[1].strip().lower()
        elif s.startswith("application.name ="):
            cur["app"] = s.split("=", 1)[1].strip().strip('"')
        elif s.startswith("media.name ="):
            cur["media"] = s.split("=", 1)[1].strip().strip('"')
        elif s.startswith("application.process.binary ="):
            cur["binary"] = s.split("=", 1)[1].strip().strip('"')
    if cur:
        blocks.append(cur)
    return blocks


def read_media_state(pactl_bin: str, playerctl_bin: str) -> dict:
    mic_apps: set[str] = set()
    audio_apps: set[str] = set()
    ignore_capture = {"cava", "easyeffects", "pavucontrol", "pw-top", "pipewire"}

    if pactl_bin:
        try:
            out = subprocess.check_output([pactl_bin, "list", "source-outputs"], text=True, stderr=subprocess.DEVNULL, timeout=2.0)
            for b in _parse_pactl_blocks(out):
                if b.get("corked") == "yes":
                    continue
                name = (b.get("app") or b.get("binary") or "unknown").strip()
                if name.lower() in ignore_capture:
                    continue
                if "peak detect" in b.get("media", "").lower():
                    continue
                mic_apps.add(name)
        except Exception:
            pass
        try:
            out = subprocess.check_output([pactl_bin, "list", "sink-inputs"], text=True, stderr=subprocess.DEVNULL, timeout=2.0)
            for b in _parse_pactl_blocks(out):
                if b.get("corked") == "yes":
                    continue
                name = (b.get("app") or b.get("binary") or "unknown").strip()
                audio_apps.add(name)
        except Exception:
            pass

    media_player = ""
    media_title = ""
    player_playing = False
    if playerctl_bin:
        try:
            out = subprocess.check_output(
                [playerctl_bin, "-a", "metadata", "--format", "{{status}}\t{{playerName}}\t{{title}}"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=2.0,
            )
            for line in out.splitlines():
                parts = line.split("\t", 2)
                if len(parts) == 3 and parts[0].strip().lower() == "playing":
                    player_playing = True
                    media_player = parts[1].strip()
                    media_title = parts[2].strip()[:140]
                    break
        except Exception:
            pass

    if mic_apps:
        status = "call"
    elif player_playing or audio_apps:
        status = "media"
    else:
        status = "idle"

    return {
        "status": status,
        "mic_active": bool(mic_apps),
        "mic_apps": ", ".join(sorted(mic_apps))[:160],
        "audio_active": bool(audio_apps) or player_playing,
        "audio_apps": ", ".join(sorted(audio_apps))[:160],
        "media_player": media_player,
        "media_title": media_title,
    }


def read_pomodoro_state(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        now = time.time()
        deadline = raw.get("deadline")
        running = isinstance(deadline, (int, float)) and deadline > now
        return {
            "running": running,
            "phase": str(raw.get("phase") or "focus"),
            "task": str(raw.get("task") or "")[:200],
            "round": int(raw.get("round") or 0),
        }
    except Exception:
        return None


def read_t3_live_state(db_path: Path) -> dict | None:
    if not db_path.exists():
        return None
    uri = f"file:{urllib.parse.quote(str(db_path))}?mode=ro"
    conn = None
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=1.5)
        conn.execute("PRAGMA query_only = ON;")
        conn.execute("PRAGMA busy_timeout = 1000;")

        cur = conn.execute(
            """
            SELECT
                r.status,
                r.provider,
                json_extract(r.payload_json, '$.modelSelection.model') AS model,
                json_extract(t.payload_json, '$.lineage.relationshipToParent') AS rel,
                COALESCE(p.title, t.project_id) AS project
            FROM orchestration_v2_projection_runs r
            LEFT JOIN orchestration_v2_projection_threads t ON t.thread_id = r.thread_id
            LEFT JOIN projection_projects p ON p.project_id = t.project_id
            WHERE r.status IN ('running', 'starting', 'preparing', 'queued', 'waiting')
            """
        )
        running_top = 0
        running_sub = 0
        queued = 0
        projects: set[str] = set()
        models: set[str] = set()
        for status, provider, model, rel, project in cur.fetchall():
            if status == "queued":
                queued += 1
                continue
            if rel == "subagent":
                running_sub += 1
            else:
                running_top += 1
            if project:
                projects.add(str(project))
            if model or provider:
                models.add(str(model or provider))

        # Count active top-level threads currently waiting for human response.
        waiting_row = conn.execute(
            """
            WITH active_top AS (
                SELECT thread_id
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
            SELECT COUNT(*)
            FROM latest_run lr
            LEFT JOIN latest_human lh ON lh.thread_id = lr.thread_id
            WHERE lr.rn = 1
              AND lr.status = 'completed'
              AND lr.completed_at IS NOT NULL
              AND (lh.last_human_at IS NULL OR lh.last_human_at < lr.completed_at)
            """
        ).fetchone()
        waiting_count = int(waiting_row[0]) if waiting_row else 0

        running_total = running_top + running_sub
        state = "running" if running_total > 0 else ("waiting_on_user" if waiting_count > 0 else "idle")
        return {
            "status": state,
            "running_total": running_total,
            "running_top_level": running_top,
            "running_subagents": running_sub,
            "queued": queued,
            "waiting_for_user": waiting_count,
            "projects": ", ".join(sorted(projects))[:160],
            "models": ", ".join(sorted(models))[:160],
        }
    except Exception:
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Personal telemetry enricher for ActivityWatch")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5600)
    parser.add_argument("--interval", type=float, default=5.0)
    parser.add_argument("--t3-db", default=str(Path.home() / ".t3/userdata/statev2.sqlite"))
    parser.add_argument("--pomodoro-state", default=str(Path.home() / ".local/state/graphide-shell/pomodoro.json"))
    parser.add_argument("--pactl", default="pactl")
    parser.add_argument("--playerctl", default="playerctl")
    parser.add_argument("--pgrep", default="pgrep")
    parser.add_argument("--dbus-monitor", default="dbus-monitor")
    args = parser.parse_args()

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    hostname = socket.gethostname()
    aw = AWClient(args.host, args.port, hostname)
    sleep_watcher = SleepWatcher(args.dbus_monitor)
    sleep_watcher.start()

    session_bucket = f"aw-watcher-session_{hostname}"
    media_bucket = f"aw-watcher-media_{hostname}"
    pomo_bucket = f"aw-watcher-pomodoro_{hostname}"
    t3_bucket = f"aw-watcher-t3code_{hostname}"
    markers_bucket = f"aw-watcher-markers_{hostname}"

    t3_db = Path(args.t3_db)
    pomo_path = Path(args.pomodoro_state)

    last_wall = time.time()
    tick = 0

    try:
        while RUNNING:
            now_wall = time.time()
            now_dt = utc_now()
            gap = now_wall - last_wall
            if gap > max(25.0, args.interval * 4):
                # Record a clean sleeping interval covering a suspend/resume jump.
                sleep_start = datetime.fromtimestamp(last_wall, tz=timezone.utc)
                aw.post_event(session_bucket, "session.status", sleep_start, gap, {"status": "sleeping", "source": "clock-jump"})
            last_wall = now_wall

            aw.ensure_bucket(markers_bucket, "personal.marker", client_name="telem")

            if sleep_watcher.is_sleeping():
                sess_status = "sleeping"
            elif is_locked(args.pgrep):
                sess_status = "locked"
            else:
                sess_status = "active"
            aw.heartbeat(session_bucket, "session.status", {"status": sess_status}, pulsetime=args.interval * 3, timestamp=now_dt)

            if sess_status != "sleeping":
                media = read_media_state(args.pactl, args.playerctl)
                aw.heartbeat(media_bucket, "media.status", media, pulsetime=args.interval * 3, timestamp=now_dt)

                pomo = read_pomodoro_state(pomo_path)
                if pomo is not None:
                    aw.heartbeat(pomo_bucket, "pomodoro.status", pomo, pulsetime=args.interval * 3, timestamp=now_dt)

                if tick % 2 == 0:
                    t3_state = read_t3_live_state(t3_db)
                    if t3_state is not None:
                        aw.heartbeat(t3_bucket, "t3code.status", t3_state, pulsetime=args.interval * 5, timestamp=now_dt)

            tick += 1
            for _ in range(int(args.interval * 2)):
                if not RUNNING:
                    break
                time.sleep(0.5)
    finally:
        sleep_watcher.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
