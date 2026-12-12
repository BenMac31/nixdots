#!/usr/bin/env python3
"""Unit and integration tests for telem-hub venues & HTTP server."""

from __future__ import annotations

import hashlib
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import server
import venues


class TestVenuesAndServer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "telem.sqlite"
        self.store = server.TelemHubStore(self.db_path, allow_osm=False)
        self.token = "test-secret-token-123"
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(self.store, self.token))
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.store.close()
        self.tmp.cleanup()

    def _req(self, method: str, path: str, body: dict | None = None, headers: dict | None = None):
        url = f"http://127.0.0.1:{self.port}{path}"
        hdrs = {"Authorization": f"Bearer {self.token}"}
        if headers:
            hdrs.update(headers)
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_wake_challenge(self):
        path = "/api/v1/wake-guard/challenge"
        with self.assertRaises(urllib.error.HTTPError) as err:
            self._req("GET", path, headers={"Authorization": ""})
        self.assertEqual(err.exception.code, 401)
        self.assertEqual(self._req("GET", path), (200, {"sha256": None}))
        self.store.update_wake_guard_config({"wake_qr_code": "laptop", "require_qr_challenge": True})
        self.assertEqual(self._req("GET", path), (200, {"sha256": hashlib.sha256(b"laptop").hexdigest()}))
        self.store.update_wake_guard_config({"require_qr_challenge": False})
        self.assertEqual(self._req("GET", path), (200, {"sha256": None}))

    def test_auth_required(self):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/v1/health")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5.0)
        self.assertEqual(ctx.exception.code, 401)

    def test_dual_profile_ingest_and_venue_commute_segmentation(self):
        # Register Home and a Cafe.
        status, res = self._req("POST", "/api/v1/places", {
            "name": "Home",
            "venue_type": "home",
            "lat": 37.7749,
            "lon": -122.4194,
            "radius_m": 80,
            "wifi_bssids": ["aa:bb:cc:dd:ee:01"],
        })
        self.assertEqual(status, 200)

        status, res = self._req("POST", "/api/v1/places", {
            "name": "Sightglass Coffee",
            "venue_type": "cafe",
            "lat": 37.7769,
            "lon": -122.4086,
            "radius_m": 60,
            "wifi_bssids": ["aa:bb:cc:dd:ee:02"],
        })
        self.assertEqual(status, 200)

        t0 = time.time() - 7200  # 2 hours ago
        # Personal profile batch: Home dwell (30m), commute to Sightglass (15m), Sightglass dwell (45m).
        loc_pings = [
            # Home 0..30m
            {"ts": t0, "lat": 37.7749, "lon": -122.4194, "accuracy_m": 15, "wifi_bssid": "aa:bb:cc:dd:ee:01"},
            {"ts": t0 + 900, "lat": 37.77495, "lon": -122.41942, "accuracy_m": 18, "wifi_bssid": "aa:bb:cc:dd:ee:01"},
            {"ts": t0 + 1800, "lat": 37.77491, "lon": -122.41939, "accuracy_m": 15, "wifi_bssid": "aa:bb:cc:dd:ee:01"},
            # Commute 30..45m (~1km east at walking/biking speed)
            {"ts": t0 + 2100, "lat": 37.7755, "lon": -122.4160, "accuracy_m": 15, "speed_mps": 1.6},
            {"ts": t0 + 2400, "lat": 37.7762, "lon": -122.4120, "accuracy_m": 15, "speed_mps": 1.7},
            # Sightglass 45..90m
            {"ts": t0 + 2700, "lat": 37.7769, "lon": -122.4086, "accuracy_m": 20, "wifi_bssid": "aa:bb:cc:dd:ee:02"},
            {"ts": t0 + 4000, "lat": 37.77695, "lon": -122.40855, "accuracy_m": 25, "wifi_bssid": "aa:bb:cc:dd:ee:02"},
            {"ts": t0 + 5400, "lat": 37.77688, "lon": -122.40862, "accuracy_m": 20, "wifi_bssid": "aa:bb:cc:dd:ee:02"},
        ]
        personal_apps = [
            {"start_ts": t0 + 100, "end_ts": t0 + 400, "package_name": "com.twitter.android", "app_label": "X"},
            {"start_ts": t0 + 3000, "end_ts": t0 + 3400, "package_name": "com.spotify.music", "app_label": "Spotify"},
        ]
        status, r1 = self._req("POST", "/api/v1/mobile/batch", {
            "device_id": "pixel7",
            "profile": "personal",
            "app_events": personal_apps,
            "location_pings": loc_pings,
        })
        self.assertEqual(status, 200)
        self.assertEqual(r1["apps_inserted"], 2)
        self.assertEqual(r1["locs_inserted"], len(loc_pings))

        # Work profile batch (usage only, no location).
        work_apps = [
            {"start_ts": t0 + 3500, "end_ts": t0 + 4100, "package_name": "com.Slack", "app_label": "Slack"},
        ]
        status, r2 = self._req("POST", "/api/v1/mobile/batch", {
            "device_id": "pixel7",
            "profile": "work",
            "app_events": work_apps,
        })
        self.assertEqual(status, 200)
        self.assertEqual(r2["apps_inserted"], 1)

        # Idempotent retry inserts 0 duplicates.
        status, r3 = self._req("POST", "/api/v1/mobile/batch", {
            "device_id": "pixel7",
            "profile": "work",
            "app_events": work_apps,
        })
        self.assertEqual(r3["apps_inserted"], 0)

        # Verify segments: Home -> Commute -> Sightglass Coffee.
        status, seg_res = self._req("GET", f"/api/v1/segments?start={t0 - 60}&end={t0 + 6000}")
        segs = seg_res["segments"]
        self.assertEqual(len(segs), 3, f"expected 3 segments, got {segs}")
        self.assertEqual(segs[0]["kind"], "venue")
        self.assertEqual(segs[0]["place_name"], "Home")
        self.assertEqual(segs[1]["kind"], "commute")
        self.assertEqual(segs[1]["origin_place"], "Home")
        self.assertEqual(segs[1]["dest_place"], "Sightglass Coffee")
        self.assertEqual(segs[1]["commute_mode"], "walk")
        self.assertGreater(segs[1]["distance_m"], 800.0)
        self.assertEqual(segs[2]["kind"], "venue")
        self.assertEqual(segs[2]["place_name"], "Sightglass Coffee")

        # Verify OwnTracks fallback endpoint works too.
        status, ot = self._req("POST", "/api/v1/owntracks", {
            "_type": "location",
            "lat": 37.7769,
            "lon": -122.4086,
            "acc": 12,
            "tst": int(t0 + 5500),
            "SSID": "Sightglass",
            "BSSID": "aa:bb:cc:dd:ee:02",
        })
        self.assertEqual(status, 200)

        # Verify sync cursor endpoint returns both profiles and segments.
        status, sync_res = self._req("GET", "/api/v1/sync?since_app_id=0&since_seg_updated=0")
        self.assertEqual(status, 200)
        profiles = {a["profile"] for a in sync_res["app_events"]}
        self.assertEqual(profiles, {"personal", "work"})
        self.assertEqual(len(sync_res["location_segments"]), 3)

    def test_ingest_only_listener_blocks_reads(self):
        ingest_httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(self.store, self.token, ingest_only=True))
        iport = ingest_httpd.server_address[1]
        t = threading.Thread(target=ingest_httpd.serve_forever, daemon=True)
        t.start()
        try:
            hdrs = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
            # Minimal health returns only ok/version/mode (zero PII/venues).
            req = urllib.request.Request(f"http://127.0.0.1:{iport}/api/v1/health", headers=hdrs)
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(body.get("mode"), "ingest-only")
                self.assertNotIn("current_segment", body)
                self.assertNotIn("mobile_profiles", body)

            # Read endpoints return 404 on ingest-only listener.
            for blocked in ("/api/v1/sync", "/api/v1/segments", "/api/v1/places"):
                req = urllib.request.Request(f"http://127.0.0.1:{iport}{blocked}", headers=hdrs)
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req, timeout=5.0)
                self.assertEqual(ctx.exception.code, 404)

            # POST /api/v1/mobile/batch works.
            payload = json.dumps({"device_id": "pixel7", "profile": "personal", "app_events": []}).encode("utf-8")
            req = urllib.request.Request(f"http://127.0.0.1:{iport}/api/v1/mobile/batch", data=payload, headers=hdrs, method="POST")
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                self.assertEqual(resp.status, 200)
        finally:
            ingest_httpd.shutdown()
            ingest_httpd.server_close()


if __name__ == "__main__":
    unittest.main()
