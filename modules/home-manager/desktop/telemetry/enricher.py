#!/usr/bin/env python3
"""Passive enricher daemon for ActivityWatch on NixOS/Hyprland (v2).

Publishes lightweight heartbeats to local aw-server for:
- Session lock / suspend state (hyprlock + logind PrepareForSleep + clock jump)
- Active calls and media playback (PipeWire mic/sink via pactl + playerctl)
- Active terminal foreground process, CWD, and git repo (aw-watcher-terminal_<host>)
- Pomodoro focus clock state (~/.local/state/graphide-shell/pomodoro.json)
- Live T3 Code agent activity (~/.t3/userdata/statev2.sqlite, read-only)

Also runs a tiny loopback-only CORS forwarder on 127.0.0.1:<proxy_port>
strictly for T3 Code's renderer hook (aw-watcher-t3-activity_* and /api/0/info)
so ephemeral localhost Electron origins never hit aw-server-rust CORS 403s.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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

TERMINAL_CLASSES = {"kitty", "foot", "alacritty", "ghostty", "wezterm", "org.wezfurlong.wezterm"}
SHELL_NAMES = {"zsh", "bash", "sh", "fish", "dash", "nu", "tmux"}
WRAPPER_NAMES = {"node", "python", "python3", "python3.11", "python3.12", "python3.13", "bun", "deno", "ruby", "env"}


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

    def _req(self, method: str, path: str, body: dict | list | None = None, timeout: float = 3.0):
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
            self.created.discard(bucket_id)
            return False

    def post_event(self, bucket_id: str, event_type: str, start: datetime, duration: float, data: dict) -> bool:
        if not self.ensure_bucket(bucket_id, event_type):
            return False
        payload = [{
            "timestamp": iso_utc(start),
            "duration": max(0.0, float(duration)),
            "data": data,
        }]
        try:
            path = f"/buckets/{urllib.parse.quote(bucket_id, safe='')}/events"
            self._req("POST", path, payload)
            return True
        except Exception:
            self.created.discard(bucket_id)
            return False


def start_cors_forwarder(
    aw_host: str,
    aw_port: int,
    proxy_port: int,
    kpi_service=None,
    attention_service=None,
) -> ThreadingHTTPServer | None:
    """Loopback-only forwarder allowing T3 Code renderer/server to reach AW and KPI gate API."""
    upstream = f"http://{aw_host}:{aw_port}"
    allowed_re = re.compile(r"^/api/0/(info|buckets/aw-watcher-t3-activity_[^/?#]+(/(events|heartbeat))?(\?.*)?)$")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _fmt, *_args):
            return

        def _send_cors(self):
            origin = self.headers.get("Origin") or "*"
            # Allow only loopback or Electron app/file origins.
            if origin in ("null", "*") or re.match(r"^(https?://(127\.0\.0\.1|localhost)(:\d+)?|file://|app://)", origin):
                self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")

        def _send_json(self, status: int, payload: dict):
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self._send_cors()
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(min(length, 262144))
            try:
                parsed = json.loads(raw.decode("utf-8"))
                return parsed if isinstance(parsed, dict) else {}
            except Exception:
                return {}

        def _handle_kpi_gate(self, method: str) -> bool:
            path = urllib.parse.urlparse(self.path).path
            if not path.startswith("/api/kpi-gate/"):
                return False
            if kpi_service is None:
                self._send_json(503, {"error": "kpi_gate_unavailable"})
                return True
            try:
                if method == "GET" and path == "/api/kpi-gate/state":
                    self._send_json(200, kpi_service.get_state())
                    return True
                if method == "GET" and path == "/api/kpi-gate/prompt-context":
                    self._send_json(200, kpi_service.get_prompt_context())
                    return True
                if method == "POST" and path == "/api/kpi-gate/verdict":
                    body = self._read_json()
                    import kpi_gate
                    res = kpi_gate.record_verdict(
                        body.get("threadId") or body.get("thread_id") or "",
                        body.get("kpiGate") or body.get("verdict") or "",
                        reason=body.get("kpiReason") or body.get("reason") or "",
                        source=body.get("source") or "t3-title",
                        model=body.get("model") or "",
                        environment_id=body.get("environmentId") or body.get("environment_id") or "",
                        project=body.get("project") or body.get("projectTitle") or "",
                        title=body.get("title") or "",
                        prompt_count=int(body.get("promptCount") or body.get("prompt_count") or 0),
                        kpi_date=body.get("kpiDate") or body.get("kpi_date"),
                        goals_hash=body.get("goalsHash") or body.get("goals_hash") or "",
                        db_path=kpi_service.triage_db,
                    )
                    self._send_json(200, {"ok": True, "verdict": res})
                    return True
                if method == "POST" and path == "/api/kpi-gate/classify":
                    body = self._read_json()
                    items = body.get("threads") if isinstance(body.get("threads"), list) else [body]
                    out = {}
                    for it in items[:50]:
                        if not isinstance(it, dict):
                            continue
                        tid = str(it.get("threadId") or it.get("thread_id") or "").strip()
                        if tid:
                            out[tid] = kpi_service.enqueue_classify(it)
                    self._send_json(200, {"ok": True, "results": out})
                    return True
                if method == "POST" and path == "/api/kpi-gate/override":
                    body = self._read_json()
                    import kpi_gate
                    tids = body.get("threadIds") if isinstance(body.get("threadIds"), list) else [body.get("threadId") or body.get("thread_id")]
                    verdict = str(body.get("verdict") or "")
                    note = str(body.get("note") or "")
                    results = []
                    for tid in tids:
                        if tid:
                            results.append(kpi_gate.set_kpi_override(str(tid), verdict, note=note, db_path=kpi_service.triage_db))
                    self._send_json(200, {"ok": True, "results": results, "state": kpi_service.get_state()})
                    return True
                if method == "POST" and path in ("/api/kpi-gate/unlock", "/api/kpi-gate/pause"):
                    body = self._read_json()
                    import kpi_gate
                    duration = body.get("duration")
                    if duration is None and body.get("until"):
                        duration = str(body.get("until"))
                    minutes = body.get("minutes")
                    seconds = body.get("seconds")
                    reason = str(body.get("reason") or body.get("note") or "")
                    res = kpi_gate.set_manual_unlock(
                        reason=reason,
                        db_path=kpi_service.triage_db,
                        duration=str(duration) if duration is not None else None,
                        minutes=float(minutes) if minutes is not None else None,
                        seconds=float(seconds) if seconds is not None else None,
                    )
                    self._send_json(200, {"ok": True, "unlock": res, "state": kpi_service.get_state()})
                    return True
                if method == "POST" and path in ("/api/kpi-gate/lock", "/api/kpi-gate/resume"):
                    import kpi_gate
                    cleared = kpi_gate.clear_manual_unlock(db_path=kpi_service.triage_db)
                    self._send_json(200, {"ok": True, "cleared": cleared, "state": kpi_service.get_state()})
                    return True
                if method == "POST" and path == "/api/kpi-gate/refresh":
                    kpi = kpi_service.refresh_kpi()
                    self._send_json(200, {"ok": True, "kpi": kpi})
                    return True
                self._send_json(404, {"error": "not_found"})
                return True
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
                return True
            except Exception as exc:
                self._send_json(500, {"error": str(exc)})
                return True

        def do_OPTIONS(self):
            self.send_response(204)
            self._send_cors()
            self.end_headers()

        def _handle_thread_attention(self, method: str) -> bool:
            path = urllib.parse.urlparse(self.path).path
            if not path.startswith("/api/thread-attention/"):
                return False
            if attention_service is None:
                self._send_json(503, {"error": "thread_attention_unavailable"})
                return True
            try:
                import thread_attention
                if method == "GET" and path == "/api/thread-attention/state":
                    self._send_json(200, attention_service.get_state())
                    return True
                if method == "POST" and path == "/api/thread-attention/priority":
                    body = self._read_json()
                    tid = str(body.get("threadId") or body.get("thread_id") or "").strip()
                    pri = body.get("priority")
                    reason = body.get("reason")
                    bg = body.get("background")
                    if bg is not None and not isinstance(bg, bool):
                        bg = str(bg).strip().lower() in ("1", "true", "yes", "on")
                    source = str(body.get("source") or "agent").strip() or "agent"
                    res = thread_attention.set_thread_priority(
                        tid,
                        priority=str(pri) if pri is not None else None,
                        reason=str(reason) if reason is not None else None,
                        background=bg,
                        source=source,
                        db_path=attention_service.triage_db,
                        settings_path=attention_service.settings_path,
                    )
                    self._send_json(200, {"ok": True, **res, "state": attention_service.get_state()})
                    return True
                if method == "POST" and path == "/api/thread-attention/clear-critical":
                    body = self._read_json()
                    tid = str(body.get("threadId") or body.get("thread_id") or "").strip()
                    res = thread_attention.set_thread_priority(
                        tid,
                        priority="clear_critical",
                        source=str(body.get("source") or "manual"),
                        db_path=attention_service.triage_db,
                        settings_path=attention_service.settings_path,
                    )
                    self._send_json(200, {"ok": True, **res, "state": attention_service.get_state()})
                    return True
                if method == "POST" and path == "/api/thread-attention/idle-only":
                    body = self._read_json()
                    tids = body.get("threadIds") if isinstance(body.get("threadIds"), list) else [body.get("threadId") or body.get("thread_id")]
                    idle_only = bool(body.get("idleOnly"))
                    results = thread_attention.set_threads_idle_only(
                        [str(t) for t in tids if t],
                        idle_only,
                        db_path=attention_service.triage_db,
                    )
                    self._send_json(200, {"ok": True, "results": results, "state": attention_service.get_state()})
                    return True
                if method == "POST" and path == "/api/thread-attention/refresh":
                    if kpi_service is not None:
                        kpi_service.refresh_kpi()
                    attention_service.refresh_todos()
                    attention_service.sync_settings_critical()
                    self._send_json(200, {"ok": True, "state": attention_service.get_state()})
                    return True
                self._send_json(404, {"error": "not_found"})
                return True
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
                return True
            except Exception as exc:
                self._send_json(500, {"error": str(exc)})
                return True

        def _proxy(self, method: str):
            if self._handle_thread_attention(method):
                return
            if self._handle_kpi_gate(method):
                return
            if not allowed_re.match(self.path):
                self.send_response(403)
                self._send_cors()
                self.end_headers()
                return
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(min(length, 262144)) if length > 0 else None
            headers = {}
            if body is not None:
                headers["Content-Type"] = self.headers.get("Content-Type") or "application/json"
            req = urllib.request.Request(f"{upstream}{self.path}", data=body, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=3.0) as resp:
                    raw = resp.read()
                    self.send_response(resp.status)
                    self._send_cors()
                    self.send_header("Content-Type", resp.headers.get("Content-Type", "application/json"))
                    self.end_headers()
                    if raw:
                        self.wfile.write(raw)
            except urllib.error.HTTPError as exc:
                raw = exc.read()
                self.send_response(exc.code)
                self._send_cors()
                self.end_headers()
                if raw:
                    self.wfile.write(raw)
            except Exception:
                self.send_response(502)
                self._send_cors()
                self.end_headers()

        def do_GET(self):
            self._proxy("GET")

        def do_POST(self):
            self._proxy("POST")

    try:
        srv = ThreadingHTTPServer(("127.0.0.1", proxy_port), Handler)
        srv.daemon_threads = True
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        return srv
    except Exception:
        return None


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
    ignore_capture = {"cava", "easyeffects", "pavucontrol", "pw-top", "pipewire", "meeting-recorder"}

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


def _read_proc_stat(pid: int) -> tuple[str, int, int, int] | None:
    """Return (comm, ppid, pgrp, tpgid) from /proc/<pid>/stat."""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="ignore")
        rparen = raw.rfind(")")
        lparen = raw.find("(")
        if lparen < 0 or rparen < 0:
            return None
        comm = raw[lparen + 1:rparen]
        fields = raw[rparen + 2:].split()
        # fields[0]=state, [1]=ppid, [2]=pgrp, [3]=session, [4]=tty_nr, [5]=tpgid
        return comm, int(fields[1]), int(fields[2]), int(fields[5])
    except Exception:
        return None


def _friendly_cmd(pid: int, comm: str) -> str:
    c = comm.lstrip(".").removesuffix("-wrapped")
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        parts = [p.decode("utf-8", "ignore") for p in raw.split(b"\0") if p]
        if parts:
            arg0 = os.path.basename(parts[0]).lstrip(".").removesuffix("-wrapped")
            if arg0 and arg0 not in WRAPPER_NAMES:
                c = arg0
            elif len(parts) >= 2:
                for tok in parts[1:4]:
                    if not tok.startswith("-"):
                        base = os.path.basename(tok)
                        if base:
                            c = base
                            break
    except Exception:
        pass
    return c[:64]


def _nearest_git_root(cwd: str) -> tuple[str, str]:
    if not cwd:
        return "", ""
    p = Path(cwd)
    home = Path.home()
    while True:
        if (p / ".git").exists():
            return p.name, str(p)
        if p == p.parent or p == home:
            break
        p = p.parent
    return "", ""


def read_terminal_state(hyprctl_bin: str) -> dict | None:
    """When active Hyprland window is a terminal, resolve foreground process + CWD + git repo."""
    if not hyprctl_bin:
        return None
    try:
        out = subprocess.check_output([hyprctl_bin, "activewindow", "-j"], text=True, stderr=subprocess.DEVNULL, timeout=1.5)
        win = json.loads(out)
    except Exception:
        return None
    if not isinstance(win, dict) or not win.get("pid"):
        return None

    cls = str(win.get("class") or "").strip()
    if cls.lower() not in TERMINAL_CLASSES:
        return None

    term_pid = int(win["pid"])
    children: dict[int, list[int]] = defaultdict(list)
    stats: dict[int, tuple[str, int, int, int]] = {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        p = int(entry)
        st = _read_proc_stat(p)
        if st is not None:
            stats[p] = st
            children[st[1]].append(p)

    # Collect descendants of the terminal emulator PID.
    desc: list[int] = []
    stack = list(children.get(term_pid, []))
    while stack:
        cur = stack.pop()
        desc.append(cur)
        stack.extend(children.get(cur, []))
    if not desc:
        return None

    # Prefer processes belonging to a child's foreground process group (tpgid > 0).
    tpgids = {stats[p][3] for p in desc if p in stats and stats[p][3] > 0}
    fg_candidates = [p for p in desc if p in stats and stats[p][2] in tpgids]
    if not fg_candidates:
        fg_candidates = desc

    # Pick the deepest / newest non-shell foreground process; fall back to shell.
    non_shells = [p for p in fg_candidates if _friendly_cmd(p, stats[p][0]).lower() not in SHELL_NAMES]
    chosen = max(non_shells) if non_shells else max(fg_candidates)
    fg_cmd = _friendly_cmd(chosen, stats[chosen][0])
    try:
        fg_cwd = os.readlink(f"/proc/{chosen}/cwd")
    except Exception:
        fg_cwd = ""
    git_repo, git_root = _nearest_git_root(fg_cwd)

    return {
        "term_app": cls,
        "fg_cmd": fg_cmd,
        "fg_cwd": fg_cwd[:240],
        "git_repo": git_repo[:80],
        "git_root": git_root[:240],
        "title": str(win.get("title") or "")[:140],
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
    parser.add_argument("--proxy-port", type=int, default=5601)
    parser.add_argument("--interval", type=float, default=3.0)
    parser.add_argument("--t3-db", default=str(Path.home() / ".t3/userdata/statev2.sqlite"))
    parser.add_argument("--pomodoro-state", default=str(Path.home() / ".local/state/graphide-shell/pomodoro.json"))
    parser.add_argument("--pactl", default="pactl")
    parser.add_argument("--playerctl", default="playerctl")
    parser.add_argument("--pgrep", default="pgrep")
    parser.add_argument("--hyprctl", default="hyprctl")
    parser.add_argument("--dbus-monitor", default="dbus-monitor")
    parser.add_argument("--nmcli", default="nmcli")
    args = parser.parse_args()

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    hostname = socket.gethostname()
    aw = AWClient(args.host, args.port, hostname)
    t3_db = Path(args.t3_db)
    kpi_svc = None
    try:
        import kpi_gate
        kpi_svc = kpi_gate.KpiGateService(t3_db=t3_db)
        kpi_svc.start()
    except Exception:
        kpi_svc = None
    attention_svc = None
    try:
        import thread_attention
        attention_svc = thread_attention.ThreadAttentionService(kpi_service=kpi_svc)
        attention_svc.start()
    except Exception:
        attention_svc = None
    proxy_srv = start_cors_forwarder(
        args.host,
        args.port,
        args.proxy_port,
        kpi_service=kpi_svc,
        attention_service=attention_svc,
    )
    sleep_watcher = SleepWatcher(args.dbus_monitor)
    sleep_watcher.start()

    # Background mobile/venue sync + laptop Wi-Fi venue sensor (never blocks 3s desktop loop).
    def _mobile_sync_loop():
        try:
            import mobile_sync
        except Exception:
            return
        wifi_bucket = f"aw-watcher-wifi_{hostname}"
        last_pushed_bssid = ""
        last_push_ts = 0.0
        last_work_hb_ts = 0.0
        while RUNNING:
            try:
                if not sleep_watcher.is_sleeping():
                    wifi = mobile_sync.read_wifi_state(args.nmcli)
                    aw.heartbeat(wifi_bucket, "wifi.status", wifi, pulsetime=90.0)
                    now_ts = time.time()
                    bssid = str(wifi.get("bssid") or "")
                    ssid = str(wifi.get("ssid") or "")
                    if wifi.get("connected") and (bssid or ssid):
                        if bssid != last_pushed_bssid or (now_ts - last_push_ts) >= 180.0:
                            hub = mobile_sync.HubClient()
                            if hub.configured():
                                try:
                                    hub.post_laptop_wifi(hostname, ssid, bssid, ts=now_ts)
                                    last_pushed_bssid = bssid
                                    last_push_ts = now_ts
                                except Exception:
                                    pass
                    if (now_ts - last_work_hb_ts) >= 60.0:
                        try:
                            import wake_guard_client
                            wake_guard_client.push_desktop_heartbeat(
                                hostname=hostname,
                                aw_url=f"http://{args.host}:{args.port}",
                            )
                            last_work_hb_ts = now_ts
                        except Exception:
                            pass
                    mobile_sync.sync_from_hub(aw_client=aw, hostname=hostname)
            except Exception:
                pass
            for _ in range(60):
                if not RUNNING:
                    break
                time.sleep(0.5)

    mobile_thread = threading.Thread(target=_mobile_sync_loop, daemon=True)
    mobile_thread.start()

    session_bucket = f"aw-watcher-session_{hostname}"
    media_bucket = f"aw-watcher-media_{hostname}"
    term_bucket = f"aw-watcher-terminal_{hostname}"
    pomo_bucket = f"aw-watcher-pomodoro_{hostname}"
    t3_bucket = f"aw-watcher-t3code_{hostname}"
    markers_bucket = f"aw-watcher-markers_{hostname}"

    pomo_path = Path(args.pomodoro_state)

    last_wall = time.time()
    tick = 0

    try:
        while RUNNING:
            now_wall = time.time()
            now_dt = utc_now()
            gap = now_wall - last_wall
            if gap > max(25.0, args.interval * 5):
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
            aw.heartbeat(session_bucket, "session.status", {"status": sess_status}, pulsetime=args.interval * 4, timestamp=now_dt)

            if sess_status != "sleeping":
                # Terminal attribution every tick (fast /proc inspection).
                term = read_terminal_state(args.hyprctl)
                if term is not None:
                    aw.heartbeat(term_bucket, "terminal.context", term, pulsetime=args.interval * 3, timestamp=now_dt)

                # Media/calls and Pomodoro every 2nd tick (~6s).
                if tick % 2 == 0:
                    media = read_media_state(args.pactl, args.playerctl)
                    aw.heartbeat(media_bucket, "media.status", media, pulsetime=args.interval * 4, timestamp=now_dt)

                    pomo = read_pomodoro_state(pomo_path)
                    if pomo is not None:
                        aw.heartbeat(pomo_bucket, "pomodoro.status", pomo, pulsetime=args.interval * 4, timestamp=now_dt)

                # Live T3 Code snapshot every 3rd tick (~9s).
                if tick % 3 == 0:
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
        if attention_svc is not None:
            try:
                attention_svc.stop()
            except Exception:
                pass
        if kpi_svc is not None:
            try:
                kpi_svc.stop()
            except Exception:
                pass
        if proxy_srv is not None:
            try:
                proxy_srv.shutdown()
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
