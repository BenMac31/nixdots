#!/usr/bin/env python3
"""Local cache, Wi-Fi venue sensor, and incremental telem-hub sync client."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


DEFAULT_HUB_URL = os.environ.get("TELEM_HUB_URL", "https://ben-comms-hub.prairiedog-galaxy.ts.net:8785")
DEFAULT_HUB_TOKEN_FILE = Path(os.environ.get("TELEM_HUB_TOKEN_FILE", str(Path.home() / ".config/telemetry/hub-token")))
DEFAULT_MOBILE_DB = Path(os.environ.get("TELEM_MOBILE_DB", str(Path.home() / ".local/share/telemetry/mobile_cache.sqlite")))

CACHE_SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA busy_timeout = 3000;

CREATE TABLE IF NOT EXISTS sync_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mobile_app_events (
    id INTEGER PRIMARY KEY,
    event_uid TEXT UNIQUE NOT NULL,
    device_id TEXT NOT NULL,
    profile TEXT NOT NULL,
    start_ts REAL NOT NULL,
    end_ts REAL NOT NULL,
    duration_sec REAL NOT NULL,
    package_name TEXT NOT NULL,
    app_label TEXT NOT NULL DEFAULT '',
    class_name TEXT NOT NULL DEFAULT '',
    event_type TEXT NOT NULL DEFAULT 'app'
);
CREATE INDEX IF NOT EXISTS idx_cm_app_start ON mobile_app_events(start_ts);
CREATE INDEX IF NOT EXISTS idx_cm_app_profile ON mobile_app_events(profile, start_ts);

CREATE TABLE IF NOT EXISTS location_segments (
    seg_uid TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    start_ts REAL NOT NULL,
    end_ts REAL NOT NULL,
    duration_sec REAL NOT NULL,
    place_id INTEGER,
    place_name TEXT NOT NULL,
    venue_type TEXT NOT NULL,
    lat REAL,
    lon REAL,
    wifi_ssid TEXT NOT NULL DEFAULT '',
    wifi_bssid TEXT NOT NULL DEFAULT '',
    origin_place TEXT NOT NULL DEFAULT '',
    dest_place TEXT NOT NULL DEFAULT '',
    distance_m REAL NOT NULL DEFAULT 0.0,
    avg_speed_mps REAL NOT NULL DEFAULT 0.0,
    max_speed_mps REAL NOT NULL DEFAULT 0.0,
    commute_mode TEXT NOT NULL DEFAULT '',
    ping_count INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cm_seg_start ON location_segments(start_ts);

CREATE TABLE IF NOT EXISTS places (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    venue_type TEXT NOT NULL DEFAULT 'other',
    lat REAL,
    lon REAL,
    radius_m REAL NOT NULL DEFAULT 65.0,
    wifi_bssids_json TEXT NOT NULL DEFAULT '[]',
    wifi_ssids_json TEXT NOT NULL DEFAULT '[]',
    source TEXT NOT NULL DEFAULT 'manual',
    address TEXT NOT NULL DEFAULT ''
);
"""


def init_cache_db(db_path: Path = DEFAULT_MOBILE_DB) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.executescript(CACHE_SCHEMA_SQL)
    return conn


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


def _split_nmcli_terse(line: str) -> list[str]:
    # nmcli -t escapes literal colons with '\:'.
    parts = re.split(r"(?<!\\):", line)
    return [p.replace(r"\:", ":").replace(r"\\", "\\") for p in parts]


def read_wifi_state(nmcli_bin: str = "nmcli") -> dict[str, Any]:
    """Read currently connected Wi-Fi SSID/BSSID with zero rescan overhead (~30ms)."""
    if not nmcli_bin:
        return {"connected": False, "ssid": "", "bssid": ""}
    try:
        out = subprocess.check_output(
            [nmcli_bin, "-t", "-f", "ACTIVE,SSID,BSSID", "dev", "wifi", "list", "--rescan", "no"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
        )
        for line in out.splitlines():
            cols = _split_nmcli_terse(line.strip())
            if len(cols) >= 3 and cols[0].lower() == "yes":
                ssid = cols[1].strip()
                bssid = cols[2].strip().lower()
                if bssid in ("00:00:00:00:00:00", "02:00:00:00:00:00"):
                    bssid = ""
                return {"connected": True, "ssid": ssid, "bssid": bssid}
    except Exception:
        pass
    return {"connected": False, "ssid": "", "bssid": ""}


class HubClient:
    def __init__(self, base_url: str = DEFAULT_HUB_URL, token: str = ""):
        self.base_url = base_url.rstrip("/")
        self.token = token or read_hub_token()

    def configured(self) -> bool:
        return bool(self.base_url and self.token)

    def _req(self, method: str, path: str, body: dict[str, Any] | None = None, timeout: float = 8.0) -> Any:
        url = f"{self.base_url}{path}"
        headers = {"Authorization": f"Bearer {self.token}"}
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return json.loads(raw.decode("utf-8")) if raw else {}

    def health(self, timeout: float = 5.0) -> dict[str, Any]:
        return self._req("GET", "/api/v1/health", timeout=timeout)

    def sync(
        self,
        since_app_id: int = 0,
        since_seg_updated: float = 0.0,
        since_marker_id: int = 0,
        limit: int = 2000,
    ) -> dict[str, Any]:
        qs = urllib.parse.urlencode({
            "since_app_id": since_app_id,
            "since_seg_updated": f"{since_seg_updated:.6f}",
            "since_marker_id": since_marker_id,
            "limit": limit,
        })
        return self._req("GET", f"/api/v1/sync?{qs}", timeout=12.0)

    def post_laptop_wifi(self, device_id: str, ssid: str, bssid: str, ts: float | None = None) -> dict[str, Any]:
        return self._req(
            "POST",
            "/api/v1/laptop/wifi",
            {"device_id": device_id, "ssid": ssid, "bssid": bssid, "ts": ts or time.time()},
            timeout=5.0,
        )

    def list_places(self) -> list[dict[str, Any]]:
        res = self._req("GET", "/api/v1/places", timeout=6.0)
        return list(res.get("places") or [])

    def upsert_place(self, body: dict[str, Any]) -> dict[str, Any]:
        return self._req("POST", "/api/v1/places", body, timeout=15.0)

    def delete_place(self, pid: int) -> dict[str, Any]:
        return self._req("DELETE", f"/api/v1/places/{int(pid)}", timeout=10.0)

    def recompute(self, days: float = 30.0, allow_osm: bool = True) -> dict[str, Any]:
        return self._req("POST", "/api/v1/recompute", {"days": days, "allow_osm": allow_osm}, timeout=30.0)


def _get_state(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM sync_state WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row is not None else default


def _set_state(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO sync_state (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def sync_from_hub(
    db_path: Path = DEFAULT_MOBILE_DB,
    hub_url: str = DEFAULT_HUB_URL,
    token_file: Path = DEFAULT_HUB_TOKEN_FILE,
    aw_client: Any = None,
    hostname: str = "",
    max_pages: int = 10,
) -> dict[str, Any]:
    """Incrementally pull new mobile events, segments, markers, and places into local SQLite + optional AW."""
    token = read_hub_token(token_file)
    client = HubClient(hub_url, token)
    if not client.configured():
        return {"ok": False, "error": "hub_not_configured"}

    conn = init_cache_db(db_path)
    total_apps = 0
    total_segs = 0
    total_markers = 0
    try:
        since_app_id = int(_get_state(conn, "since_app_id", "0") or "0")
        since_seg_updated = float(_get_state(conn, "since_seg_updated", "0") or "0")
        since_marker_id = int(_get_state(conn, "since_marker_id", "0") or "0")

        for _ in range(max_pages):
            res = client.sync(
                since_app_id=since_app_id,
                since_seg_updated=since_seg_updated,
                since_marker_id=since_marker_id,
            )
            apps = res.get("app_events") or []
            segs = res.get("location_segments") or []
            mks = res.get("markers") or []
            places = res.get("places") or []
            latest_ping = res.get("latest_ping")

            for ev in apps:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO mobile_app_events (
                        id, event_uid, device_id, profile, start_ts, end_ts, duration_sec,
                        package_name, app_label, class_name, event_type
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(ev["id"]), str(ev["event_uid"]), str(ev["device_id"]), str(ev["profile"]),
                        float(ev["start_ts"]), float(ev["end_ts"]), float(ev["duration_sec"]),
                        str(ev["package_name"]), str(ev.get("app_label") or ""),
                        str(ev.get("class_name") or ""), str(ev.get("event_type") or "app"),
                    ),
                )
                total_apps += 1
                if aw_client is not None and str(ev.get("event_type") or "app") == "app" and float(ev["duration_sec"]) > 0:
                    bid = f"aw-watcher-mobile-{ev['profile']}_{ev['device_id']}"
                    st_dt = datetime.fromtimestamp(float(ev["start_ts"]), tz=timezone.utc)
                    aw_client.post_event(
                        bid,
                        "currentwindow",
                        st_dt,
                        float(ev["duration_sec"]),
                        {
                            "app": str(ev.get("app_label") or ev["package_name"]),
                            "package": str(ev["package_name"]),
                            "title": str(ev.get("class_name") or ""),
                            "profile": str(ev["profile"]),
                            "device_id": str(ev["device_id"]),
                        },
                    )

            for seg in segs:
                # Replace overlapping older segments in the synced range cleanly if place labels updated.
                conn.execute(
                    """
                    INSERT OR REPLACE INTO location_segments (
                        seg_uid, kind, start_ts, end_ts, duration_sec,
                        place_id, place_name, venue_type, lat, lon,
                        wifi_ssid, wifi_bssid, origin_place, dest_place,
                        distance_m, avg_speed_mps, max_speed_mps, commute_mode,
                        ping_count, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(seg["seg_uid"]), str(seg["kind"]), float(seg["start_ts"]), float(seg["end_ts"]),
                        float(seg["duration_sec"]), seg.get("place_id"), str(seg["place_name"]),
                        str(seg["venue_type"]), seg.get("lat"), seg.get("lon"),
                        str(seg.get("wifi_ssid") or ""), str(seg.get("wifi_bssid") or ""),
                        str(seg.get("origin_place") or ""), str(seg.get("dest_place") or ""),
                        float(seg.get("distance_m") or 0.0), float(seg.get("avg_speed_mps") or 0.0),
                        float(seg.get("max_speed_mps") or 0.0), str(seg.get("commute_mode") or ""),
                        int(seg.get("ping_count") or 0), float(seg.get("updated_at") or time.time()),
                    ),
                )
                total_segs += 1

            # Drop obsolete segments whose time range is now superseded by a newer updated_at segment.
            if segs:
                _prune_superseded_segments(conn)

            for mk in mks:
                total_markers += 1
                if aw_client is not None and hostname:
                    mbid = f"aw-watcher-markers_{hostname}"
                    st_dt = datetime.fromtimestamp(float(mk["ts"]), tz=timezone.utc)
                    aw_client.post_event(
                        mbid,
                        "personal.marker",
                        st_dt,
                        0.0,
                        {
                            "tag": str(mk["tag"]),
                            "note": str(mk.get("note") or ""),
                            "source": f"mobile:{mk.get('profile', 'personal')}",
                        },
                    )

            if places is not None:
                conn.execute("DELETE FROM places")
                for pl in places:
                    conn.execute(
                        """
                        INSERT INTO places (id, name, venue_type, lat, lon, radius_m, wifi_bssids_json, wifi_ssids_json, source, address)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            int(pl["id"]), str(pl["name"]), str(pl.get("venue_type") or "other"),
                            pl.get("lat"), pl.get("lon"), float(pl.get("radius_m") or 65.0),
                            json.dumps(pl.get("wifi_bssids") or []),
                            json.dumps(pl.get("wifi_ssids") or []),
                            str(pl.get("source") or "manual"),
                            str(pl.get("address") or ""),
                        ),
                    )

            if latest_ping is not None:
                _set_state(conn, "latest_ping_json", json.dumps(latest_ping))

            cursors = res.get("cursors") or {}
            since_app_id = max(since_app_id, int(cursors.get("next_app_id") or since_app_id))
            since_seg_updated = max(since_seg_updated, float(cursors.get("next_seg_updated") or since_seg_updated))
            since_marker_id = max(since_marker_id, int(cursors.get("next_marker_id") or since_marker_id))
            _set_state(conn, "since_app_id", str(since_app_id))
            _set_state(conn, "since_seg_updated", f"{since_seg_updated:.6f}")
            _set_state(conn, "since_marker_id", str(since_marker_id))
            _set_state(conn, "last_sync_ts", str(time.time()))
            conn.commit()

            if not res.get("has_more"):
                break

        # Mirror current/latest location segment heartbeat to AW so the AW web UI shows current venue too.
        if aw_client is not None and hostname:
            cur_seg = conn.execute(
                "SELECT * FROM location_segments ORDER BY end_ts DESC LIMIT 1"
            ).fetchone()
            if cur_seg is not None and (time.time() - float(cur_seg["end_ts"])) < 6 * 3600:
                aw_client.heartbeat(
                    f"aw-watcher-location_{hostname}",
                    "location.venue",
                    {
                        "kind": str(cur_seg["kind"]),
                        "place_name": str(cur_seg["place_name"]),
                        "venue_type": str(cur_seg["venue_type"]),
                        "wifi_ssid": str(cur_seg["wifi_ssid"] or ""),
                        "wifi_bssid": str(cur_seg["wifi_bssid"] or ""),
                    },
                    pulsetime=180.0,
                )

        return {
            "ok": True,
            "apps_synced": total_apps,
            "segments_synced": total_segs,
            "markers_synced": total_markers,
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        conn.close()


def _prune_superseded_segments(conn: sqlite3.Connection) -> None:
    """If a place rename re-created segments with new seg_uids over the same span, keep the newest updated_at."""
    rows = conn.execute(
        "SELECT seg_uid, start_ts, end_ts, updated_at FROM location_segments ORDER BY updated_at DESC"
    ).fetchall()
    kept: list[tuple[float, float, float]] = []
    to_delete: list[str] = []
    for r in rows:
        st, en, upd = float(r["start_ts"]), float(r["end_ts"]), float(r["updated_at"])
        superseded = False
        for ks, ke, ku in kept:
            if ku > upd + 0.01:
                ov = min(en, ke) - max(st, ks)
                dur = max(1.0, en - st)
                if ov > 0 and (ov / dur) >= 0.5:
                    superseded = True
                    break
        if superseded:
            to_delete.append(str(r["seg_uid"]))
        else:
            kept.append((st, en, upd))
    if to_delete:
        conn.executemany("DELETE FROM location_segments WHERE seg_uid = ?", [(u,) for u in to_delete])


def load_mobile_app_events(start_ts: float, end_ts: float, db_path: Path = DEFAULT_MOBILE_DB) -> list[dict[str, Any]]:
    if not db_path.exists():
        return []
    conn = sqlite3.connect(f"file:{urllib.parse.quote(str(db_path))}?mode=ro", uri=True, timeout=3.0)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT * FROM mobile_app_events
            WHERE end_ts >= ? AND start_ts <= ?
            ORDER BY start_ts ASC
            """,
            (start_ts, end_ts),
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []
    finally:
        conn.close()


def load_location_segments(start_ts: float, end_ts: float, db_path: Path = DEFAULT_MOBILE_DB) -> list[dict[str, Any]]:
    if not db_path.exists():
        return []
    conn = sqlite3.connect(f"file:{urllib.parse.quote(str(db_path))}?mode=ro", uri=True, timeout=3.0)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT * FROM location_segments
            WHERE end_ts >= ? AND start_ts <= ?
            ORDER BY start_ts ASC
            """,
            (start_ts, end_ts),
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []
    finally:
        conn.close()


def load_cached_places(db_path: Path = DEFAULT_MOBILE_DB) -> list[dict[str, Any]]:
    if not db_path.exists():
        return []
    conn = sqlite3.connect(f"file:{urllib.parse.quote(str(db_path))}?mode=ro", uri=True, timeout=3.0)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT * FROM places ORDER BY name ASC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["wifi_bssids"] = json.loads(d.pop("wifi_bssids_json", "[]") or "[]")
            d["wifi_ssids"] = json.loads(d.pop("wifi_ssids_json", "[]") or "[]")
            out.append(d)
        return out
    except Exception:
        return []
    finally:
        conn.close()


def get_cache_status(db_path: Path = DEFAULT_MOBILE_DB) -> dict[str, Any]:
    if not db_path.exists():
        return {"exists": False, "path": str(db_path)}
    conn = sqlite3.connect(f"file:{urllib.parse.quote(str(db_path))}?mode=ro", uri=True, timeout=3.0)
    conn.row_factory = sqlite3.Row
    try:
        profiles = {}
        for r in conn.execute(
            "SELECT profile, COUNT(*) AS n, MAX(end_ts) AS latest FROM mobile_app_events GROUP BY profile"
        ).fetchall():
            profiles[str(r["profile"])] = {"rows": int(r["n"]), "latest_ts": r["latest"]}
        seg_row = conn.execute("SELECT COUNT(*) AS n, MAX(end_ts) AS latest FROM location_segments").fetchone()
        pl_row = conn.execute("SELECT COUNT(*) AS n FROM places").fetchone()
        cur_seg = conn.execute("SELECT * FROM location_segments ORDER BY end_ts DESC LIMIT 1").fetchone()
        last_sync = _get_state(conn, "last_sync_ts", "")
        latest_ping_raw = _get_state(conn, "latest_ping_json", "")
        latest_ping = json.loads(latest_ping_raw) if latest_ping_raw else None
        return {
            "exists": True,
            "path": str(db_path),
            "last_sync_ts": float(last_sync) if last_sync else None,
            "profiles": profiles,
            "segments": {"rows": int(seg_row["n"]), "latest_ts": seg_row["latest"]},
            "places_count": int(pl_row["n"]),
            "current_segment": dict(cur_seg) if cur_seg is not None else None,
            "latest_ping": latest_ping,
        }
    except Exception as exc:
        return {"exists": True, "path": str(db_path), "error": str(exc)}
    finally:
        conn.close()
