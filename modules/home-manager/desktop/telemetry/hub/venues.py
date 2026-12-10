#!/usr/bin/env python3
"""Dwell clustering, commute segmentation, and tiered OSM venue resolution for telem-hub."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS mobile_app_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_uid TEXT UNIQUE NOT NULL,
    device_id TEXT NOT NULL,
    profile TEXT NOT NULL,
    start_ts REAL NOT NULL,
    end_ts REAL NOT NULL,
    duration_sec REAL NOT NULL,
    package_name TEXT NOT NULL,
    app_label TEXT NOT NULL DEFAULT '',
    class_name TEXT NOT NULL DEFAULT '',
    event_type TEXT NOT NULL DEFAULT 'app',
    received_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mobile_app_start ON mobile_app_events(start_ts);
CREATE INDEX IF NOT EXISTS idx_mobile_app_profile_start ON mobile_app_events(profile, start_ts);

CREATE TABLE IF NOT EXISTS location_pings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ping_uid TEXT UNIQUE NOT NULL,
    device_id TEXT NOT NULL,
    profile TEXT NOT NULL DEFAULT 'personal',
    ts REAL NOT NULL,
    lat REAL,
    lon REAL,
    accuracy_m REAL,
    speed_mps REAL,
    altitude_m REAL,
    provider TEXT NOT NULL DEFAULT '',
    wifi_ssid TEXT NOT NULL DEFAULT '',
    wifi_bssid TEXT NOT NULL DEFAULT '',
    battery_pct INTEGER,
    charging INTEGER,
    activity_hint TEXT NOT NULL DEFAULT '',
    region_hint TEXT NOT NULL DEFAULT '',
    raw_json TEXT NOT NULL DEFAULT '',
    received_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_loc_pings_ts ON location_pings(ts);
CREATE INDEX IF NOT EXISTS idx_loc_pings_bssid ON location_pings(wifi_bssid);

CREATE TABLE IF NOT EXISTS mobile_markers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    marker_uid TEXT UNIQUE NOT NULL,
    device_id TEXT NOT NULL,
    profile TEXT NOT NULL DEFAULT 'personal',
    ts REAL NOT NULL,
    tag TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    lat REAL,
    lon REAL,
    received_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mobile_markers_ts ON mobile_markers(ts);

CREATE TABLE IF NOT EXISTS places (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    venue_type TEXT NOT NULL DEFAULT 'other',
    lat REAL,
    lon REAL,
    radius_m REAL NOT NULL DEFAULT 65.0,
    wifi_bssids_json TEXT NOT NULL DEFAULT '[]',
    wifi_ssids_json TEXT NOT NULL DEFAULT '[]',
    source TEXT NOT NULL DEFAULT 'manual',
    address TEXT NOT NULL DEFAULT '',
    osm_id TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS osm_cache (
    geohash_key TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    venue_type TEXT NOT NULL DEFAULT 'other',
    address TEXT NOT NULL DEFAULT '',
    osm_id TEXT NOT NULL DEFAULT '',
    raw_json TEXT NOT NULL DEFAULT '',
    fetched_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS location_segments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    seg_uid TEXT UNIQUE NOT NULL,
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
CREATE INDEX IF NOT EXISTS idx_loc_seg_start ON location_segments(start_ts);
CREATE INDEX IF NOT EXISTS idx_loc_seg_updated ON location_segments(updated_at);
"""

# Public or generic Wi-Fi SSIDs that should never uniquely identify a single venue without GPS/BSSID.
GENERIC_SSIDS = {
    "",
    "<unknown ssid>",
    "xfinitywifi",
    "xfinity",
    "attwifi",
    "google starbucks",
    "starbucks",
    "starbucks wifi",
    "boingo hotspot",
    "eduroam",
    "guest",
    "free wifi",
    "iphone",
    "pixel",
    "androidap",
}

_OSM_RATE_LOCK = threading.Lock()
_OSM_LAST_REQ = 0.0


def init_db(db_path: str | Path) -> sqlite3.Connection:
    p = Path(db_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=10.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_SQL)
    return conn


def normalize_bssid(bssid: str | None) -> str:
    if not bssid:
        return ""
    s = str(bssid).strip().lower().replace("-", ":")
    if s in ("02:00:00:00:00:00", "00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"):
        return ""
    return s


def normalize_ssid(ssid: str | None) -> str:
    if not ssid:
        return ""
    s = str(ssid).strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1].strip()
    if s.lower() == "<unknown ssid>":
        return ""
    return s


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def geohash_grid_key(lat: float, lon: float) -> str:
    # 0.00025 deg is ~28m latitude, small enough to distinguish adjacent city cafes.
    glat = round(lat / 0.00025) * 0.00025
    glon = round(lon / 0.00025) * 0.00025
    return f"{glat:.5f},{glon:.5f}"


def load_places(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM places ORDER BY id ASC").fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        try:
            bssids = [normalize_bssid(x) for x in json.loads(r["wifi_bssids_json"] or "[]")]
            bssids = [x for x in bssids if x]
        except Exception:
            bssids = []
        try:
            ssids = [normalize_ssid(x) for x in json.loads(r["wifi_ssids_json"] or "[]")]
            ssids = [x for x in ssids if x and x.lower() not in GENERIC_SSIDS]
        except Exception:
            ssids = []
        out.append({
            "id": int(r["id"]),
            "name": str(r["name"]),
            "venue_type": str(r["venue_type"] or "other"),
            "lat": float(r["lat"]) if r["lat"] is not None else None,
            "lon": float(r["lon"]) if r["lon"] is not None else None,
            "radius_m": float(r["radius_m"] or 65.0),
            "wifi_bssids": bssids,
            "wifi_ssids": ssids,
            "source": str(r["source"] or "manual"),
            "address": str(r["address"] or ""),
            "osm_id": str(r["osm_id"] or ""),
        })
    return out


def match_saved_place(
    places: list[dict[str, Any]],
    lat: float | None,
    lon: float | None,
    wifi_bssid: str = "",
    wifi_ssid: str = "",
    region_hint: str = "",
) -> dict[str, Any] | None:
    nb = normalize_bssid(wifi_bssid)
    ns = normalize_ssid(wifi_ssid)

    # Tier 1: exact Wi-Fi BSSID match (best indoor precision, immune to GPS drift).
    if nb:
        for pl in places:
            if nb in pl["wifi_bssids"]:
                return pl

    # Tier 2: geofence match (smallest enclosing radius / nearest center).
    if lat is not None and lon is not None:
        candidates: list[tuple[float, float, dict[str, Any]]] = []
        for pl in places:
            if pl["lat"] is None or pl["lon"] is None:
                continue
            d = haversine_m(lat, lon, pl["lat"], pl["lon"])
            if d <= pl["radius_m"]:
                candidates.append((pl["radius_m"], d, pl))
        if candidates:
            candidates.sort(key=lambda x: (x[0], x[1]))
            return candidates[0][2]

    # Tier 3: non-generic saved SSID match (e.g. home or office Wi-Fi when GPS is absent).
    if ns and ns.lower() not in GENERIC_SSIDS:
        for pl in places:
            if any(s.lower() == ns.lower() for s in pl["wifi_ssids"]):
                return pl

    # Tier 4: OwnTracks region hint match by name.
    if region_hint:
        rh = region_hint.strip().lower()
        for pl in places:
            if pl["name"].strip().lower() == rh:
                return pl

    return None


def _classify_osm_tags(tags: dict[str, str]) -> str:
    amenity = (tags.get("amenity") or "").lower()
    shop = (tags.get("shop") or "").lower()
    leisure = (tags.get("leisure") or "").lower()
    office = (tags.get("office") or "").lower()
    if amenity in ("cafe", "coffee_shop") or shop in ("coffee", "tea", "bakery"):
        return "cafe"
    if amenity in ("coworking_space", "library"):
        return "coworking"
    if office or amenity in ("research_institute",):
        return "office"
    if amenity in ("restaurant", "fast_food", "bar", "pub", "food_court", "bistro"):
        return "restaurant"
    if leisure in ("fitness_centre", "sports_centre", "swimming_pool") or amenity == "gym":
        return "gym"
    if amenity in ("bus_station", "ferry_terminal") or tags.get("railway") or tags.get("aeroway"):
        return "transit"
    if shop:
        return "errand"
    return "other"


def _osm_poi_priority(tags: dict[str, str], dist_m: float) -> float:
    amenity = (tags.get("amenity") or "").lower()
    shop = (tags.get("shop") or "").lower()
    bonus = 0.0
    if amenity in ("cafe", "coffee_shop", "coworking_space", "library"):
        bonus = -25.0
    elif shop in ("coffee", "bakery") or tags.get("office"):
        bonus = -15.0
    elif amenity in ("restaurant", "fast_food", "bar", "pub", "gym"):
        bonus = -10.0
    return dist_m + bonus


def _http_get_json(url: str, data: bytes | None = None, timeout: float = 6.0) -> Any:
    global _OSM_LAST_REQ
    with _OSM_RATE_LOCK:
        wait = 1.05 - (time.monotonic() - _OSM_LAST_REQ)
        if wait > 0:
            time.sleep(wait)
        _OSM_LAST_REQ = time.monotonic()

    headers = {
        "User-Agent": "telem-hub/1.0 (personal self-hosted telemetry; contact: local)",
        "Accept": "application/json",
    }
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def lookup_osm_venue(
    conn: sqlite3.Connection,
    lat: float,
    lon: float,
    allow_network: bool = True,
) -> dict[str, str] | None:
    key = geohash_grid_key(lat, lon)
    row = conn.execute("SELECT * FROM osm_cache WHERE geohash_key = ?", (key,)).fetchone()
    if row is not None:
        if row["name"]:
            return {
                "name": str(row["name"]),
                "venue_type": str(row["venue_type"] or "other"),
                "address": str(row["address"] or ""),
                "osm_id": str(row["osm_id"] or ""),
            }
        # Negative cache expires after 7 days so newly mapped cafes are picked up eventually.
        if (time.time() - float(row["fetched_at"] or 0)) < 7 * 86400:
            return None

    if not allow_network:
        return None

    best: dict[str, str] | None = None
    raw_dump: dict[str, Any] = {}

    # 1) Overpass query for named POIs within 45m (great for cafes/coworking/offices in cities).
    try:
        q = (
            "[out:json][timeout:6];"
            f"(node(around:45,{lat:.6f},{lon:.6f})[name];"
            f"way(around:45,{lat:.6f},{lon:.6f})[name];);"
            "out center tags 20;"
        )
        ov = _http_get_json(
            "https://overpass-api.de/api/interpreter",
            data=urllib.parse.urlencode({"data": q}).encode("utf-8"),
            timeout=7.0,
        )
        elems = ov.get("elements") if isinstance(ov, dict) else []
        scored: list[tuple[float, dict[str, Any]]] = []
        for el in elems or []:
            tags = el.get("tags") or {}
            name = (tags.get("name") or "").strip()
            if not name:
                continue
            # Ignore pure streets/highways/bus stops when looking for a venue.
            if tags.get("highway") and not tags.get("amenity") and not tags.get("shop"):
                continue
            elat = el.get("lat") if el.get("lat") is not None else (el.get("center") or {}).get("lat")
            elon = el.get("lon") if el.get("lon") is not None else (el.get("center") or {}).get("lon")
            if elat is None or elon is None:
                continue
            d = haversine_m(lat, lon, float(elat), float(elon))
            scored.append((_osm_poi_priority(tags, d), {"el": el, "tags": tags, "name": name, "dist": d}))
        if scored:
            scored.sort(key=lambda x: x[0])
            top = scored[0][1]
            tags = top["tags"]
            addr_parts = [
                tags.get("addr:housenumber", ""),
                tags.get("addr:street", ""),
                tags.get("addr:city", ""),
            ]
            addr = " ".join(p for p in addr_parts if p).strip()
            best = {
                "name": top["name"],
                "venue_type": _classify_osm_tags(tags),
                "address": addr,
                "osm_id": f"{top['el'].get('type', 'node')}/{top['el'].get('id', '')}",
            }
            raw_dump["overpass"] = top["el"]
    except Exception:
        pass

    # 2) Fallback: Nominatim reverse geocode for building/address name.
    if best is None:
        try:
            url = (
                "https://nominatim.openstreetmap.org/reverse?"
                + urllib.parse.urlencode({
                    "format": "jsonv2",
                    "lat": f"{lat:.6f}",
                    "lon": f"{lon:.6f}",
                    "zoom": "18",
                    "addressdetails": "1",
                })
            )
            nom = _http_get_json(url, timeout=6.0)
            if isinstance(nom, dict) and not nom.get("error"):
                raw_dump["nominatim"] = nom
                addr = nom.get("address") or {}
                name = (
                    (nom.get("name") or "").strip()
                    or " ".join(x for x in [addr.get("house_number", ""), addr.get("road", "")] if x).strip()
                    or (addr.get("neighbourhood") or addr.get("suburb") or "").strip()
                )
                tags = {
                    "amenity": str(nom.get("type") or "") if nom.get("category") == "amenity" else "",
                    "shop": str(nom.get("type") or "") if nom.get("category") == "shop" else "",
                    "office": str(nom.get("type") or "") if nom.get("category") == "office" else "",
                    "leisure": str(nom.get("type") or "") if nom.get("category") == "leisure" else "",
                }
                if name:
                    best = {
                        "name": name,
                        "venue_type": _classify_osm_tags(tags),
                        "address": str(nom.get("display_name") or "")[:200],
                        "osm_id": f"{nom.get('osm_type', '')}/{nom.get('osm_id', '')}",
                    }
        except Exception:
            pass

    now = time.time()
    conn.execute(
        """
        INSERT INTO osm_cache (geohash_key, name, venue_type, address, osm_id, raw_json, fetched_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(geohash_key) DO UPDATE SET
            name=excluded.name,
            venue_type=excluded.venue_type,
            address=excluded.address,
            osm_id=excluded.osm_id,
            raw_json=excluded.raw_json,
            fetched_at=excluded.fetched_at
        """,
        (
            key,
            best["name"] if best else "",
            best["venue_type"] if best else "other",
            best["address"] if best else "",
            best["osm_id"] if best else "",
            json.dumps(raw_dump)[:8000],
            now,
        ),
    )
    conn.commit()
    return best


def _dominant_nonempty(values: list[str]) -> str:
    counts: dict[str, int] = {}
    for v in values:
        if v:
            counts[v] = counts.get(v, 0) + 1
    if not counts:
        return ""
    return max(counts.items(), key=lambda kv: kv[1])[0]


def _classify_commute_mode(
    distance_m: float,
    avg_speed_mps: float,
    max_speed_mps: float,
    activity_hints: list[str],
) -> str:
    hint = _dominant_nonempty([h.lower() for h in activity_hints if h and h.lower() not in ("unknown", "still")])
    if hint in ("walking", "running", "on_foot"):
        return "walk"
    if hint in ("cycling", "on_bicycle", "bike"):
        return "bike"
    if hint in ("driving", "in_vehicle", "transit"):
        return "transit_or_drive"

    if max_speed_mps <= 2.6 and avg_speed_mps <= 2.2:
        return "walk"
    if max_speed_mps <= 7.8 and avg_speed_mps <= 6.2:
        return "bike"
    if distance_m > 0:
        return "transit_or_drive"
    return "unknown"


def _resolve_cluster_venue(
    conn: sqlite3.Connection,
    places: list[dict[str, Any]],
    lat: float | None,
    lon: float | None,
    wifi_bssid: str,
    wifi_ssid: str,
    region_hint: str,
    allow_osm: bool,
) -> tuple[int | None, str, str]:
    pl = match_saved_place(places, lat, lon, wifi_bssid=wifi_bssid, wifi_ssid=wifi_ssid, region_hint=region_hint)
    if pl is not None:
        return pl["id"], pl["name"], pl["venue_type"]

    if region_hint:
        return None, region_hint.strip(), "other"

    if lat is not None and lon is not None:
        osm = lookup_osm_venue(conn, lat, lon, allow_network=allow_osm)
        if osm is not None:
            return None, osm["name"], osm["venue_type"]
        return None, f"Unknown ({lat:.4f}, {lon:.4f})", "other"

    if wifi_ssid and wifi_ssid.lower() not in GENERIC_SSIDS:
        return None, f"Wi-Fi: {wifi_ssid}", "other"
    return None, "Unknown", "other"


def _seg_uid(kind: str, start_ts: float, end_ts: float, place_name: str) -> str:
    raw = f"{kind}|{int(round(start_ts))}|{int(round(end_ts))}|{place_name}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:24]


def recompute_segments(
    conn: sqlite3.Connection,
    window_start: float | None = None,
    window_end: float | None = None,
    allow_osm: bool = True,
    min_dwell_sec: float = 240.0,
    cluster_radius_m: float = 75.0,
    max_stationary_bridge_sec: float = 6 * 3600.0,
) -> list[dict[str, Any]]:
    """Cluster location_pings into continuous venue visits and commute segments."""
    places = load_places(conn)

    params: list[Any] = []
    where = []
    if window_start is not None:
        where.append("ts >= ?")
        params.append(window_start - 7200.0)
    if window_end is not None:
        where.append("ts <= ?")
        params.append(window_end + 3600.0)
    sql = "SELECT * FROM location_pings"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY ts ASC, id ASC"
    raw_rows = conn.execute(sql, params).fetchall()
    if not raw_rows:
        return []

    # Step 1: filter noisy GPS pings and enrich laptop_wifi pings that match a saved place.
    pings: list[dict[str, Any]] = []
    for r in raw_rows:
        lat = float(r["lat"]) if r["lat"] is not None else None
        lon = float(r["lon"]) if r["lon"] is not None else None
        acc = float(r["accuracy_m"]) if r["accuracy_m"] is not None else None
        bssid = normalize_bssid(r["wifi_bssid"])
        ssid = normalize_ssid(r["wifi_ssid"])
        region = (r["region_hint"] or "").strip()

        # Drop coarse cell-tower fixes (>180m accuracy) unless they carry a known BSSID or region.
        if acc is not None and acc > 180.0 and not bssid and not region:
            continue

        matched = match_saved_place(places, lat, lon, wifi_bssid=bssid, wifi_ssid=ssid, region_hint=region)
        if lat is None and matched is not None and matched["lat"] is not None:
            lat = matched["lat"]
            lon = matched["lon"]
        if lat is None and not matched and not bssid:
            continue

        # Reject impossible GPS teleport spikes (> 85 m/s = 306 km/h over < 120s).
        if pings and lat is not None and lon is not None and pings[-1]["lat"] is not None:
            dt = float(r["ts"]) - pings[-1]["ts"]
            if 0 < dt < 120.0:
                dist = haversine_m(pings[-1]["lat"], pings[-1]["lon"], lat, lon)
                if dist / dt > 85.0 and (acc is None or acc > 30.0):
                    continue

        pings.append({
            "ts": float(r["ts"]),
            "lat": lat,
            "lon": lon,
            "acc": acc if acc is not None else 35.0,
            "speed": float(r["speed_mps"]) if r["speed_mps"] is not None else None,
            "bssid": bssid,
            "ssid": ssid,
            "region": region,
            "activity": (r["activity_hint"] or "").strip(),
            "provider": (r["provider"] or "").strip(),
            "matched_place_id": matched["id"] if matched is not None else None,
        })

    if not pings:
        return []

    # Step 2: group consecutive pings into candidate stationary clusters.
    clusters: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = [pings[0]]

    def cluster_anchor(cl: list[dict[str, Any]]) -> tuple[float | None, float | None, str, int | None]:
        lats = [p["lat"] for p in cl if p["lat"] is not None]
        lons = [p["lon"] for p in cl if p["lon"] is not None]
        clat = sum(lats) / len(lats) if lats else None
        clon = sum(lons) / len(lons) if lons else None
        cbssid = _dominant_nonempty([p["bssid"] for p in cl])
        cplace = None
        pids = [p["matched_place_id"] for p in cl if p["matched_place_id"] is not None]
        if pids:
            cplace = max(set(pids), key=pids.count)
        return clat, clon, cbssid, cplace

    for p in pings[1:]:
        prev = cur[-1]
        dt = p["ts"] - prev["ts"]
        clat, clon, cbssid, cplace = cluster_anchor(cur)

        same_spot = False
        if dt <= max_stationary_bridge_sec:
            if cplace is not None and p["matched_place_id"] == cplace:
                same_spot = True
            elif cbssid and p["bssid"] and p["bssid"] == cbssid:
                same_spot = True
            elif clat is not None and clon is not None and p["lat"] is not None and p["lon"] is not None:
                d = haversine_m(clat, clon, p["lat"], p["lon"])
                tol = max(cluster_radius_m, min(110.0, max(p["acc"], 35.0) * 1.4))
                if d <= tol:
                    same_spot = True

        if same_spot:
            cur.append(p)
        else:
            clusters.append(cur)
            cur = [p]
    clusters.append(cur)

    # Step 3: classify each cluster as a venue stay or transit points, and merge adjacent same-venue stays.
    raw_items: list[dict[str, Any]] = []
    for cl in clusters:
        start_ts = cl[0]["ts"]
        end_ts = cl[-1]["ts"]
        dur = end_ts - start_ts
        clat, clon, cbssid, cplace = cluster_anchor(cl)
        cssid = _dominant_nonempty([p["ssid"] for p in cl])
        cregion = _dominant_nonempty([p["region"] for p in cl])

        # Known places (or laptop Wi-Fi locks) require a shorter dwell threshold than brand-new GPS spots.
        req_dwell = 90.0 if (cplace is not None or any(p["provider"] == "laptop_wifi" for p in cl)) else min_dwell_sec
        is_venue = dur >= req_dwell

        if is_venue:
            pid, pname, vtype = _resolve_cluster_venue(
                conn, places, clat, clon, cbssid, cssid, cregion, allow_osm=allow_osm
            )
            raw_items.append({
                "kind": "venue",
                "start_ts": start_ts,
                "end_ts": end_ts,
                "place_id": pid,
                "place_name": pname,
                "venue_type": vtype,
                "lat": clat,
                "lon": clon,
                "wifi_ssid": cssid,
                "wifi_bssid": cbssid,
                "pings": cl,
            })
        else:
            raw_items.append({
                "kind": "move",
                "start_ts": start_ts,
                "end_ts": end_ts,
                "pings": cl,
            })

    # Merge consecutive 'move' blocks and collapse adjacent stays at the same venue or same Wi-Fi BSSID.
    collapsed: list[dict[str, Any]] = []
    for item in raw_items:
        if item["kind"] == "move" and collapsed and collapsed[-1]["kind"] == "move":
            collapsed[-1]["end_ts"] = item["end_ts"]
            collapsed[-1]["pings"].extend(item["pings"])
        elif (
            item["kind"] == "venue"
            and collapsed
            and collapsed[-1]["kind"] == "venue"
            and (
                collapsed[-1]["place_name"] == item["place_name"]
                or (collapsed[-1]["wifi_bssid"] and collapsed[-1]["wifi_bssid"] == item["wifi_bssid"])
            )
            and (item["start_ts"] - collapsed[-1]["end_ts"]) <= max_stationary_bridge_sec
        ):
            collapsed[-1]["end_ts"] = item["end_ts"]
            collapsed[-1]["pings"].extend(item["pings"])
            # Upgrade Wi-Fi-only label to resolved GPS/OSM place name when GPS arrives on the same BSSID.
            if collapsed[-1]["lat"] is None and item["lat"] is not None:
                collapsed[-1]["lat"] = item["lat"]
                collapsed[-1]["lon"] = item["lon"]
                collapsed[-1]["place_id"] = item["place_id"]
                collapsed[-1]["place_name"] = item["place_name"]
                collapsed[-1]["venue_type"] = item["venue_type"]
        else:
            collapsed.append(item)

    # Collapse venue A -> brief or zero-distance glitch move -> venue A into continuous venue A.
    cleaned: list[dict[str, Any]] = []
    i = 0
    while i < len(collapsed):
        if (
            i + 2 < len(collapsed)
            and collapsed[i]["kind"] == "venue"
            and collapsed[i + 1]["kind"] == "move"
            and collapsed[i + 2]["kind"] == "venue"
            and (
                collapsed[i]["place_name"] == collapsed[i + 2]["place_name"]
                or (collapsed[i]["wifi_bssid"] and collapsed[i]["wifi_bssid"] == collapsed[i + 2]["wifi_bssid"])
            )
        ):
            mv = collapsed[i + 1]
            mv_dur = collapsed[i + 2]["start_ts"] - collapsed[i]["end_ts"]
            vlat = collapsed[i]["lat"] if collapsed[i]["lat"] is not None else collapsed[i + 2]["lat"]
            vlon = collapsed[i]["lon"] if collapsed[i]["lon"] is not None else collapsed[i + 2]["lon"]
            max_excursion = 0.0
            if vlat is not None and vlon is not None:
                for mp in mv["pings"]:
                    if mp["lat"] is not None and mp["lon"] is not None:
                        max_excursion = max(max_excursion, haversine_m(vlat, vlon, mp["lat"], mp["lon"]))
            if (mv_dur < 180.0 and max_excursion < 150.0) or max_excursion < 80.0:
                merged = dict(collapsed[i])
                merged["end_ts"] = collapsed[i + 2]["end_ts"]
                merged["pings"] = list(collapsed[i]["pings"]) + list(mv["pings"]) + list(collapsed[i + 2]["pings"])
                if merged["lat"] is None and collapsed[i + 2]["lat"] is not None:
                    merged["lat"] = collapsed[i + 2]["lat"]
                    merged["lon"] = collapsed[i + 2]["lon"]
                    merged["place_id"] = collapsed[i + 2]["place_id"]
                    merged["place_name"] = collapsed[i + 2]["place_name"]
                    merged["venue_type"] = collapsed[i + 2]["venue_type"]
                collapsed[i + 2] = merged
                i += 2
                continue
        cleaned.append(collapsed[i])
        i += 1

    # Also synthesize a commute segment if venue A transitions directly to a different venue B (>120m apart)
    # with no intermediate 'move' cluster (e.g. sparse pings during a short commute).
    final_items: list[dict[str, Any]] = []
    for idx, item in enumerate(cleaned):
        if (
            final_items
            and final_items[-1]["kind"] == "venue"
            and item["kind"] == "venue"
            and final_items[-1]["place_name"] != item["place_name"]
        ):
            prev_v = final_items[-1]
            gap_sec = item["start_ts"] - prev_v["end_ts"]
            dist = 0.0
            if prev_v["lat"] is not None and item["lat"] is not None:
                dist = haversine_m(prev_v["lat"], prev_v["lon"], item["lat"], item["lon"])
            if dist >= 120.0 and 30.0 <= gap_sec <= 4 * 3600.0:
                final_items.append({
                    "kind": "move",
                    "start_ts": prev_v["end_ts"],
                    "end_ts": item["start_ts"],
                    "pings": [prev_v["pings"][-1], item["pings"][0]],
                })
        final_items.append(item)

    # Step 4: materialize segment dicts with commute stats.
    now = time.time()
    segments: list[dict[str, Any]] = []
    for idx, item in enumerate(final_items):
        if item["kind"] == "venue":
            st = item["start_ts"]
            en = max(item["end_ts"], st + 60.0)
            seg = {
                "seg_uid": _seg_uid("venue", st, en, item["place_name"]),
                "kind": "venue",
                "start_ts": st,
                "end_ts": en,
                "duration_sec": round(en - st, 1),
                "place_id": item["place_id"],
                "place_name": item["place_name"],
                "venue_type": item["venue_type"],
                "lat": item["lat"],
                "lon": item["lon"],
                "wifi_ssid": item["wifi_ssid"],
                "wifi_bssid": item["wifi_bssid"],
                "origin_place": "",
                "dest_place": "",
                "distance_m": 0.0,
                "avg_speed_mps": 0.0,
                "max_speed_mps": 0.0,
                "commute_mode": "",
                "ping_count": len(item["pings"]),
                "updated_at": now,
            }
            segments.append(seg)
        else:
            prev_v = final_items[idx - 1] if idx > 0 and final_items[idx - 1]["kind"] == "venue" else None
            next_v = final_items[idx + 1] if idx + 1 < len(final_items) and final_items[idx + 1]["kind"] == "venue" else None
            st = prev_v["end_ts"] if prev_v is not None else item["start_ts"]
            en = next_v["start_ts"] if next_v is not None else item["end_ts"]
            dur = max(0.0, en - st)

            # Build full ping sequence including boundary anchor pings from prev/next venues.
            seq: list[dict[str, Any]] = []
            if prev_v is not None and prev_v["pings"]:
                seq.append(prev_v["pings"][-1])
            seq.extend(item["pings"])
            if next_v is not None and next_v["pings"]:
                seq.append(next_v["pings"][0])

            dist_m = 0.0
            max_spd = 0.0
            for a, b in zip(seq, seq[1:]):
                if a["lat"] is not None and b["lat"] is not None:
                    step = haversine_m(a["lat"], a["lon"], b["lat"], b["lon"])
                    dt = max(1.0, b["ts"] - a["ts"])
                    if step >= 15.0:  # ignore GPS micro-jitter
                        dist_m += step
                        spd = step / dt
                        if spd <= 60.0:
                            max_spd = max(max_spd, spd)
                if b["speed"] is not None and 0 < b["speed"] <= 60.0:
                    max_spd = max(max_spd, b["speed"])

            # Skip stationary/zero-distance noise moves (<120m and either short or same-venue).
            if dist_m < 120.0 and (dur < 120.0 or (prev_v is not None and next_v is not None and prev_v["place_name"] == next_v["place_name"])):
                continue

            avg_spd = dist_m / dur if dur > 0 else 0.0
            mode = _classify_commute_mode(dist_m, avg_spd, max_spd, [p["activity"] for p in seq])
            origin = prev_v["place_name"] if prev_v is not None else ""
            dest = next_v["place_name"] if next_v is not None else ""
            if origin and dest:
                label = f"Commute: {origin} -> {dest}"
            elif origin:
                label = f"Commute from {origin}"
            elif dest:
                label = f"Commute to {dest}"
            else:
                label = "Commute"

            mid_pings = [p for p in seq if p["lat"] is not None]
            mlat = mid_pings[len(mid_pings) // 2]["lat"] if mid_pings else None
            mlon = mid_pings[len(mid_pings) // 2]["lon"] if mid_pings else None

            seg = {
                "seg_uid": _seg_uid("commute", st, en, label),
                "kind": "commute",
                "start_ts": st,
                "end_ts": en,
                "duration_sec": round(dur, 1),
                "place_id": None,
                "place_name": label,
                "venue_type": "commute",
                "lat": mlat,
                "lon": mlon,
                "wifi_ssid": "",
                "wifi_bssid": "",
                "origin_place": origin,
                "dest_place": dest,
                "distance_m": round(dist_m, 1),
                "avg_speed_mps": round(avg_spd, 2),
                "max_speed_mps": round(max_spd, 2),
                "commute_mode": mode,
                "ping_count": len(item["pings"]),
                "updated_at": now,
            }
            segments.append(seg)

    # Persist into location_segments, replacing segments inside the recomputed range.
    min_ts = pings[0]["ts"]
    max_ts = pings[-1]["ts"] + 60.0
    conn.execute("DELETE FROM location_segments WHERE end_ts >= ? AND start_ts <= ?", (min_ts, max_ts))
    for seg in segments:
        conn.execute(
            """
            INSERT INTO location_segments (
                seg_uid, kind, start_ts, end_ts, duration_sec,
                place_id, place_name, venue_type, lat, lon,
                wifi_ssid, wifi_bssid, origin_place, dest_place,
                distance_m, avg_speed_mps, max_speed_mps, commute_mode,
                ping_count, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(seg_uid) DO UPDATE SET
                end_ts=excluded.end_ts,
                duration_sec=excluded.duration_sec,
                place_id=excluded.place_id,
                place_name=excluded.place_name,
                venue_type=excluded.venue_type,
                origin_place=excluded.origin_place,
                dest_place=excluded.dest_place,
                distance_m=excluded.distance_m,
                avg_speed_mps=excluded.avg_speed_mps,
                max_speed_mps=excluded.max_speed_mps,
                commute_mode=excluded.commute_mode,
                ping_count=excluded.ping_count,
                updated_at=excluded.updated_at
            """,
            (
                seg["seg_uid"], seg["kind"], seg["start_ts"], seg["end_ts"], seg["duration_sec"],
                seg["place_id"], seg["place_name"], seg["venue_type"], seg["lat"], seg["lon"],
                seg["wifi_ssid"], seg["wifi_bssid"], seg["origin_place"], seg["dest_place"],
                seg["distance_m"], seg["avg_speed_mps"], seg["max_speed_mps"], seg["commute_mode"],
                seg["ping_count"], seg["updated_at"],
            ),
        )
    conn.commit()
    return segments
