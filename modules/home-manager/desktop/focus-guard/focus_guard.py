#!/usr/bin/env python3
"""Hyprland anti-switching focus guard daemon and `focus-lock` CLI.

Always allows T3 Code (`com.t3tools.T3Code`), system utilities, auth/security
popups, and active voice/video calls. Enforces:
  1. Always-on anti-ping-pong switch-storm circuit breaker (rolling 60s / 5m)
  2. Workday Comms Gate (quarantines Signal/Proton/Slack outside comms windows)
  3. Timed strict lock modes (`reading`, `outbound`, `ci`, `pin`, `comms`)
  4. Automatic morning cafe reading lock (08:25-09:25 PT, Mon-Fri, once/day)
"""

from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass
from datetime import datetime, time as dtime
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

PT_TZ = ZoneInfo("America/Los_Angeles")

STATE_DIR = Path(os.environ.get("FOCUS_GUARD_STATE_DIR", str(Path.home() / ".local/state/focus-guard")))
STATE_FILE = STATE_DIR / "state.json"
EVENTS_FILE = STATE_DIR / "events.jsonl"
PID_FILE = STATE_DIR / "daemon.pid"

HYPRCTL = os.environ.get("FOCUS_GUARD_HYPRCTL", "hyprctl")
NOTIFY_SEND = os.environ.get("FOCUS_GUARD_NOTIFY", "notify-send")
PACTL = os.environ.get("FOCUS_GUARD_PACTL", "pactl")
TELEM = os.environ.get("FOCUS_GUARD_TELEM", "telem")

# Always allowed in every mode (T3 Code is explicitly whitelisted for scheduling).
ALWAYS_ALLOWED_CLASSES = {
    "com.t3tools.t3code",
    "t3code",
    "rofi",
    "xdg-desktop-portal",
    "xdg-desktop-portal-gnome",
    "xdg-desktop-portal-gtk",
    "polkit-gnome-authentication-agent-1",
    "org.kde.polkit-kde-authentication-agent-1",
    "nm-applet",
    "nm-connection-editor",
    "org.pulseaudio.pavucontrol",
    "pavucontrol",
    "org.gnome.settings",
    "hyprlock",
    "graphide-shell",
    "com.github.aylur.ags",
    "imv",
    "slurp",
    "grim",
    "org.gnome.calculator",
}

ALWAYS_ALLOWED_TITLE_PATTERNS = (
    re.compile(r"bitwarden", re.I),
    re.compile(r"authentication required", re.I),
    re.compile(r"polkit", re.I),
    re.compile(r"ben-alarm|founder alarm", re.I),
)

# Proton Mail is excluded from auto-quarantine so meeting links are never blocked.
COMMS_CLASSES = {
    "signal",
    "com.slack.slack",
    "slack",
    "discord",
    "vesktop",
    "fractal",
    "telegramdesktop",
    "org.telegram.desktop",
}

GAME_OR_DRIFT_CLASSES = {
    "steam",
    "org.prismlauncher.prismlauncher",
    "prismlauncher",
    "sober",
    "org.vinegarhq.sober",
    "lutris",
    "minecraft",
}

BROWSER_CLASSES = {
    "librewolf",
    "firefox",
    "brave-browser",
    "google-chrome",
    "chromium",
    "chromium-browser",
    "zen",
}

READER_CLASSES = {
    "calibre",
    "calibre-ebook-viewer",
    "zathura",
    "org.pwmt.zathura",
    "foliate",
    "com.github.johnfactotum.foliate",
    "evince",
    "org.gnome.evince",
    "okular",
    "org.kde.okular",
    "obsidian",
    "sioyek",
}

CODING_CLASSES = {
    "kitty",
    "foot",
    "footclient",
    "alacritty",
    "graphide",
    "neovide",
    "code",
    "codium",
}

# Pure entertainment/shopping distractions blocked during switch storms and strict sprints.
# Prospect research tools (X, Brave Search, GitHub, Bookface, Comms Hub) stay allowed in outbound.
DISTRACTION_TITLE_PATTERNS = (
    re.compile(r"amazon\.com|Amazon\.com", re.I),
    re.compile(r"youtube|yt\.chocolatemoo53|twitch\.tv|crunchyroll|netflix|hulu", re.I),
    re.compile(r"\breddit\b|old\.reddit|news\.ycombinator|hacker news", re.I),
    re.compile(r"wide putin|giphy|tenor", re.I),
)

READING_BLOCKED_BROWSER_PATTERNS = DISTRACTION_TITLE_PATTERNS + (
    re.compile(r"\b/\s*X\b|\bX\s*[-–—]\s*LibreWolf|\bTwitter\b|x\.com", re.I),
    re.compile(r"bookface|ycombinator\.com|qm\.ycombinator", re.I),
    re.compile(r"comms hub|ben-comms-hub|proton mail|gmail|outlook", re.I),
    re.compile(r"\bgithub\b|linear\.app|\bsentry\b|linkedin", re.I),
    re.compile(r"graphide\s*·\s*check-ins|xiaserver", re.I),
)

OUTBOUND_BLOCKED_BROWSER_PATTERNS = DISTRACTION_TITLE_PATTERNS + (
    re.compile(r"workatastartup\.com", re.I),
)

CI_ALLOWED_BROWSER_PATTERNS = (
    re.compile(r"\bgithub\b", re.I),
    re.compile(r"localhost|127\.0\.0\.1", re.I),
    re.compile(r"spacesheep", re.I),
    re.compile(r"nixos|nixpkgs|hyprland|\brust\b|docs\.rs|pkg\.go\.dev|\bmdn\b|postgresql|\bsentry\b|\blinear\b|grafana|\bazure\b|stack\s*overflow|docs\.", re.I),
)

CI_BLOCKED_BROWSER_PATTERNS = DISTRACTION_TITLE_PATTERNS + (
    re.compile(r"bookface|ycombinator\.com|comms hub|ben-comms-hub|proton mail|linkedin", re.I),
)

MODE_BORDERS = {
    "normal": (1, None),  # restored to default_active_border
    "reading": (2, "rgb(fbbf24)"),   # warm amber
    "outbound": (2, "rgb(34d399)"),  # emerald green
    "ci": (2, "rgb(38bdf8)"),        # electric cyan
    "pin": (3, "rgb(a78bfa)"),       # violet tunnel vision
    "comms": (1, "rgb(94a3b8)"),     # muted slate
    "storm": (3, "rgb(f87171)"),     # red circuit breaker
}

DEFAULT_DURATIONS = {
    "reading": 60,
    "outbound": 40,
    "ci": 90,
    "pin": 25,
    "comms": 15,
}


@dataclass(frozen=True)
class Config:
    switches_per_min_limit: int = 6
    switches_per_5m_limit: int = 16
    storm_cooldown_seconds: int = 90
    workday_start: dtime = dtime(8, 30)
    workday_end: dtime = dtime(18, 30)
    comms_windows: tuple[tuple[dtime, dtime], ...] = (
        (dtime(11, 45), dtime(12, 0)),
        (dtime(16, 15), dtime(16, 30)),
    )
    auto_morning_reading: bool = True
    reading_start: dtime = dtime(8, 25)
    reading_end: dtime = dtime(9, 25)
    unlock_delay_seconds: int = 8
    default_border: str = "rgb(529489)"


def _parse_hhmm(raw: str) -> dtime:
    hh, mm = raw.strip().split(":", 1)
    return dtime(int(hh), int(mm))


def _parse_window(raw: str) -> tuple[dtime, dtime]:
    a, b = raw.strip().split("-", 1)
    return _parse_hhmm(a), _parse_hhmm(b)


def load_config() -> Config:
    def _env_int(name: str, default: int) -> int:
        try:
            return int(os.environ.get(name, str(default)))
        except ValueError:
            return default

    workday = os.environ.get("FOCUS_GUARD_WORKDAY", "08:30-18:30")
    wd_start, wd_end = _parse_window(workday)
    raw_windows = os.environ.get("FOCUS_GUARD_COMMS_WINDOWS", "11:45-12:00,16:15-16:30")
    comms_windows = tuple(_parse_window(w) for w in raw_windows.split(",") if "-" in w)
    reading_win = os.environ.get("FOCUS_GUARD_READING_WINDOW", "08:25-09:25")
    r_start, r_end = _parse_window(reading_win)
    auto_read = os.environ.get("FOCUS_GUARD_AUTO_READING", "1").strip().lower() not in ("0", "false", "no")
    return Config(
        switches_per_min_limit=_env_int("FOCUS_GUARD_SW_1M", 6),
        switches_per_5m_limit=_env_int("FOCUS_GUARD_SW_5M", 16),
        storm_cooldown_seconds=_env_int("FOCUS_GUARD_COOLDOWN_S", 90),
        workday_start=wd_start,
        workday_end=wd_end,
        comms_windows=comms_windows,
        auto_morning_reading=auto_read,
        reading_start=r_start,
        reading_end=r_end,
        unlock_delay_seconds=_env_int("FOCUS_GUARD_UNLOCK_DELAY_S", 8),
        default_border=os.environ.get("FOCUS_GUARD_DEFAULT_BORDER", "rgb(529489)"),
    )


def now_pt() -> datetime:
    return datetime.now(PT_TZ)


def in_time_window(t: dtime, start: dtime, end: dtime) -> bool:
    return start <= t < end


def is_workday_comms_gated(dt: datetime, cfg: Config) -> bool:
    """True during Mon-Fri workday hours outside scheduled Comms Windows."""
    if dt.weekday() >= 5:
        return False
    cur = dt.time()
    if not in_time_window(cur, cfg.workday_start, cfg.workday_end):
        return False
    for ws, we in cfg.comms_windows:
        if in_time_window(cur, ws, we):
            return False
    return True


def next_comms_window_label(dt: datetime, cfg: Config) -> str:
    cur = dt.time()
    for ws, _ in sorted(cfg.comms_windows):
        if cur < ws:
            return datetime.combine(dt.date(), ws).strftime("%-I:%M %p PT")
    return datetime.combine(dt.date(), cfg.workday_end).strftime("%-I:%M %p PT")


def is_always_allowed(win_class: str, title: str) -> bool:
    cls = (win_class or "").strip().lower()
    if not cls:
        return True
    if cls in ALWAYS_ALLOWED_CLASSES:
        return True
    if cls.startswith("xdg-desktop-portal"):
        return True
    for pat in ALWAYS_ALLOWED_TITLE_PATTERNS:
        if pat.search(title or ""):
            return True
    return False


def _matches_any(patterns: tuple[re.Pattern[str], ...], text: str) -> bool:
    return any(p.search(text or "") for p in patterns)


def evaluate_window(
    mode: str,
    win_class: str,
    title: str,
    address: str,
    *,
    pinned_address: str = "",
    pinned_class: str = "",
    comms_gated: bool = False,
    storm_active: bool = False,
    call_active: bool = False,
) -> tuple[bool, str, str]:
    """Return (allowed, action, reason). action is 'allow', 'quarantine', or 'bounce'."""
    cls = (win_class or "").strip().lower()
    ttl = title or ""

    if is_always_allowed(cls, ttl):
        return True, "allow", "always_allowed"

    # Never interrupt a live voice/video call.
    if call_active and (cls in COMMS_CLASSES or cls in BROWSER_CLASSES):
        return True, "allow", "active_call"

    # Explicit timed Comms pass allows comms apps + normal browsing.
    if mode == "comms":
        if cls in GAME_OR_DRIFT_CLASSES:
            return False, "quarantine", "game blocked during comms pass"
        return True, "allow", "comms_pass"

    # Tunnel-vision pin mode: ONLY pinned window + T3 Code.
    if mode == "pin":
        if pinned_address and address and address.lower() == pinned_address.lower():
            return True, "allow", "pinned_window"
        if not pinned_address and pinned_class and cls == pinned_class.lower():
            return True, "allow", "pinned_class"
        if cls in COMMS_CLASSES or cls in GAME_OR_DRIFT_CLASSES:
            return False, "quarantine", f"tunnel pin active ({pinned_class or 'focus window'})"
        return False, "bounce", f"tunnel pin active ({pinned_class or 'focus window'})"

    # Reading lock: books/readers + non-work browser reading + T3 Code.
    if mode == "reading":
        if cls in COMMS_CLASSES or cls in GAME_OR_DRIFT_CLASSES or cls in CODING_CLASSES:
            return False, "quarantine", "reading hour: stay in reading material (T3Code allowed)"
        if cls in READER_CLASSES:
            return True, "allow", "reader_app"
        if cls in BROWSER_CLASSES:
            if _matches_any(READING_BLOCKED_BROWSER_PATTERNS, ttl):
                return False, "bounce", "reading hour: work/social tab blocked"
            return True, "allow", "reading_browser"
        return False, "bounce", f"reading hour: {win_class} deferred"

    # Outbound sprint lock: T3 Code + kitty + Comms Hub/prospect browser; no Signal/Proton/X/arXiv.
    if mode == "outbound":
        if cls in COMMS_CLASSES or cls in GAME_OR_DRIFT_CLASSES:
            return False, "quarantine", "outbound sprint: Signal/Proton/Slack gated"
        if cls in CODING_CLASSES:
            return True, "allow", "outbound_terminal"
        if cls in BROWSER_CLASSES:
            if _matches_any(OUTBOUND_BLOCKED_BROWSER_PATTERNS, ttl):
                return False, "bounce", "outbound sprint: distraction/paper tab blocked"
            return True, "allow", "outbound_browser"
        return False, "bounce", f"outbound sprint: {win_class} deferred"

    # Systems Engineering (CI) lock: terminals/editors/T3 + dev docs browser only.
    if mode == "ci":
        if cls in COMMS_CLASSES or cls in GAME_OR_DRIFT_CLASSES:
            return False, "quarantine", "CI deep work: comms/games gated"
        if cls in CODING_CLASSES:
            return True, "allow", "ci_coding_app"
        if cls in BROWSER_CLASSES:
            if _matches_any(CI_BLOCKED_BROWSER_PATTERNS, ttl):
                return False, "bounce", "CI deep work: non-engineering tab blocked"
            if _matches_any(CI_ALLOWED_BROWSER_PATTERNS, ttl):
                return True, "allow", "ci_dev_docs"
            return False, "bounce", "CI deep work: only dev/docs tabs allowed"
        return False, "bounce", f"CI deep work: {win_class} deferred"

    # Normal mode with always-on Switch-Storm Circuit Breaker + Workday Comms Gate.
    # Never bounce normal browser <-> T3Code <-> terminal research switching!
    if storm_active:
        if cls in COMMS_CLASSES or cls in GAME_OR_DRIFT_CLASSES:
            return False, "quarantine", "switch-storm cooldown: stay out of comms/games"
        if cls in BROWSER_CLASSES and _matches_any(DISTRACTION_TITLE_PATTERNS, ttl):
            return False, "bounce", "switch-storm cooldown: entertainment/shopping tab blocked"

    if comms_gated and cls in COMMS_CLASSES:
        return False, "quarantine", "workday comms gate active"

    if comms_gated and cls in GAME_OR_DRIFT_CLASSES:
        return False, "quarantine", "workday hours: gaming blocked"

    return True, "allow", "normal"


def read_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {
            "mode": "normal",
            "expires_at": 0.0,
            "started_at": 0.0,
            "pinned_address": "",
            "pinned_class": "",
            "comms_gate_enabled": True,
            "auto_reading_done_date": "",
            "blocked_in_session": 0,
            "switches_today": 0,
            "blocked_today": 0,
            "storms_today": 0,
            "stats_date": now_pt().strftime("%Y-%m-%d"),
        }


def write_state(state: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    tmp.replace(STATE_FILE)


def append_event(kind: str, **fields: object) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    rec = {"ts": now_pt().isoformat(), "kind": kind, **fields}
    with EVENTS_FILE.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec) + "\n")


def notify(title: str, body: str, urgency: str = "normal", timeout_ms: int = 3500) -> None:
    try:
        subprocess.Popen(
            [NOTIFY_SEND, "-a", "focus-guard", "-u", urgency, "-t", str(timeout_ms), title, body],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


def hyprctl_json(*args: str) -> object | None:
    try:
        out = subprocess.check_output([HYPRCTL, *args, "-j"], stderr=subprocess.DEVNULL, text=True, timeout=2.0)
        return json.loads(out)
    except Exception:
        return None


def hyprctl_eval(lua_code: str) -> bool:
    try:
        res = subprocess.run(
            [HYPRCTL, "eval", lua_code],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
        )
        return res.returncode == 0
    except Exception:
        return False


def _lua_str(val: str) -> str:
    return json.dumps(val)


def move_window_silent(address: str, workspace: str) -> bool:
    if not address:
        return False
    addr = address if address.startswith("0x") else f"0x{address}"
    lua = (
        f"local w = hl.get_window({_lua_str('address:' + addr)}); "
        f"if w then hl.dispatch(hl.dsp.window.move({{ workspace = {_lua_str(workspace)}, follow = false, window = w }})) end"
    )
    return hyprctl_eval(lua)


def focus_window_address(address: str) -> bool:
    if not address:
        return False
    addr = address if address.startswith("0x") else f"0x{address}"
    lua = (
        f"local w = hl.get_window({_lua_str('address:' + addr)}); "
        f"if w then hl.dispatch(hl.dsp.focus({{ window = w }})) end"
    )
    return hyprctl_eval(lua)


def focus_t3code() -> bool:
    lua = (
        "local ws = hl.get_windows({ class = 'com.t3tools.T3Code' }); "
        "if #ws > 0 then hl.dispatch(hl.dsp.focus({ window = ws[1] })) end"
    )
    return hyprctl_eval(lua)


def set_border(mode_key: str, default_border: str) -> None:
    size, color = MODE_BORDERS.get(mode_key, (1, None))
    col = color or default_border
    hyprctl_eval(f"hl.config({{ general = {{ border_size = {size}, col = {{ active_border = {_lua_str(col)} }} }} }})")


def set_active_workspace_monocle() -> None:
    ws = hyprctl_json("activeworkspace")
    if not isinstance(ws, dict):
        return
    name = str(ws.get("name") or ws.get("id") or "")
    if not name:
        return
    sel = name if name.startswith("special:") or name.isdigit() else f"name:{name}"
    hyprctl_eval(f"hl.workspace_rule({{ workspace = {_lua_str(sel)}, layout = 'monocle' }})")


def release_comms_windows() -> int:
    clients = hyprctl_json("clients")
    if not isinstance(clients, list):
        return 0
    moved = 0
    for c in clients:
        cls = str(c.get("class") or "").lower()
        ws_name = str((c.get("workspace") or {}).get("name") or "")
        if cls in COMMS_CLASSES and ws_name.startswith("special:"):
            if move_window_silent(str(c.get("address") or ""), "5"):
                moved += 1
    return moved


def quarantine_comms_windows() -> int:
    clients = hyprctl_json("clients")
    if not isinstance(clients, list):
        return 0
    moved = 0
    for c in clients:
        cls = str(c.get("class") or "").lower()
        ws_name = str((c.get("workspace") or {}).get("name") or "")
        if cls in COMMS_CLASSES and ws_name != "special:comms":
            if move_window_silent(str(c.get("address") or ""), "special:comms"):
                moved += 1
    return moved


def is_mic_call_active() -> bool:
    try:
        out = subprocess.check_output(
            [PACTL, "list", "source-outputs"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=1.5,
        )
        low = out.lower()
        if "source output #" not in low:
            return False
        # Ignore silent/corked/peak-meter monitors; look for active voice capture.
        return any(k in low for k in ("ringrtc", "webrtc", "signal", "zoom", "meet", "discord", "chrome", "librewolf"))
    except Exception:
        return False


def detect_default_border(fallback: str) -> str:
    opt = hyprctl_json("getoption", "general:col.active_border")
    if isinstance(opt, dict):
        grad = str(opt.get("gradient") or "").strip()
        # Format: "ff529489 0deg"
        if grad and len(grad.split()[0]) == 8:
            hex8 = grad.split()[0]
            return f"rgb({hex8[2:]})"
    return fallback


def find_hypr_socket2() -> Path | None:
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    xdg = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    if sig:
        sock = xdg / "hypr" / sig / ".socket2.sock"
        if sock.exists():
            return sock
    hypr_dir = xdg / "hypr"
    if hypr_dir.is_dir():
        cands = sorted(hypr_dir.glob("*/.socket2.sock"), key=lambda p: p.stat().st_mtime, reverse=True)
        if cands:
            return cands[0]
    return None


def signal_daemon() -> None:
    try:
        pid = int(PID_FILE.read_text(encoding="utf-8").strip())
        os.kill(pid, signal.SIGHUP)
    except Exception:
        pass


class FocusGuardDaemon:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.state = read_state()
        self.default_border = detect_default_border(cfg.default_border)
        self.switch_times: deque[float] = deque()
        self.last_app_class: str = ""
        self.last_work_address: str = ""
        self.last_work_class: str = ""
        self.streak_started_at: float = time.monotonic()
        self.max_streak_session: float = 0.0
        self.suppress_until: float = 0.0
        self.last_notify_at: float = 0.0
        self.last_call_check_at: float = 0.0
        self.cached_call_active: bool = False
        self.storm_until: float = 0.0
        self.storm_pin_addr: str = ""
        self.comms_warned_for_exp: float = 0.0
        self.last_comms_window_open: bool | None = None
        self.current_border_key: str = "normal"
        self.reload_requested: bool = False
        self.running: bool = True

    def _roll_daily_stats(self) -> None:
        today = now_pt().strftime("%Y-%m-%d")
        if self.state.get("stats_date") != today:
            self.state["stats_date"] = today
            self.state["switches_today"] = 0
            self.state["blocked_today"] = 0
            self.state["storms_today"] = 0
            write_state(self.state)

    def _call_active(self) -> bool:
        now = time.monotonic()
        if now - self.last_call_check_at >= 2.0:
            self.cached_call_active = is_mic_call_active()
            self.last_call_check_at = now
        return self.cached_call_active

    def _notify_throttled(self, title: str, body: str, urgency: str = "normal", min_gap: float = 4.0) -> None:
        now = time.monotonic()
        if now - self.last_notify_at >= min_gap:
            self.last_notify_at = now
            notify(title, body, urgency=urgency)

    def _sync_border(self) -> None:
        now = time.monotonic()
        if now < self.storm_until:
            key = "storm"
        else:
            key = self.state.get("mode", "normal")
        if key != self.current_border_key:
            set_border(key, self.default_border)
            self.current_border_key = key

    def _apply_mode_entry_side_effects(self, mode: str) -> None:
        if mode == "comms":
            release_comms_windows()
        elif mode in ("reading", "outbound", "ci", "pin"):
            if not self._call_active():
                quarantine_comms_windows()
            if mode == "pin":
                set_active_workspace_monocle()

    def _finish_mode(self, completed_naturally: bool = True) -> None:
        old_mode = self.state.get("mode", "normal")
        blocked = int(self.state.get("blocked_in_session") or 0)
        dur_m = int(round((time.time() - float(self.state.get("started_at") or time.time())) / 60.0))
        self.state["mode"] = "normal"
        self.state["expires_at"] = 0.0
        self.state["started_at"] = 0.0
        self.state["pinned_address"] = ""
        self.state["pinned_class"] = ""
        self.state["blocked_in_session"] = 0
        write_state(self.state)
        self._sync_border()

        if old_mode == "comms" and is_workday_comms_gated(now_pt(), self.cfg) and not self._call_active():
            quarantine_comms_windows()
            notify("Comms Pass Ended", "Signal/Proton returned to quarantine. Back to focus.", timeout_ms=4500)
        elif old_mode != "normal" and completed_naturally:
            max_m = int(round(self.max_streak_session / 60.0))
            summary = f"{old_mode} ({dur_m}m) complete: {blocked} switches blocked, best streak {max_m}m"
            notify("Focus Sprint Complete", summary, timeout_ms=5500)
            append_event("sprint_complete", mode=old_mode, minutes=dur_m, blocked=blocked, max_streak_min=max_m)
            try:
                subprocess.Popen(
                    [TELEM, "mark", "focus", summary],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except Exception:
                pass
        self.max_streak_session = 0.0

    def _check_timers_and_schedules(self) -> None:
        self._roll_daily_stats()
        now_ts = time.time()
        dt = now_pt()

        # Check active timed mode expiration.
        mode = self.state.get("mode", "normal")
        exp = float(self.state.get("expires_at") or 0.0)
        if mode != "normal" and exp > 0:
            rem = exp - now_ts
            if mode == "comms" and 0 < rem <= 120 and self.comms_warned_for_exp != exp:
                self.comms_warned_for_exp = exp
                notify("Comms Pass: 2m left", "Wrap up Signal/Proton before quarantine resumes.", urgency="normal")
            if rem <= 0:
                self._finish_mode(completed_naturally=True)

        # Auto-arm morning Reading Lock once per weekday between 08:25 and 09:25 PT.
        today_str = dt.strftime("%Y-%m-%d")
        if (
            self.cfg.auto_morning_reading
            and dt.weekday() < 5
            and self.state.get("mode") == "normal"
            and self.state.get("auto_reading_done_date") != today_str
            and in_time_window(dt.time(), self.cfg.reading_start, self.cfg.reading_end)
        ):
            end_dt = datetime.combine(dt.date(), self.cfg.reading_end, tzinfo=PT_TZ)
            self.state["mode"] = "reading"
            self.state["started_at"] = now_ts
            self.state["expires_at"] = end_dt.timestamp()
            self.state["blocked_in_session"] = 0
            self.state["auto_reading_done_date"] = today_str
            write_state(self.state)
            self._apply_mode_entry_side_effects("reading")
            self._sync_border()
            notify(
                "Morning Reading Lock Active",
                "Protected reading until 9:25 AM PT (T3Code allowed; Signal/Proton/X/Bookface gated).",
                timeout_ms=6000,
            )
            append_event("auto_reading_armed", expires_at=end_dt.isoformat())

        # Notify and release/quarantine on scheduled Comms Window boundaries.
        in_scheduled_comms = (
            dt.weekday() < 5
            and any(in_time_window(dt.time(), ws, we) for ws, we in self.cfg.comms_windows)
        )
        if self.last_comms_window_open is not None and in_scheduled_comms != self.last_comms_window_open:
            if in_scheduled_comms and self.state.get("mode") == "normal":
                release_comms_windows()
                notify("Scheduled Comms Window Open", "Signal/Proton unlocked for 15m.", timeout_ms=5000)
            elif not in_scheduled_comms and self.state.get("mode") == "normal" and is_workday_comms_gated(dt, self.cfg):
                if not self._call_active():
                    quarantine_comms_windows()
                notify("Comms Window Closed", "Signal/Proton gated until next window.", timeout_ms=4500)
        self.last_comms_window_open = in_scheduled_comms

        # Clear expired switch-storm cooldown.
        if self.storm_until > 0 and time.monotonic() >= self.storm_until:
            self.storm_until = 0.0
            self.storm_pin_addr = ""
            self._sync_border()

    def _bounce_to_work(self, fallback_addr: str = "") -> None:
        self.suppress_until = time.monotonic() + 0.7
        target = fallback_addr or self.state.get("pinned_address") or self.storm_pin_addr or self.last_work_address
        if target and focus_window_address(target):
            return
        focus_t3code()

    def _record_switch_and_check_storm(self, cls: str, address: str) -> bool:
        now = time.monotonic()
        if cls == self.last_app_class:
            return now < self.storm_until

        if self.last_app_class:
            streak = now - self.streak_started_at
            if streak > self.max_streak_session:
                self.max_streak_session = streak
            self.switch_times.append(now)
            self.state["switches_today"] = int(self.state.get("switches_today") or 0) + 1
            write_state(self.state)

        self.last_app_class = cls
        self.streak_started_at = now

        # Prune timestamps older than 5 minutes.
        cutoff_5m = now - 300.0
        while self.switch_times and self.switch_times[0] < cutoff_5m:
            self.switch_times.popleft()

        sw_5m = len(self.switch_times)
        sw_1m = sum(1 for t in self.switch_times if t >= now - 60.0)

        if now >= self.storm_until and (
            sw_1m >= self.cfg.switches_per_min_limit or sw_5m >= self.cfg.switches_per_5m_limit
        ):
            self.storm_until = now + self.cfg.storm_cooldown_seconds
            self.storm_pin_addr = self.last_work_address or address
            self.state["storms_today"] = int(self.state.get("storms_today") or 0) + 1
            write_state(self.state)
            self._sync_border()
            anchor = self.last_work_class or "T3Code"
            notify(
                f"Switch Storm ({sw_1m}/1m, {sw_5m}/5m)",
                f"Hold focus in {anchor} for {self.cfg.storm_cooldown_seconds}s (T3Code still allowed).",
                urgency="critical",
                timeout_ms=5000,
            )
            append_event("switch_storm", sw_1m=sw_1m, sw_5m=sw_5m, anchor=anchor)
            return True

        return now < self.storm_until

    def handle_active_window(self) -> None:
        if time.monotonic() < self.suppress_until:
            return
        win = hyprctl_json("activewindow")
        if not isinstance(win, dict) or not win.get("address"):
            return

        address = str(win.get("address") or "")
        win_class = str(win.get("class") or "")
        title = str(win.get("title") or "")
        cls_low = win_class.lower()

        if is_always_allowed(cls_low, title):
            if cls_low == "com.t3tools.t3code":
                self.last_work_address = address
                self.last_work_class = win_class
            return

        is_distraction = (
            cls_low in COMMS_CLASSES
            or cls_low in GAME_OR_DRIFT_CLASSES
            or (cls_low in BROWSER_CLASSES and _matches_any(DISTRACTION_TITLE_PATTERNS, title))
        )
        # Only count distraction/impulse switches toward the switch-storm circuit breaker so
        # rapid T3Code <-> Browser <-> Terminal research loops never trigger false storms.
        storm_active = self._record_switch_and_check_storm(cls_low, address) if is_distraction else (time.monotonic() < self.storm_until)
        dt = now_pt()
        comms_gated = bool(self.state.get("comms_gate_enabled", True)) and is_workday_comms_gated(dt, self.cfg)
        mode = self.state.get("mode", "normal")

        allowed, action, reason = evaluate_window(
            mode=mode,
            win_class=win_class,
            title=title,
            address=address,
            pinned_address=str(self.state.get("pinned_address") or self.storm_pin_addr or ""),
            pinned_class=str(self.state.get("pinned_class") or self.last_work_class or ""),
            comms_gated=comms_gated,
            storm_active=storm_active,
            call_active=self._call_active(),
        )

        if allowed:
            if cls_low not in COMMS_CLASSES and cls_low not in GAME_OR_DRIFT_CLASSES:
                self.last_work_address = address
                self.last_work_class = win_class
            return

        # Enforce quarantine or bounce.
        self.state["blocked_today"] = int(self.state.get("blocked_today") or 0) + 1
        if mode != "normal":
            self.state["blocked_in_session"] = int(self.state.get("blocked_in_session") or 0) + 1
        write_state(self.state)
        append_event("blocked_switch", mode=mode, win_class=win_class, title=title[:80], action=action, reason=reason)

        self.suppress_until = time.monotonic() + 0.8
        if action == "quarantine":
            ws = "special:comms" if cls_low in COMMS_CLASSES else "special:quarantine"
            move_window_silent(address, ws)
        self._bounce_to_work()

        hint = ""
        if reason == "workday comms gate active":
            nxt = next_comms_window_label(dt, self.cfg)
            hint = f"Comms gated until {nxt} (run: focus-lock comms 10)"
        else:
            hint = f"[{mode}] {reason}"
        self._notify_throttled("Focus Guard", hint, urgency="normal")

    def reload_state(self) -> None:
        prev_mode = self.state.get("mode", "normal")
        self.state = read_state()
        new_mode = self.state.get("mode", "normal")
        if new_mode != prev_mode:
            self._apply_mode_entry_side_effects(new_mode)
        self._sync_border()
        self.handle_active_window()

    def run(self) -> None:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        PID_FILE.write_text(str(os.getpid()), encoding="utf-8")

        def _on_sighup(_signum: int, _frame: object) -> None:
            self.reload_requested = True

        def _on_sigterm(_signum: int, _frame: object) -> None:
            self.running = False

        signal.signal(signal.SIGHUP, _on_sighup)
        signal.signal(signal.SIGTERM, _on_sigterm)
        signal.signal(signal.SIGINT, _on_sigterm)

        self._sync_border()
        last_tick = 0.0

        while self.running:
            sock_path = find_hypr_socket2()
            if sock_path is None:
                time.sleep(2.0)
                continue
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                    sock.settimeout(1.0)
                    sock.connect(str(sock_path))
                    buf = ""
                    while self.running:
                        if self.reload_requested:
                            self.reload_requested = False
                            self.reload_state()
                        now = time.monotonic()
                        if now - last_tick >= 1.5:
                            last_tick = now
                            self._check_timers_and_schedules()
                        try:
                            chunk = sock.recv(4096)
                            if not chunk:
                                break
                            buf += chunk.decode("utf-8", errors="replace")
                            while "\n" in buf:
                                line, buf = buf.split("\n", 1)
                                if line.startswith(("activewindowv2>>", "windowtitlev2>>", "openwindow>>")):
                                    self.handle_active_window()
                        except socket.timeout:
                            continue
            except Exception:
                time.sleep(1.5)

        set_border("normal", self.default_border)
        try:
            PID_FILE.unlink(missing_ok=True)
        except Exception:
            pass


def _format_remaining(exp_ts: float) -> str:
    rem = int(round(exp_ts - time.time()))
    if rem <= 0:
        return "0m"
    mins, secs = divmod(rem, 60)
    if mins >= 60:
        hrs, mins = divmod(mins, 60)
        return f"{hrs}h {mins}m"
    return f"{mins}m {secs:02d}s"


def cli_set_mode(mode: str, minutes: int | None, cfg: Config) -> int:
    dur = minutes if minutes is not None else DEFAULT_DURATIONS.get(mode, 30)
    state = read_state()
    now_ts = time.time()
    pinned_addr = ""
    pinned_cls = ""

    if mode == "pin":
        win = hyprctl_json("activewindow")
        if isinstance(win, dict) and win.get("address"):
            pinned_addr = str(win.get("address") or "")
            pinned_cls = str(win.get("class") or "")
        if not pinned_addr:
            print("error: no active window found to pin", file=sys.stderr)
            return 1

    state["mode"] = mode
    state["started_at"] = now_ts
    state["expires_at"] = now_ts + dur * 60
    state["pinned_address"] = pinned_addr
    state["pinned_class"] = pinned_cls
    state["blocked_in_session"] = 0
    write_state(state)
    append_event("mode_start", mode=mode, minutes=dur, pinned_class=pinned_cls)

    if mode == "comms":
        release_comms_windows()
    elif mode in ("reading", "outbound", "ci", "pin"):
        if not is_mic_call_active():
            quarantine_comms_windows()
        if mode == "pin":
            set_active_workspace_monocle()

    set_border(mode, detect_default_border(cfg.default_border))
    signal_daemon()

    extra = f" ({pinned_cls} + T3Code)" if mode == "pin" else " (T3Code allowed)"
    msg = f"{mode.upper()} lock armed for {dur}m{extra}"
    print(msg)
    notify("Focus Lock Armed", msg, timeout_ms=4000)
    return 0


def cli_unlock(force: bool, cfg: Config) -> int:
    state = read_state()
    mode = state.get("mode", "normal")
    if mode == "normal":
        print("Focus lock is already in normal mode (anti-ping-pong + workday comms gate stay active).")
        return 0
    if not force and cfg.unlock_delay_seconds > 0:
        print(f"Breaking '{mode}' lock early. Pause {cfg.unlock_delay_seconds}s to confirm (Ctrl-C to stay locked)...")
        for i in range(cfg.unlock_delay_seconds, 0, -1):
            print(f"  unlocking in {i}s...", end="\r", flush=True)
            time.sleep(1)
        print()

    state["mode"] = "normal"
    state["expires_at"] = 0.0
    state["started_at"] = 0.0
    state["pinned_address"] = ""
    state["pinned_class"] = ""
    state["blocked_in_session"] = 0
    write_state(state)
    append_event("mode_unlock_early", previous_mode=mode)
    set_border("normal", detect_default_border(cfg.default_border))
    signal_daemon()
    print(f"Unlocked '{mode}' -> normal mode.")
    notify("Focus Lock Disarmed", f"Exited {mode} lock. Anti-ping-pong guard still active.")
    return 0


def cli_comms_gate(toggle: str) -> int:
    state = read_state()
    enabled = toggle == "on"
    state["comms_gate_enabled"] = enabled
    write_state(state)
    if not enabled:
        release_comms_windows()
    elif is_workday_comms_gated(now_pt(), load_config()) and not is_mic_call_active():
        quarantine_comms_windows()
    signal_daemon()
    print(f"Workday comms gate: {'ON' if enabled else 'OFF'}")
    return 0


def cli_status(cfg: Config) -> int:
    state = read_state()
    dt = now_pt()
    mode = state.get("mode", "normal")
    exp = float(state.get("expires_at") or 0.0)
    gated = bool(state.get("comms_gate_enabled", True)) and is_workday_comms_gated(dt, cfg)
    daemon_alive = False
    try:
        pid = int(PID_FILE.read_text(encoding="utf-8").strip())
        os.kill(pid, 0)
        daemon_alive = True
    except Exception:
        pass

    print(f"Daemon:            {'running' if daemon_alive else 'STOPPED'}")
    if mode != "normal" and exp > time.time():
        extra = f" [{state.get('pinned_class')}]" if mode == "pin" else ""
        print(f"Active lock:       {mode.upper()}{extra} ({_format_remaining(exp)} left)")
    else:
        print("Active lock:       normal (anti-ping-pong circuit breaker active)")
    print(f"Workday comms gate:{' ARMED (next window: ' + next_comms_window_label(dt, cfg) + ')' if gated else ' open / after-hours'}")
    print(f"T3 Code:           ALWAYS ALLOWED")
    print(f"Today stats:       {state.get('switches_today', 0)} app switches | {state.get('blocked_today', 0)} blocked | {state.get('storms_today', 0)} switch storms")
    print(f"Switch limits:     {cfg.switches_per_min_limit}/min or {cfg.switches_per_5m_limit}/5m -> {cfg.storm_cooldown_seconds}s sticky dwell")
    return 0


def main(argv: list[str] | None = None) -> int:
    cfg = load_config()
    p = argparse.ArgumentParser(prog="focus-lock", description="Hyprland anti-switching focus lock & daemon")
    sub = p.add_subparsers(dest="cmd")

    sub.add_parser("daemon", help="Run the Hyprland socket2 focus-guard daemon")
    sub.add_parser("status", help="Show current lock, comms gate, and switch stats")

    for m in ("reading", "outbound", "ci", "pin", "comms"):
        sp = sub.add_parser(m, help=f"Arm {m} focus mode")
        sp.add_argument("minutes", nargs="?", type=int, default=None, help=f"Duration in minutes (default {DEFAULT_DURATIONS[m]})")

    sp_off = sub.add_parser("off", aliases=["unlock"], help="Disarm active focus mode (with 8s impulse friction)")
    sp_off.add_argument("--force", action="store_true", help="Skip 8-second cooldown (emergency use)")

    sp_cg = sub.add_parser("comms-gate", help="Toggle workday Signal/Proton quarantine gate")
    sp_cg.add_argument("state", choices=["on", "off"])

    args = p.parse_args(argv)
    if args.cmd == "daemon":
        FocusGuardDaemon(cfg).run()
        return 0
    if args.cmd in (None, "status"):
        return cli_status(cfg)
    if args.cmd in ("reading", "outbound", "ci", "pin", "comms"):
        return cli_set_mode(args.cmd, args.minutes, cfg)
    if args.cmd in ("off", "unlock"):
        return cli_unlock(bool(args.force), cfg)
    if args.cmd == "comms-gate":
        return cli_comms_gate(args.state)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
