#!/usr/bin/env python3
"""Laptop Wake QR + Desktop Work Heartbeat + Wake Guard CLI.

1. Persistent Wake QR secret (~/.config/telemetry/wake-qr.txt) rendered to
   ~/.config/telemetry/wake-qr.png and terminal Unicode QR (`wake-qr`).
2. Computes today's real non-drift desktop work minutes + keystrokes from
   local ActivityWatch (127.0.0.1:5600) since 5:00 AM PT and pushes a
   lightweight heartbeat to telem-hub (:8785) so the 24/7 server watchdog
   knows whether real work has started on nixUltra.
3. CLI (`wake-guard status|enable|disable|set|skip|qr|heartbeat|test`).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any
from zoneinfo import ZoneInfo


PT_TZ = ZoneInfo("America/Los_Angeles")
DEFAULT_AW_URL = f"http://{os.environ.get('TELEM_AW_HOST', '127.0.0.1')}:{os.environ.get('TELEM_AW_PORT', '5600')}"
DEFAULT_HUB_URL = os.environ.get("TELEM_HUB_URL", "https://ben-comms-hub.prairiedog-galaxy.ts.net:8785").rstrip("/")
DEFAULT_HUB_TOKEN_FILE = Path(os.environ.get("TELEM_HUB_TOKEN_FILE", str(Path.home() / ".config/telemetry/hub-token")))
WAKE_QR_TXT = Path(os.environ.get("TELEM_WAKE_QR_FILE", str(Path.home() / ".config/telemetry/wake-qr.txt")))
WAKE_QR_PNG = Path(os.environ.get("TELEM_WAKE_QR_PNG", str(Path.home() / ".config/telemetry/wake-qr.png")))

# Substrings in app/title that clearly indicate passive video/social drift (not work).
DRIFT_SUBSTRINGS = (
    "inv.nadeko.net",
    "invidious",
    "youtube",
    "libretube",
    "x.com",
    "twitter.com",
    "reddit.com",
    "twitch.tv",
    "netflix",
    "tiktok",
    "instagram",
    "luma.com",
)


def waking_day_key(ts: float | None = None) -> str:
    now = datetime.fromtimestamp(ts if ts is not None else time.time(), tz=PT_TZ)
    if now.hour < 5:
        now = now - timedelta(days=1)
    return now.strftime("%Y-%m-%d")


def waking_day_start_iso(ts: float | None = None) -> tuple[str, str]:
    key = waking_day_key(ts)
    y, m, d = [int(x) for x in key.split("-")]
    start_dt = datetime(y, m, d, 5, 0, tzinfo=PT_TZ)
    return key, start_dt.astimezone(ZoneInfo("UTC")).isoformat().replace("+00:00", "Z")


def read_hub_token(token_file: Path = DEFAULT_HUB_TOKEN_FILE) -> str:
    env_tok = os.environ.get("TELEM_HUB_TOKEN", "").strip()
    if env_tok:
        return env_tok
    try:
        if token_file.exists():
            return token_file.read_text(encoding="utf-8").strip()
    except Exception:
        pass
    return ""


def hub_call(method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    tok = read_hub_token()
    if not tok:
        raise RuntimeError(f"Missing telem-hub token at {DEFAULT_HUB_TOKEN_FILE}")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Authorization": f"Bearer {tok}", "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(f"{DEFAULT_HUB_URL}{path}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=12) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else {}


def ensure_wake_qr_secret() -> str:
    WAKE_QR_TXT.parent.mkdir(parents=True, exist_ok=True)
    if WAKE_QR_TXT.exists():
        val = WAKE_QR_TXT.read_text(encoding="utf-8").strip()
        if val:
            return val
    val = f"grail-wake:{secrets.token_hex(8)}"
    WAKE_QR_TXT.write_text(val + "\n", encoding="utf-8")
    os.chmod(WAKE_QR_TXT, 0o600)
    return val


def _find_qrencode() -> str | None:
    return shutil.which("qrencode")


def ensure_wake_qr_png(secret_val: str | None = None, force: bool = False) -> Path:
    val = secret_val or ensure_wake_qr_secret()
    if (
        not force
        and WAKE_QR_PNG.exists()
        and WAKE_QR_PNG.stat().st_size > 100
        and WAKE_QR_TXT.exists()
        and WAKE_QR_PNG.stat().st_mtime >= WAKE_QR_TXT.stat().st_mtime
    ):
        return WAKE_QR_PNG
    qr_bin = _find_qrencode()
    if qr_bin:
        subprocess.run(
            [qr_bin, "-o", str(WAKE_QR_PNG), "-s", "14", "-m", "4", "-l", "M", val],
            check=True,
        )
    else:
        subprocess.run(
            [
                "nix",
                "shell",
                "nixpkgs#qrencode",
                "-c",
                "qrencode",
                "-o",
                str(WAKE_QR_PNG),
                "-s",
                "14",
                "-m",
                "4",
                "-l",
                "M",
                val,
            ],
            check=True,
        )
    os.chmod(WAKE_QR_PNG, 0o600)
    return WAKE_QR_PNG


def print_terminal_qr(secret_val: str | None = None) -> None:
    val = secret_val or ensure_wake_qr_secret()
    qr_bin = _find_qrencode()
    cmd = [qr_bin, "-t", "ANSIUTF8", "-m", "2", val] if qr_bin else ["nix", "shell", "nixpkgs#qrencode", "-c", "qrencode", "-t", "ANSIUTF8", "-m", "2", val]
    subprocess.run(cmd, check=True)
    print(f"Wake QR code stored at: {WAKE_QR_TXT} (suffix: ...{val[-4:]})")


def _aw_get_events(bucket: str, start_iso: str, end_iso: str, aw_url: str = DEFAULT_AW_URL) -> list[dict[str, Any]]:
    qs = urllib.parse.urlencode({"start": start_iso, "end": end_iso, "limit": "-1"})
    url = f"{aw_url}/api/0/buckets/{urllib.parse.quote(bucket)}/events?{qs}"
    try:
        with urllib.request.urlopen(url, timeout=6) as resp:
            return json.loads(resp.read() or b"[]")
    except Exception:
        return []


def _parse_iso(ts_str: str) -> float:
    s = ts_str.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    return datetime.fromisoformat(s).timestamp()


def _is_drift_window(app: str, title: str) -> bool:
    hay = f"{app} {title}".lower()
    return any(tok in hay for tok in DRIFT_SUBSTRINGS)


def compute_today_desktop_work(hostname: str | None = None, aw_url: str = DEFAULT_AW_URL) -> dict[str, Any]:
    """Compute today's real non-drift active work minutes + keystrokes since 5:00 AM PT.

    Joins `aw-watcher-input_<host>` (real keyboard/mouse cadence, filtering out
    overnight unlocked idle screens!) with `aw-watcher-window_<host>` (filtering
    out passive video/social drift apps).
    """
    host = hostname or socket.gethostname()
    now_ts = time.time()
    day_key, start_iso = waking_day_start_iso(now_ts)
    end_iso = datetime.fromtimestamp(now_ts, tz=ZoneInfo("UTC")).isoformat().replace("+00:00", "Z")

    input_events = _aw_get_events(f"aw-watcher-input_{host}", start_iso, end_iso, aw_url)
    window_events = _aw_get_events(f"aw-watcher-window_{host}", start_iso, end_iso, aw_url)

    # Sort window intervals chronologically for fast lookup.
    win_intervals: list[tuple[float, float, str, str]] = []
    for ev in window_events:
        try:
            st = _parse_iso(str(ev.get("timestamp", "")))
            dur = max(0.0, float(ev.get("duration") or 0.0))
            data = ev.get("data") or {}
            win_intervals.append((st, st + dur, str(data.get("app") or ""), str(data.get("title") or "")))
        except Exception:
            continue
    win_intervals.sort(key=lambda x: x[0])

    # Match each active input bucket (key_events > 0 or click_events > 0 or scroll_events > 0 or typing/navigating)
    # against the active window at that moment.
    total_active_sec = 0.0
    work_active_sec = 0.0
    total_keystrokes = 0
    last_input_ts = 0.0
    wi = 0

    parsed_inputs: list[tuple[float, float, int, int, int, str]] = []
    for ev in input_events:
        try:
            st = _parse_iso(str(ev.get("timestamp", "")))
            dur = max(0.0, min(60.0, float(ev.get("duration") or 0.0)))
            data = ev.get("data") or {}
            keys = int(data.get("key_events") or 0)
            clicks = int(data.get("click_events") or 0)
            scrolls = int(data.get("scroll_events") or 0)
            state = str(data.get("cadence_state") or "")
            parsed_inputs.append((st, dur, keys, clicks, scrolls, state))
        except Exception:
            continue
    parsed_inputs.sort(key=lambda x: x[0])

    for st, dur, keys, clicks, scrolls, state in parsed_inputs:
        has_real_input = (keys > 0 or clicks > 0 or scrolls > 0) or state in ("typing", "navigating", "reading")
        if not has_real_input:
            continue
        if keys > 0 or clicks > 0 or scrolls > 0:
            last_input_ts = max(last_input_ts, st + dur)
        total_keystrokes += keys
        total_active_sec += dur

        while wi + 1 < len(win_intervals) and win_intervals[wi][1] < st:
            wi += 1
        app = ""
        title = ""
        if wi < len(win_intervals):
            w_st, w_end, w_app, w_title = win_intervals[wi]
            if w_st - 5.0 <= st <= w_end + 5.0:
                app, title = w_app, w_title
        if not _is_drift_window(app, title):
            work_active_sec += dur

    current_app = win_intervals[-1][2] if win_intervals else ""
    current_title = win_intervals[-1][3] if win_intervals else ""
    current_bucket = "drift" if _is_drift_window(current_app, current_title) else "work"

    return {
        "day_key": day_key,
        "hostname": host,
        "active_work_min": round(work_active_sec / 60.0, 2),
        "total_active_min": round(total_active_sec / 60.0, 2),
        "keystrokes": total_keystrokes,
        "last_input_ts": last_input_ts,
        "current_app": current_app[:120],
        "current_bucket": current_bucket,
    }


def push_desktop_heartbeat(hostname: str | None = None, aw_url: str = DEFAULT_AW_URL) -> dict[str, Any]:
    payload = compute_today_desktop_work(hostname=hostname, aw_url=aw_url)
    return hub_call("POST", "/api/v1/desktop/heartbeat", payload)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Laptop Wake QR and 24/7 Wake Guard watchdog CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show live Wake Guard config, today's desktop work, and alarms")
    sub.add_parser("enable", help="Enable 24/7 Wake Guard")
    sub.add_parser("disable", help="Disable 24/7 Wake Guard")
    sub.add_parser("heartbeat", help="Compute today's real desktop work and push heartbeat to telem-hub")
    sub.add_parser("test", help="Fire a live test Wake Guard alarm to your Pixel 7 via Comms Hub")

    p_qr = sub.add_parser("qr", help="Show your persistent laptop Wake QR code (terminal or --gui)")
    p_qr.add_argument("--gui", action="store_true", help="Open high-contrast QR PNG image window")
    p_qr.add_argument("--sync", action="store_true", help="Sync wake QR secret to telem-hub Wake Guard config")

    p_set = sub.add_parser("set", help="Update Wake Guard checkpoints or thresholds")
    p_set.add_argument("--checkpoints", help="Comma-separated PT times, e.g. 09:00,09:15,09:30")
    p_set.add_argument("--min-work", type=float, help="Minimum real non-drift work minutes")
    p_set.add_argument("--min-keys", type=int, help="Minimum keystrokes")
    p_set.add_argument("--weekdays-only", choices=["true", "false"], help="Only arm Monday-Friday")
    p_set.add_argument("--no-snooze", choices=["true", "false"], help="Disable snooze on watchdog alarms")

    p_skip = sub.add_parser("skip", help="Skip Wake Guard for a date (e.g. today, tomorrow, YYYY-MM-DD)")
    p_skip.add_argument("date", default="today", nargs="?")

    args = parser.parse_args(argv)

    if args.cmd == "qr":
        val = ensure_wake_qr_secret()
        png = ensure_wake_qr_png(val)
        if args.sync:
            hub_call("PUT", "/api/v1/wake-guard/config", {"wake_qr_code": val, "require_qr_challenge": True})
            print("Synced Wake QR code to telem-hub Wake Guard.")
        if args.gui:
            opener = shutil.which("imv") or shutil.which("feh") or shutil.which("xdg-open")
            if opener:
                subprocess.Popen([opener, str(png)])
                print(f"Opened {png}")
            else:
                print_terminal_qr(val)
        else:
            print_terminal_qr(val)
        return 0

    if args.cmd == "heartbeat":
        res = push_desktop_heartbeat()
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "status":
        res = hub_call("GET", "/api/v1/wake-guard/status")
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "enable":
        res = hub_call("PUT", "/api/v1/wake-guard/config", {"enabled": True})
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "disable":
        res = hub_call("PUT", "/api/v1/wake-guard/config", {"enabled": False})
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "set":
        patch: dict[str, Any] = {}
        if args.checkpoints:
            patch["checkpoints_pt"] = [x.strip() for x in args.checkpoints.split(",") if x.strip()]
        if args.min_work is not None:
            patch["min_work_minutes"] = args.min_work
        if args.min_keys is not None:
            patch["min_keystrokes"] = args.min_keys
        if args.weekdays_only is not None:
            patch["weekdays_only"] = args.weekdays_only == "true"
        if args.no_snooze is not None:
            patch["no_snooze"] = args.no_snooze == "true"
        res = hub_call("PUT", "/api/v1/wake-guard/config", patch)
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "skip":
        raw = str(args.date or "today").strip().lower()
        if raw == "today":
            day = waking_day_key()
        elif raw == "tomorrow":
            day = (datetime.fromisoformat(waking_day_key()) + timedelta(days=1)).strftime("%Y-%m-%d")
        else:
            day = raw
        res = hub_call("PUT", "/api/v1/wake-guard/config", {"add_skip_date": day})
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "test":
        res = hub_call("POST", "/api/v1/wake-guard/test", {})
        print(json.dumps(res, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
