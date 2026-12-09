#!/usr/bin/env python3
"""Zero-PII evdev input cadence collector for ActivityWatch (`aw-watcher-input_<host>`).

Counts aggregate event-type totals per 5s window (keyboard presses, clicks,
scroll ticks, pointer moves) without ever inspecting or storing keycodes or
characters. Distinguishes typing, navigating, reading_grace (<=20s after
input), and passive_idle (>25s zero input).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import select
import signal
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import evdev
from evdev import ecodes


RUNNING = True

# Standard Linux input button range (BTN_MISC..BTN_GEAR_UP) separated from keyboard keys.
BTN_MIN = 0x100
BTN_MAX = 0x15F

WHEEL_CODES = {
    getattr(ecodes, "REL_WHEEL", 8),
    getattr(ecodes, "REL_HWHEEL", 6),
    getattr(ecodes, "REL_WHEEL_HI_RES", 11),
    getattr(ecodes, "REL_HWHEEL_HI_RES", 12),
}
POINTER_REL_CODES = {
    getattr(ecodes, "REL_X", 0),
    getattr(ecodes, "REL_Y", 1),
}
POINTER_ABS_CODES = {
    getattr(ecodes, "ABS_X", 0),
    getattr(ecodes, "ABS_Y", 1),
    getattr(ecodes, "ABS_MT_POSITION_X", 53),
    getattr(ecodes, "ABS_MT_POSITION_Y", 54),
}


def _handle_stop(_signum, _frame):
    global RUNNING
    RUNNING = False


def iso_utc(dt: datetime | None = None) -> str:
    return (dt or datetime.now(timezone.utc)).isoformat().replace("+00:00", "Z")


class AWClient:
    def __init__(self, host: str, port: int, hostname: str):
        self.base = f"http://{host}:{port}/api/0"
        self.hostname = hostname
        self.created: set[str] = set()

    def _req(self, method: str, path: str, body: dict | list | None = None, timeout: float = 3.0):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(f"{self.base}{path}", data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return json.loads(raw.decode("utf-8")) if raw else None

    def ensure_bucket(self, bucket_id: str) -> bool:
        if bucket_id in self.created:
            return True
        try:
            self._req(
                "POST",
                f"/buckets/{urllib.parse.quote(bucket_id, safe='')}",
                {"client": "telemetry-input-watcher", "type": "input.cadence", "hostname": self.hostname},
            )
            self.created.add(bucket_id)
            return True
        except urllib.error.HTTPError as exc:
            if exc.code in (304, 409):
                self.created.add(bucket_id)
                return True
            return False
        except Exception:
            return False

    def post_event(self, bucket_id: str, start: datetime, duration: float, data: dict) -> bool:
        if not self.ensure_bucket(bucket_id):
            return False
        try:
            self._req(
                "POST",
                f"/buckets/{urllib.parse.quote(bucket_id, safe='')}/events",
                [{"timestamp": iso_utc(start), "duration": round(max(0.0, duration), 3), "data": data}],
            )
            return True
        except Exception:
            self.created.discard(bucket_id)
            return False

    def heartbeat(self, bucket_id: str, ts: datetime, data: dict, pulsetime: float) -> bool:
        if not self.ensure_bucket(bucket_id):
            return False
        try:
            self._req(
                "POST",
                f"/buckets/{urllib.parse.quote(bucket_id, safe='')}/heartbeat?pulsetime={pulsetime}",
                {"timestamp": iso_utc(ts), "duration": 0, "data": data},
            )
            return True
        except Exception:
            self.created.discard(bucket_id)
            return False


def is_human_input_device(dev: evdev.InputDevice) -> bool:
    name_l = (dev.name or "").lower()
    skip_hints = ("power button", "sleep button", "lid switch", "video bus", "headphone", "mic", "hdmi", "acpi", "pc speaker")
    if any(h in name_l for h in skip_hints):
        return False
    caps = dev.capabilities()
    has_rel = ecodes.EV_REL in caps
    has_abs = ecodes.EV_ABS in caps
    key_codes = set(caps.get(ecodes.EV_KEY, []))
    # A keyboard has standard alphanumeric keys; a pointer has BTN_LEFT or REL_X/Y.
    has_keyboard = ecodes.KEY_A in key_codes and ecodes.KEY_SPACE in key_codes
    has_mouse = ecodes.BTN_LEFT in key_codes or ecodes.BTN_TOUCH in key_codes
    return has_keyboard or has_mouse or has_rel or (has_abs and bool(key_codes))


def open_devices(existing: dict[str, evdev.InputDevice]) -> dict[str, evdev.InputDevice]:
    found_paths = set(evdev.list_devices())
    # Close disappeared devices
    for p in list(existing.keys()):
        if p not in found_paths:
            try:
                existing[p].close()
            except Exception:
                pass
            existing.pop(p, None)
    # Open newly connected human input devices
    for p in sorted(found_paths):
        if p in existing:
            continue
        try:
            dev = evdev.InputDevice(p)
            if is_human_input_device(dev):
                os.set_blocking(dev.fd, False)
                existing[p] = dev
            else:
                dev.close()
        except Exception:
            continue
    return existing


def main() -> int:
    parser = argparse.ArgumentParser(description="Zero-PII evdev input cadence watcher")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5600)
    parser.add_argument("--bucket-seconds", type=float, default=5.0)
    parser.add_argument("--reading-grace", type=float, default=20.0)
    parser.add_argument("--idle-threshold", type=float, default=25.0)
    args = parser.parse_args()

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    hostname = socket.gethostname()
    bucket_id = f"aw-watcher-input_{hostname}"
    aw = AWClient(args.host, args.port, hostname)

    devices: dict[str, evdev.InputDevice] = {}
    last_rescan = 0.0
    window_start = time.time()
    last_input_at = time.time()
    last_key_at = 0.0
    last_scroll_at = 0.0

    key_events = 0
    click_events = 0
    scroll_events = 0
    pointer_events = 0

    try:
        while RUNNING:
            now = time.time()
            if now - last_rescan >= 30.0 or not devices:
                devices = open_devices(devices)
                last_rescan = now

            fd_map = {dev.fd: (path, dev) for path, dev in devices.items()}
            remaining = max(0.05, args.bucket_seconds - (now - window_start))
            if fd_map:
                try:
                    ready, _, _ = select.select(list(fd_map.keys()), [], [], min(0.5, remaining))
                except (OSError, ValueError):
                    for dev in devices.values():
                        try:
                            dev.close()
                        except Exception:
                            pass
                    devices = open_devices({})
                    ready = []
                for fd in ready:
                    path, dev = fd_map[fd]
                    try:
                        for ev in dev.read():
                            # Strictly zero-PII: only classify by event type and button/axis range.
                            if ev.type == ecodes.EV_KEY and ev.value == 1:
                                if BTN_MIN <= ev.code <= BTN_MAX:
                                    click_events += 1
                                else:
                                    key_events += 1
                                    last_key_at = time.time()
                                last_input_at = time.time()
                            elif ev.type == ecodes.EV_REL:
                                if ev.code in WHEEL_CODES:
                                    scroll_events += 1
                                    last_scroll_at = time.time()
                                    last_input_at = time.time()
                                elif ev.code in POINTER_REL_CODES:
                                    pointer_events += 1
                                    last_input_at = time.time()
                            elif ev.type == ecodes.EV_ABS and ev.code in POINTER_ABS_CODES:
                                pointer_events += 1
                                last_input_at = time.time()
                    except BlockingIOError:
                        pass
                    except OSError:
                        try:
                            dev.close()
                        except Exception:
                            pass
                        devices.pop(path, None)
            else:
                time.sleep(min(0.5, remaining))

            now = time.time()
            if now - window_start >= args.bucket_seconds:
                dur = now - window_start
                since_input = max(0.0, now - last_input_at)
                since_key = max(0.0, now - last_key_at) if last_key_at > 0 else 9999.0
                since_scroll = max(0.0, now - last_scroll_at) if last_scroll_at > 0 else 9999.0

                if key_events >= 3 or (key_events >= 1 and since_key <= 6.0):
                    cadence = "typing"
                elif key_events > 0 or click_events > 0 or scroll_events > 0 or pointer_events >= 2:
                    cadence = "navigating"
                elif since_input <= args.reading_grace or since_scroll <= args.reading_grace:
                    cadence = "reading_grace"
                elif since_input >= args.idle_threshold:
                    cadence = "passive_idle"
                else:
                    cadence = "reading_grace"

                start_dt = datetime.fromtimestamp(window_start, tz=timezone.utc)
                now_dt = datetime.fromtimestamp(now, tz=timezone.utc)
                if cadence in ("typing", "navigating"):
                    aw.post_event(
                        bucket_id,
                        start_dt,
                        dur,
                        {
                            "cadence_state": cadence,
                            "key_events": key_events,
                            "click_events": click_events,
                            "scroll_events": scroll_events,
                            "pointer_events": pointer_events,
                        },
                    )
                else:
                    # Compress idle/reading_grace runs cleanly via heartbeat.
                    aw.heartbeat(
                        bucket_id,
                        now_dt,
                        {
                            "cadence_state": cadence,
                            "key_events": 0,
                            "click_events": 0,
                            "scroll_events": 0,
                            "pointer_events": 0,
                        },
                        pulsetime=args.bucket_seconds * 3.0,
                    )

                window_start = now
                key_events = 0
                click_events = 0
                scroll_events = 0
                pointer_events = 0
    finally:
        for dev in devices.values():
            try:
                dev.close()
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
