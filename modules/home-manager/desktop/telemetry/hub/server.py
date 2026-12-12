#!/usr/bin/env python3
"""Always-on personal mobile & location telemetry ingest hub (tailnet-only).

Runs on ben-comms-hub (127.0.0.1:8785 behind `tailscale serve --https=8785`).
Ingests:
- Batched Android UsageStats, screen state, GPS, Wi-Fi, and quick markers from telem-mobile APK
- OwnTracks HTTP payloads (_type: location / transition) as a drop-in fallback
- Laptop Wi-Fi SSID/BSSID venue hints from nixUltra telemetry-enricher

Serves:
- Incremental cursor sync (/api/v1/sync) for nixUltra enricher -> local aw-server-rust
- Place management (/api/v1/places) with retroactive venue re-labeling
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import queue
import signal
import sqlite3
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import appeal_judge
import pk_summary
import venues
import wake_guard


VERSION = "1.0.0"
MAX_BODY_BYTES = 4 * 1024 * 1024


def _sha1_uid(*parts: Any) -> str:
    raw = "|".join(str(p) for p in parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:28]


def _parse_ts(val: Any, default: float | None = None) -> float:
    if val is None:
        return default if default is not None else time.time()
    if isinstance(val, (int, float)):
        v = float(val)
        # Convert epoch milliseconds to seconds if needed.
        return v / 1000.0 if v > 1e11 else v
    s = str(val).strip()
    try:
        v = float(s)
        return v / 1000.0 if v > 1e11 else v
    except ValueError:
        pass
    from datetime import datetime, timezone
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


class TelemHubStore:
    def __init__(self, db_path: str | Path, allow_osm: bool = True, enable_wake_guard: bool = True):
        self.db_path = Path(db_path)
        self.allow_osm = allow_osm
        self.conn = venues.init_db(self.db_path)
        wake_guard.init_schema(self.conn)
        self.alarm_client = wake_guard.CommsHubAlarmClient()
        self._lock = threading.RLock()
        self._recompute_q: queue.Queue[tuple[float, float]] = queue.Queue()
        self._stop_evt = threading.Event()
        self._worker = threading.Thread(target=self._recompute_loop, daemon=True)
        self._worker.start()
        self._wake_guard_worker: threading.Thread | None = None
        if enable_wake_guard:
            self._wake_guard_worker = threading.Thread(target=self._wake_guard_loop, daemon=True)
            self._wake_guard_worker.start()

    def _wake_guard_loop(self) -> None:
        while not self._stop_evt.is_set():
            try:
                with self._lock:
                    wake_guard.evaluate_checkpoints(
                        self.conn,
                        time.time(),
                        self.alarm_client.raise_window,
                        self.alarm_client.resolve_window,
                    )
            except Exception as exc:
                print(f"[telem-hub] wake-guard error: {exc}", file=sys.stderr, flush=True)
            self._stop_evt.wait(30.0)

    def ingest_desktop_heartbeat(self, body: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            return wake_guard.record_heartbeat(
                self.conn,
                body,
                now_ts=time.time(),
                resolve_alarm_fn=self.alarm_client.resolve_window,
            )

    def get_wake_guard_status(self) -> dict[str, Any]:
        with self._lock:
            return wake_guard.get_status(self.conn, now_ts=time.time())

    def wake_challenge(self) -> dict[str, str | None]:
        # The phone can validate a scan offline without downloading the QR itself.
        with self._lock:
            cfg = wake_guard.get_config(self.conn)
        code = str(cfg.get("wake_qr_code") or "").strip()
        if not code or not cfg.get("require_qr_challenge"):
            return {"sha256": None}
        return {"sha256": hashlib.sha256(code.encode()).hexdigest()}

    def update_wake_guard_config(self, body: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            wake_guard.update_config(self.conn, body)
            return wake_guard.get_status(self.conn, now_ts=time.time())

    def trigger_wake_guard_test(self) -> dict[str, Any]:
        with self._lock:
            cfg = wake_guard.get_config(self.conn)
            ts = int(time.time())
            wid = f"win_alarm_wake-guard_test_{ts}"
            payload = wake_guard.build_alarm_payload(cfg, f"test@{ts}")
            ok = self.alarm_client.raise_window(
                wid,
                "Wake Guard test alarm",
                "Scan your laptop wake QR code to stop",
                "Test alarm from telem-hub Wake Guard. Scan your laptop QR code (or log work) to dismiss.",
                payload,
            )
            return {"ok": ok, "window_id": wid, "challenge": payload.get("challengeKind")}

    def submit_wake_appeal(self, body: dict[str, Any]) -> dict[str, Any]:
        return appeal_judge.submit_appeal(self.db_path, body)

    def get_wake_appeal(self, appeal_id: int, include_transcript: bool = False) -> dict[str, Any] | None:
        with self._lock:
            return appeal_judge.get_appeal(self.conn, appeal_id, include_transcript=include_transcript)

    def list_wake_appeals(self, limit: int = 15, include_transcript: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            return appeal_judge.list_appeals(self.conn, limit=limit, include_transcript=include_transcript)

    def close(self) -> None:
        self._stop_evt.set()
        try:
            self._recompute_q.put_nowait((0.0, 0.0))
        except Exception:
            pass
        with self._lock:
            self.conn.close()

    def _recompute_loop(self) -> None:
        while not self._stop_evt.is_set():
            try:
                w_start, w_end = self._recompute_q.get(timeout=2.0)
            except queue.Empty:
                continue
            if self._stop_evt.is_set() or (w_start == 0.0 and w_end == 0.0):
                continue
            # Coalesce rapid bursts over 1s.
            time.sleep(0.5)
            while True:
                try:
                    ns, ne = self._recompute_q.get_nowait()
                    if ns > 0 and ne > 0:
                        w_start = min(w_start, ns)
                        w_end = max(w_end, ne)
                except queue.Empty:
                    break
            try:
                with self._lock:
                    venues.recompute_segments(
                        self.conn,
                        window_start=w_start,
                        window_end=w_end,
                        allow_osm=self.allow_osm,
                    )
            except Exception as exc:
                print(f"[telem-hub] recompute error: {exc}", file=sys.stderr, flush=True)

    def schedule_recompute(self, start_ts: float, end_ts: float) -> None:
        self._recompute_q.put((start_ts, end_ts))

    def ingest_mobile_batch(self, payload: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        device_id = str(payload.get("device_id") or payload.get("deviceId") or "pixel7").strip()[:64]
        profile = str(payload.get("profile") or "personal").strip().lower()[:32]
        if profile not in ("personal", "work"):
            profile = "personal"

        app_events = payload.get("app_events") or payload.get("appEvents") or []
        loc_pings = payload.get("location_pings") or payload.get("locationPings") or []
        markers = payload.get("markers") or []

        apps_inserted = 0
        locs_inserted = 0
        markers_inserted = 0
        min_loc_ts: float | None = None
        max_loc_ts: float | None = None

        with self._lock:
            for ev in app_events:
                if not isinstance(ev, dict):
                    continue
                ev_profile = str(ev.get("profile") or profile).strip().lower()
                if ev_profile not in ("personal", "work"):
                    ev_profile = profile
                start_ts = _parse_ts(ev.get("start_ts") or ev.get("startTs") or ev.get("ts"), now)
                dur = float(ev.get("duration_sec") or ev.get("durationSec") or 0.0)
                end_ts_raw = ev.get("end_ts") or ev.get("endTs")
                if end_ts_raw is not None:
                    end_ts = _parse_ts(end_ts_raw, start_ts + max(0.0, dur))
                    dur = max(0.0, end_ts - start_ts)
                else:
                    dur = max(0.0, dur)
                    end_ts = start_ts + dur
                pkg = str(ev.get("package_name") or ev.get("packageName") or "").strip()[:160]
                label = str(ev.get("app_label") or ev.get("appLabel") or pkg).strip()[:160]
                cls = str(ev.get("class_name") or ev.get("className") or "").strip()[:160]
                etype = str(ev.get("event_type") or ev.get("eventType") or "app").strip()[:32]
                if not pkg and etype == "app":
                    continue
                uid = str(ev.get("event_uid") or ev.get("uid") or "").strip()
                if not uid:
                    uid = _sha1_uid(device_id, ev_profile, int(round(start_ts * 10)), int(round(end_ts * 10)), pkg, etype)
                cur = self.conn.execute(
                    """
                    INSERT OR IGNORE INTO mobile_app_events (
                        event_uid, device_id, profile, start_ts, end_ts, duration_sec,
                        package_name, app_label, class_name, event_type, received_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (uid, device_id, ev_profile, start_ts, end_ts, dur, pkg, label, cls, etype, now),
                )
                apps_inserted += cur.rowcount

            for lp in loc_pings:
                if not isinstance(lp, dict):
                    continue
                ts = _parse_ts(lp.get("ts") or lp.get("timestamp") or lp.get("tst"), now)
                lat = float(lp["lat"]) if lp.get("lat") is not None else None
                lon = float(lp["lon"]) if lp.get("lon") is not None else None
                acc = float(lp["accuracy_m"]) if lp.get("accuracy_m") is not None else (
                    float(lp["accuracyM"]) if lp.get("accuracyM") is not None else None
                )
                spd = float(lp["speed_mps"]) if lp.get("speed_mps") is not None else (
                    float(lp["speedMps"]) if lp.get("speedMps") is not None else None
                )
                alt = float(lp["altitude_m"]) if lp.get("altitude_m") is not None else (
                    float(lp["altitudeM"]) if lp.get("altitudeM") is not None else None
                )
                provider = str(lp.get("provider") or "android").strip()[:32]
                ssid = venues.normalize_ssid(lp.get("wifi_ssid") or lp.get("wifiSsid") or lp.get("SSID"))
                bssid = venues.normalize_bssid(lp.get("wifi_bssid") or lp.get("wifiBssid") or lp.get("BSSID"))
                batt = int(lp["battery_pct"]) if lp.get("battery_pct") is not None else (
                    int(lp["batteryPct"]) if lp.get("batteryPct") is not None else None
                )
                chg_raw = lp.get("charging")
                chg = (1 if chg_raw else 0) if chg_raw is not None else None
                act = str(lp.get("activity_hint") or lp.get("activityHint") or "").strip()[:32]
                reg = str(lp.get("region_hint") or lp.get("regionHint") or "").strip()[:120]
                if lat is None and not bssid and not ssid and not reg:
                    continue
                uid = str(lp.get("ping_uid") or lp.get("uid") or "").strip()
                if not uid:
                    uid = _sha1_uid(
                        device_id, int(round(ts)),
                        f"{lat:.5f}" if lat is not None else "",
                        f"{lon:.5f}" if lon is not None else "",
                        bssid, provider,
                    )
                cur = self.conn.execute(
                    """
                    INSERT OR IGNORE INTO location_pings (
                        ping_uid, device_id, profile, ts, lat, lon, accuracy_m, speed_mps,
                        altitude_m, provider, wifi_ssid, wifi_bssid, battery_pct, charging,
                        activity_hint, region_hint, raw_json, received_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        uid, device_id, profile, ts, lat, lon, acc, spd, alt,
                        provider, ssid, bssid, batt, chg, act, reg,
                        json.dumps(lp, ensure_ascii=False)[:2000], now,
                    ),
                )
                if cur.rowcount > 0:
                    locs_inserted += 1
                    min_loc_ts = ts if min_loc_ts is None else min(min_loc_ts, ts)
                    max_loc_ts = ts if max_loc_ts is None else max(max_loc_ts, ts)

            for mk in markers:
                if not isinstance(mk, dict):
                    continue
                ts = _parse_ts(mk.get("ts") or mk.get("timestamp"), now)
                tag = str(mk.get("tag") or "").strip().lower()[:64]
                note = str(mk.get("note") or "").strip()[:300]
                if not tag:
                    continue
                lat = float(mk["lat"]) if mk.get("lat") is not None else None
                lon = float(mk["lon"]) if mk.get("lon") is not None else None
                uid = str(mk.get("marker_uid") or mk.get("uid") or _sha1_uid(device_id, int(round(ts)), tag, note))
                cur = self.conn.execute(
                    """
                    INSERT OR IGNORE INTO mobile_markers (
                        marker_uid, device_id, profile, ts, tag, note, lat, lon, received_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (uid, device_id, profile, ts, tag, note, lat, lon, now),
                )
                markers_inserted += cur.rowcount

            self.conn.commit()
            if min_loc_ts is not None and max_loc_ts is not None:
                # Fast local pass immediately (saved places + cached OSM), then async OSM enrichment.
                venues.recompute_segments(
                    self.conn,
                    window_start=min_loc_ts,
                    window_end=max_loc_ts,
                    allow_osm=False,
                )
                if self.allow_osm:
                    self.schedule_recompute(min_loc_ts, max_loc_ts)

        return {
            "ok": True,
            "apps_inserted": apps_inserted,
            "locs_inserted": locs_inserted,
            "markers_inserted": markers_inserted,
        }

    def ingest_owntracks(self, payload: dict[str, Any], device_header: str = "") -> dict[str, Any]:
        """Accept OwnTracks HTTP JSON (_type: location | transition) as drop-in fallback."""
        otype = str(payload.get("_type") or "").strip().lower()
        device_id = (device_header or str(payload.get("tid") or "pixel7")).strip()[:64]

        if otype == "transition":
            desc = str(payload.get("desc") or "").strip()
            lat = float(payload["lat"]) if payload.get("lat") is not None else None
            lon = float(payload["lon"]) if payload.get("lon") is not None else None
            ts = _parse_ts(payload.get("tst"))
            ev = str(payload.get("event") or "").strip().lower()
            if desc and lat is not None and lon is not None:
                self.upsert_place_if_missing(desc, lat, lon, source="owntracks")
            ping = {
                "ts": ts,
                "lat": lat,
                "lon": lon,
                "accuracy_m": payload.get("acc"),
                "provider": "owntracks",
                "region_hint": desc if ev == "enter" else "",
            }
            res = self.ingest_mobile_batch({"device_id": device_id, "profile": "personal", "location_pings": [ping]})
            return {"ok": True, "owntracks_type": "transition", **res}

        if otype == "location":
            inregions = payload.get("inregions") or []
            region_hint = str(inregions[0]) if isinstance(inregions, list) and inregions else ""
            # OwnTracks reports vel in km/h; convert to m/s.
            vel_kmh = payload.get("vel")
            speed_mps = (float(vel_kmh) / 3.6) if vel_kmh is not None else None
            ping = {
                "ts": _parse_ts(payload.get("tst")),
                "lat": payload.get("lat"),
                "lon": payload.get("lon"),
                "accuracy_m": payload.get("acc"),
                "speed_mps": speed_mps,
                "altitude_m": payload.get("alt"),
                "provider": "owntracks",
                "wifi_ssid": payload.get("SSID") or "",
                "wifi_bssid": payload.get("BSSID") or "",
                "battery_pct": payload.get("batt"),
                "charging": (payload.get("bs") == 2) if payload.get("bs") is not None else None,
                "region_hint": region_hint,
            }
            res = self.ingest_mobile_batch({"device_id": device_id, "profile": "personal", "location_pings": [ping]})
            return {"ok": True, "owntracks_type": "location", **res}

        return {"ok": True, "ignored": otype or "unknown"}

    def ingest_laptop_wifi(self, payload: dict[str, Any]) -> dict[str, Any]:
        ssid = venues.normalize_ssid(payload.get("wifi_ssid") or payload.get("ssid"))
        bssid = venues.normalize_bssid(payload.get("wifi_bssid") or payload.get("bssid"))
        if not bssid and not ssid:
            return {"ok": True, "locs_inserted": 0}
        device_id = str(payload.get("device_id") or "nixUltra").strip()[:64]
        ts = _parse_ts(payload.get("ts"))
        return self.ingest_mobile_batch({
            "device_id": device_id,
            "profile": "personal",
            "location_pings": [{
                "ts": ts,
                "provider": "laptop_wifi",
                "wifi_ssid": ssid,
                "wifi_bssid": bssid,
            }],
        })

    def upsert_place_if_missing(self, name: str, lat: float, lon: float, source: str = "owntracks") -> None:
        now = time.time()
        with self._lock:
            row = self.conn.execute("SELECT id FROM places WHERE lower(name) = lower(?)", (name,)).fetchone()
            if row is not None:
                return
            self.conn.execute(
                """
                INSERT INTO places (name, venue_type, lat, lon, radius_m, source, created_at, updated_at)
                VALUES (?, 'other', ?, ?, 65.0, ?, ?, ?)
                """,
                (name, lat, lon, source, now, now),
            )
            self.conn.commit()

    def list_places(self) -> list[dict[str, Any]]:
        with self._lock:
            return venues.load_places(self.conn)

    def upsert_place(self, body: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        pid = body.get("id")
        name = str(body.get("name") or "").strip()
        if not name:
            raise ValueError("place name is required")
        venue_type = str(body.get("venue_type") or "other").strip().lower()
        lat = float(body["lat"]) if body.get("lat") is not None else None
        lon = float(body["lon"]) if body.get("lon") is not None else None
        radius_m = float(body.get("radius_m") or 65.0)
        bssids = [venues.normalize_bssid(x) for x in (body.get("wifi_bssids") or [])]
        bssids = sorted({x for x in bssids if x})
        ssids = [venues.normalize_ssid(x) for x in (body.get("wifi_ssids") or [])]
        ssids = sorted({x for x in ssids if x and x.lower() not in venues.GENERIC_SSIDS})
        address = str(body.get("address") or "").strip()

        with self._lock:
            if pid is None:
                existing = self.conn.execute("SELECT * FROM places WHERE lower(name) = lower(?)", (name,)).fetchone()
                if existing is not None:
                    pid = int(existing["id"])
                    # Merge Wi-Fi BSSIDs/SSIDs with existing place instead of wiping them.
                    old_b = [venues.normalize_bssid(x) for x in json.loads(existing["wifi_bssids_json"] or "[]")]
                    old_s = [venues.normalize_ssid(x) for x in json.loads(existing["wifi_ssids_json"] or "[]")]
                    bssids = sorted({x for x in (old_b + bssids) if x})
                    ssids = sorted({x for x in (old_s + ssids) if x and x.lower() not in venues.GENERIC_SSIDS})
                    if lat is None and existing["lat"] is not None:
                        lat = float(existing["lat"])
                        lon = float(existing["lon"])
                    if not address and existing["address"]:
                        address = str(existing["address"])

            if pid is not None:
                self.conn.execute(
                    """
                    UPDATE places
                    SET name=?, venue_type=?, lat=?, lon=?, radius_m=?,
                        wifi_bssids_json=?, wifi_ssids_json=?, address=?, source='manual', updated_at=?
                    WHERE id=?
                    """,
                    (name, venue_type, lat, lon, radius_m, json.dumps(bssids), json.dumps(ssids), address, now, int(pid)),
                )
            else:
                cur = self.conn.execute(
                    """
                    INSERT INTO places (
                        name, venue_type, lat, lon, radius_m,
                        wifi_bssids_json, wifi_ssids_json, source, address, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'manual', ?, ?, ?)
                    """,
                    (name, venue_type, lat, lon, radius_m, json.dumps(bssids), json.dumps(ssids), address, now, now),
                )
                pid = int(cur.lastrowid)
            self.conn.commit()
            # Retroactively re-label segments over the last 90 days.
            venues.recompute_segments(
                self.conn,
                window_start=now - 90 * 86400.0,
                window_end=now + 60.0,
                allow_osm=False,
            )

        return {
            "id": pid,
            "name": name,
            "venue_type": venue_type,
            "lat": lat,
            "lon": lon,
            "radius_m": radius_m,
            "wifi_bssids": bssids,
            "wifi_ssids": ssids,
            "address": address,
        }

    def delete_place(self, pid: int) -> bool:
        now = time.time()
        with self._lock:
            cur = self.conn.execute("DELETE FROM places WHERE id = ?", (pid,))
            self.conn.commit()
            if cur.rowcount > 0:
                venues.recompute_segments(
                    self.conn,
                    window_start=now - 90 * 86400.0,
                    window_end=now + 60.0,
                    allow_osm=False,
                )
                return True
            return False

    def query_sync(
        self,
        since_app_id: int = 0,
        since_seg_updated: float = 0.0,
        since_marker_id: int = 0,
        limit: int = 2000,
    ) -> dict[str, Any]:
        lim = max(1, min(5000, int(limit)))
        with self._lock:
            app_rows = self.conn.execute(
                "SELECT * FROM mobile_app_events WHERE id > ? ORDER BY id ASC LIMIT ?",
                (since_app_id, lim),
            ).fetchall()
            seg_rows = self.conn.execute(
                "SELECT * FROM location_segments WHERE updated_at > ? ORDER BY updated_at ASC, start_ts ASC LIMIT ?",
                (since_seg_updated, lim),
            ).fetchall()
            mk_rows = self.conn.execute(
                "SELECT * FROM mobile_markers WHERE id > ? ORDER BY id ASC LIMIT ?",
                (since_marker_id, lim),
            ).fetchall()
            places = venues.load_places(self.conn)
            latest_ping = self.conn.execute(
                "SELECT * FROM location_pings ORDER BY ts DESC LIMIT 1"
            ).fetchone()

        apps = [dict(r) for r in app_rows]
        segs = [dict(r) for r in seg_rows]
        mks = [dict(r) for r in mk_rows]
        next_app_id = max((a["id"] for a in apps), default=since_app_id)
        next_seg_updated = max((float(s["updated_at"]) for s in segs), default=since_seg_updated)
        next_marker_id = max((m["id"] for m in mks), default=since_marker_id)

        return {
            "app_events": apps,
            "location_segments": segs,
            "markers": mks,
            "places": places,
            "latest_ping": dict(latest_ping) if latest_ping is not None else None,
            "cursors": {
                "next_app_id": next_app_id,
                "next_seg_updated": next_seg_updated,
                "next_marker_id": next_marker_id,
            },
            "has_more": len(apps) >= lim or len(segs) >= lim or len(mks) >= lim,
        }

    def query_segments(self, start_ts: float, end_ts: float) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT * FROM location_segments
                WHERE end_ts >= ? AND start_ts <= ?
                ORDER BY start_ts ASC
                """,
                (start_ts, end_ts),
            ).fetchall()
        return [dict(r) for r in rows]

    def query_markers_for_day(self, day_key: str, tag: str | None = None) -> list[dict[str, Any]]:
        start_ts, end_ts = pk_summary.waking_day_bounds(day_key)
        with self._lock:
            if tag:
                rows = self.conn.execute(
                    """
                    SELECT id, marker_uid, device_id, profile, ts, tag, note, lat, lon, received_at
                    FROM mobile_markers
                    WHERE ts >= ? AND ts < ? AND tag = ?
                    ORDER BY ts DESC, id DESC
                    """,
                    (start_ts, end_ts, tag),
                ).fetchall()
            else:
                rows = self.conn.execute(
                    """
                    SELECT id, marker_uid, device_id, profile, ts, tag, note, lat, lon, received_at
                    FROM mobile_markers
                    WHERE ts >= ? AND ts < ?
                    ORDER BY ts DESC, id DESC
                    """,
                    (start_ts, end_ts),
                ).fetchall()
        return [dict(r) for r in rows]

    def insert_marker(self, body: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        tag = str(body.get("tag") or "").strip().lower()[:64]
        if not tag:
            raise ValueError("tag is required")
        note = str(body.get("note") or "").strip()[:300]
        ts = _parse_ts(body.get("at") or body.get("ts") or body.get("timestamp"), now)
        device_id = str(body.get("device_id") or body.get("source") or "grail").strip()[:120]
        profile = str(body.get("profile") or "personal").strip().lower()
        if profile not in ("personal", "work"):
            profile = "personal"
        lat = float(body["lat"]) if body.get("lat") is not None else None
        lon = float(body["lon"]) if body.get("lon") is not None else None
        uid = str(body.get("marker_uid") or body.get("uid") or _sha1_uid(device_id, int(round(ts)), tag, note, now))
        with self._lock:
            self.conn.execute(
                """
                INSERT OR REPLACE INTO mobile_markers (
                    marker_uid, device_id, profile, ts, tag, note, lat, lon, received_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (uid, device_id, profile, ts, tag, note, lat, lon, now),
            )
            row = self.conn.execute(
                "SELECT id, marker_uid, device_id, profile, ts, tag, note, lat, lon, received_at FROM mobile_markers WHERE marker_uid = ?",
                (uid,),
            ).fetchone()
            self.conn.commit()
        day_key = pk_summary.waking_day_key(ts)
        day_markers = self.query_markers_for_day(day_key)
        pk = pk_summary.build_pk_day_summary(day_markers, day_key, now)
        return {"ok": True, "marker": dict(row) if row else None, "day_key": day_key, "pk": pk}

    def delete_marker(self, marker_uid: str) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            row = self.conn.execute("SELECT ts FROM mobile_markers WHERE marker_uid = ?", (marker_uid,)).fetchone()
            if not row:
                return {"ok": False}
            day_key = pk_summary.waking_day_key(float(row["ts"]))
            self.conn.execute("DELETE FROM mobile_markers WHERE marker_uid = ?", (marker_uid,))
            self.conn.commit()
        day_markers = self.query_markers_for_day(day_key)
        pk = pk_summary.build_pk_day_summary(day_markers, day_key, now)
        return {"ok": True, "day_key": day_key, "pk": pk}

    def query_day_summary(self, day_key: str) -> dict[str, Any]:
        now = time.time()
        start_ts, end_ts = pk_summary.waking_day_bounds(day_key)
        markers = self.query_markers_for_day(day_key)
        pk = pk_summary.build_pk_day_summary(markers, day_key, now)
        segments = self.query_segments(start_ts, end_ts)
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT profile, SUM(duration_sec) AS sec
                FROM mobile_app_events
                WHERE end_ts >= ? AND start_ts <= ?
                GROUP BY profile
                """,
                (start_ts, end_ts),
            ).fetchall()
        mob = {str(r["profile"]): round(float(r["sec"] or 0.0) / 60.0, 1) for r in rows}
        cur_venue = segments[-1]["place_name"] if segments else None
        return {
            "ok": True,
            "day_key": day_key,
            "current_venue": cur_venue,
            "segments": segments,
            "mobile": {
                "work_minutes": mob.get("work", 0.0),
                "personal_minutes": mob.get("personal", 0.0),
            },
            "markers": markers,
            "pk": pk,
        }

    def health(self) -> dict[str, Any]:
        with self._lock:
            app_counts = {}
            for r in self.conn.execute(
                "SELECT profile, COUNT(*) AS n, MAX(end_ts) AS latest FROM mobile_app_events GROUP BY profile"
            ).fetchall():
                app_counts[str(r["profile"])] = {"rows": int(r["n"]), "latest_ts": r["latest"]}
            loc_row = self.conn.execute("SELECT COUNT(*) AS n, MAX(ts) AS latest FROM location_pings").fetchone()
            seg_row = self.conn.execute("SELECT COUNT(*) AS n, MAX(end_ts) AS latest FROM location_segments").fetchone()
            pl_row = self.conn.execute("SELECT COUNT(*) AS n FROM places").fetchone()
            cur_seg = self.conn.execute(
                "SELECT kind, place_name, venue_type, start_ts, end_ts, lat, lon, wifi_ssid, wifi_bssid FROM location_segments ORDER BY end_ts DESC LIMIT 1"
            ).fetchone()
        return {
            "ok": True,
            "version": VERSION,
            "server_time": time.time(),
            "mobile_profiles": app_counts,
            "location_pings": {"rows": int(loc_row["n"]), "latest_ts": loc_row["latest"]},
            "location_segments": {"rows": int(seg_row["n"]), "latest_ts": seg_row["latest"]},
            "places_count": int(pl_row["n"]),
            "current_segment": dict(cur_seg) if cur_seg is not None else None,
        }


def _check_auth(headers: Any, query: dict[str, list[str]], expected_token: str, allow_query_token: bool = False) -> bool:
    if not expected_token:
        return True
    auth = (headers.get("Authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        tok = auth[7:].strip()
        if hmac.compare_digest(tok, expected_token):
            return True
    elif auth.lower().startswith("basic "):
        try:
            decoded = base64.b64decode(auth[6:].strip()).decode("utf-8", errors="ignore")
            if ":" in decoded:
                _user, pwd = decoded.split(":", 1)
                if hmac.compare_digest(pwd, expected_token):
                    return True
        except Exception:
            pass
    if allow_query_token:
        qtok = (query.get("token") or [""])[0].strip()
        if qtok and hmac.compare_digest(qtok, expected_token):
            return True
    return False


def make_handler(store: TelemHubStore, token: str, ingest_only: bool = False):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            mode = "ingest" if ingest_only else "admin"
            sys.stderr.write(f"[telem-hub:{mode}] {self.address_string()} {fmt % args}\n")

        def _send_json(self, status: int, payload: Any) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length < 0 or length > MAX_BODY_BYTES:
                raise ValueError(f"body size out of bounds ({length})")
            if length == 0:
                return {}
            raw = self.rfile.read(length)
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("JSON body must be an object")
            return parsed

        def do_GET(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path.rstrip("/") or "/"
            qs = urllib.parse.parse_qs(parsed.query)

            if not _check_auth(self.headers, qs, token, allow_query_token=False):
                self._send_json(401, {"error": "unauthorized"})
                return

            if path == "/api/v1/health":
                if ingest_only:
                    self._send_json(200, {"ok": True, "version": VERSION, "mode": "ingest-only"})
                else:
                    self._send_json(200, store.health())
                return

            if path.startswith("/api/v1/wake-guard/appeals/"):
                raw_id = path.rsplit("/", 1)[-1].strip()
                try:
                    aid = int(raw_id)
                except ValueError:
                    self._send_json(400, {"error": "invalid_appeal_id"})
                    return
                inc_tr = (not ingest_only) and ((qs.get("transcript") or ["0"])[0] in ("1", "true", "yes"))
                item = store.get_wake_appeal(aid, include_transcript=inc_tr)
                if item is None:
                    self._send_json(404, {"error": "not_found"})
                else:
                    self._send_json(200, item)
                return

            if ingest_only:
                self._send_json(404, {"error": "not_found"})
                return

            if path == "/api/v1/sync":
                since_app = int((qs.get("since_app_id") or ["0"])[0])
                since_seg = float((qs.get("since_seg_updated") or ["0"])[0])
                since_mk = int((qs.get("since_marker_id") or ["0"])[0])
                lim = int((qs.get("limit") or ["2000"])[0])
                self._send_json(200, store.query_sync(since_app, since_seg, since_mk, lim))
                return

            if path == "/api/v1/segments":
                now = time.time()
                start_ts = float((qs.get("start") or [str(now - 86400)])[0])
                end_ts = float((qs.get("end") or [str(now)])[0])
                self._send_json(200, {"segments": store.query_segments(start_ts, end_ts)})
                return

            if path == "/api/v1/places":
                self._send_json(200, {"places": store.list_places()})
                return

            if path == "/api/v1/markers":
                now = time.time()
                day_key = (qs.get("day") or [pk_summary.waking_day_key(now)])[0].strip()
                tag = (qs.get("tag") or [""])[0].strip().lower() or None
                markers = store.query_markers_for_day(day_key, tag=tag)
                pk_markers = markers if tag is None else store.query_markers_for_day(day_key, tag="meds")
                pk = pk_summary.build_pk_day_summary(pk_markers, day_key, now)
                self._send_json(200, {"day_key": day_key, "markers": markers, "pk": pk})
                return

            if path == "/api/v1/day-summary":
                now = time.time()
                day_key = (qs.get("date") or qs.get("day") or [pk_summary.waking_day_key(now)])[0].strip()
                self._send_json(200, store.query_day_summary(day_key))
                return

            if path == "/api/v1/wake-guard/challenge":
                self._send_json(200, store.wake_challenge())
                return

            if path == "/api/v1/wake-guard/status":
                self._send_json(200, store.get_wake_guard_status())
                return

            if path == "/api/v1/wake-guard/appeals":
                lim = int((qs.get("limit") or ["15"])[0])
                inc_tr = (qs.get("transcript") or ["0"])[0] in ("1", "true", "yes")
                self._send_json(200, {"ok": True, "appeals": store.list_wake_appeals(limit=lim, include_transcript=inc_tr)})
                return

            self._send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path.rstrip("/") or "/"
            qs = urllib.parse.parse_qs(parsed.query)
            if not _check_auth(self.headers, qs, token, allow_query_token=False):
                self._send_json(401, {"error": "unauthorized"})
                return

            try:
                body = self._read_json()
            except Exception as exc:
                self._send_json(400, {"error": str(exc)})
                return

            try:
                if path == "/api/v1/mobile/batch":
                    self._send_json(200, store.ingest_mobile_batch(body))
                    return
                if path == "/api/v1/owntracks":
                    dev = (self.headers.get("X-Limit-D") or "").strip()
                    res = store.ingest_owntracks(body, device_header=dev)
                    # OwnTracks expects a JSON array response (empty array = no remote commands).
                    if self.headers.get("X-Limit-U") or "_type" in body:
                        self._send_json(200, [])
                    else:
                        self._send_json(200, res)
                    return
                if path == "/api/v1/wake-guard/appeal":
                    self._send_json(200, store.submit_wake_appeal(body))
                    return
                if ingest_only:
                    self._send_json(404, {"error": "not_found"})
                    return
                if path == "/api/v1/laptop/wifi":
                    self._send_json(200, store.ingest_laptop_wifi(body))
                    return
                if path == "/api/v1/desktop/heartbeat":
                    self._send_json(200, store.ingest_desktop_heartbeat(body))
                    return
                if path == "/api/v1/wake-guard/config":
                    self._send_json(200, store.update_wake_guard_config(body))
                    return
                if path == "/api/v1/wake-guard/test":
                    res = store.trigger_wake_guard_test()
                    self._send_json(200 if res.get("ok") else 502, res)
                    return
                if path == "/api/v1/places":
                    pl = store.upsert_place(body)
                    self._send_json(200, {"ok": True, "place": pl})
                    return
                if path == "/api/v1/markers":
                    res = store.insert_marker(body)
                    self._send_json(201, res)
                    return
                if path == "/api/v1/recompute":
                    days = float(body.get("days") or 30.0)
                    allow_osm = bool(body.get("allow_osm", True))
                    now = time.time()
                    with store._lock:
                        segs = venues.recompute_segments(
                            store.conn,
                            window_start=now - days * 86400.0,
                            window_end=now + 60.0,
                            allow_osm=allow_osm,
                        )
                    self._send_json(200, {"ok": True, "segments": len(segs)})
                    return
                self._send_json(404, {"error": "not_found"})
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            except Exception as exc:
                self._send_json(500, {"error": str(exc)})

        def do_PUT(self) -> None:
            if ingest_only:
                self._send_json(404, {"error": "not_found"})
                return
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path.rstrip("/") or "/"
            qs = urllib.parse.parse_qs(parsed.query)
            if not _check_auth(self.headers, qs, token, allow_query_token=False):
                self._send_json(401, {"error": "unauthorized"})
                return
            try:
                body = self._read_json()
            except Exception as exc:
                self._send_json(400, {"error": str(exc)})
                return
            if path == "/api/v1/wake-guard/config":
                self._send_json(200, store.update_wake_guard_config(body))
                return
            self._send_json(404, {"error": "not_found"})

        def do_DELETE(self) -> None:
            if ingest_only:
                self._send_json(404, {"error": "not_found"})
                return
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path.rstrip("/") or "/"
            qs = urllib.parse.parse_qs(parsed.query)
            if not _check_auth(self.headers, qs, token, allow_query_token=False):
                self._send_json(401, {"error": "unauthorized"})
                return
            if path.startswith("/api/v1/places/"):
                try:
                    pid = int(path.rsplit("/", 1)[-1])
                except ValueError:
                    self._send_json(400, {"error": "invalid_place_id"})
                    return
                ok = store.delete_place(pid)
                self._send_json(200 if ok else 404, {"ok": ok})
                return
            if path.startswith("/api/v1/markers/"):
                uid = urllib.parse.unquote(path.rsplit("/", 1)[-1]).strip()
                if not uid:
                    self._send_json(400, {"error": "invalid_marker_uid"})
                    return
                res = store.delete_marker(uid)
                self._send_json(200 if res.get("ok") else 404, res)
                return
            self._send_json(404, {"error": "not_found"})

    return Handler


def main() -> int:
    parser = argparse.ArgumentParser(description="Personal mobile & location telemetry ingest hub")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8785)
    parser.add_argument("--ingest-only-port", type=int, default=0, help="Optional second listener exposing only write-only mobile ingest (for public Tailscale Funnel)")
    parser.add_argument("--db", default="/var/lib/telem-hub/telem.sqlite")
    parser.add_argument("--token-file", default="/etc/telem-hub/token")
    parser.add_argument("--no-osm", action="store_true")
    args = parser.parse_args()

    token = os.environ.get("TELEM_HUB_TOKEN", "").strip()
    if not token and args.token_file and Path(args.token_file).exists():
        token = Path(args.token_file).read_text(encoding="utf-8").strip()
    if not token:
        print("FATAL: no bearer token found in TELEM_HUB_TOKEN or --token-file", file=sys.stderr)
        return 2

    store = TelemHubStore(args.db, allow_osm=not args.no_osm)
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(store, token, ingest_only=False))
    srv.daemon_threads = True

    ingest_srv: ThreadingHTTPServer | None = None
    if args.ingest_only_port and args.ingest_only_port > 0:
        ingest_srv = ThreadingHTTPServer((args.host, args.ingest_only_port), make_handler(store, token, ingest_only=True))
        ingest_srv.daemon_threads = True
        threading.Thread(target=ingest_srv.serve_forever, daemon=True).start()
        print(f"[telem-hub] write-only ingest listener on http://{args.host}:{args.ingest_only_port}", flush=True)

    def _stop(_sig, _frame):
        threading.Thread(target=srv.shutdown, daemon=True).start()
        if ingest_srv is not None:
            threading.Thread(target=ingest_srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    print(f"[telem-hub] listening on http://{args.host}:{args.port} db={args.db}", flush=True)
    try:
        srv.serve_forever()
    finally:
        if ingest_srv is not None:
            ingest_srv.server_close()
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
