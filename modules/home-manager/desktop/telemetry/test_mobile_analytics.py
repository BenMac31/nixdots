#!/usr/bin/env python3
"""Unit tests for mobile_sync, mobile_analytics, and telem/MCP integration."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(BASE_DIR / "hub"))

import mobile_analytics
import mobile_sync
import server as hub_server


class TestMobileAnalyticsEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.hub_db = Path(self.tmp.name) / "hub.sqlite"
        self.cache_db = Path(self.tmp.name) / "mobile_cache.sqlite"
        self.token_file = Path(self.tmp.name) / "token"
        self.token = "e2e-test-token"
        self.token_file.write_text(self.token, encoding="utf-8")

        self.store = hub_server.TelemHubStore(self.hub_db, allow_osm=False)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), hub_server.make_handler(self.store, self.token, None))
        self.port = self.httpd.server_address[1]
        self.hub_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.store.close()
        self.tmp.cleanup()

    def test_sync_and_venue_productivity_join(self):
        client = mobile_sync.HubClient(self.hub_url, self.token)
        client.upsert_place({
            "name": "Home",
            "venue_type": "home",
            "lat": 37.7749,
            "lon": -122.4194,
            "radius_m": 80,
            "wifi_bssids": ["11:22:33:44:55:01"],
        })
        client.upsert_place({
            "name": "Ritual Coffee",
            "venue_type": "cafe",
            "lat": 37.7564,
            "lon": -122.4214,
            "radius_m": 60,
            "wifi_bssids": ["11:22:33:44:55:02"],
        })

        t0 = time.time() - 10800  # 3 hours ago
        # 1h at Home, 20m commute to Ritual (~2.1km south), 1h at Ritual Coffee.
        self.store.ingest_mobile_batch({
            "device_id": "pixel7",
            "profile": "personal",
            "location_pings": [
                {"ts": t0, "lat": 37.7749, "lon": -122.4194, "accuracy_m": 15, "wifi_bssid": "11:22:33:44:55:01"},
                {"ts": t0 + 1800, "lat": 37.77492, "lon": -122.41938, "accuracy_m": 15, "wifi_bssid": "11:22:33:44:55:01"},
                {"ts": t0 + 3600, "lat": 37.7749, "lon": -122.4194, "accuracy_m": 15, "wifi_bssid": "11:22:33:44:55:01"},
                {"ts": t0 + 4000, "lat": 37.7685, "lon": -122.4201, "accuracy_m": 15, "speed_mps": 4.2},
                {"ts": t0 + 4400, "lat": 37.7620, "lon": -122.4208, "accuracy_m": 15, "speed_mps": 4.5},
                {"ts": t0 + 4800, "lat": 37.7564, "lon": -122.4214, "accuracy_m": 15, "wifi_bssid": "11:22:33:44:55:02"},
                {"ts": t0 + 6600, "lat": 37.75642, "lon": -122.42138, "accuracy_m": 15, "wifi_bssid": "11:22:33:44:55:02"},
                {"ts": t0 + 8400, "lat": 37.75639, "lon": -122.42141, "accuracy_m": 15, "wifi_bssid": "11:22:33:44:55:02"},
            ],
            "app_events": [
                {"start_ts": t0 + 300, "end_ts": t0 + 900, "package_name": "com.twitter.android", "app_label": "X"},
                {"start_ts": t0 + 4100, "end_ts": t0 + 4300, "package_name": "com.spotify.music", "app_label": "Spotify"},
                {"start_ts": t0 + 4150, "end_ts": t0 + 4150, "package_name": "android.screen", "event_type": "unlock"},
            ],
        })
        self.store.ingest_mobile_batch({
            "device_id": "pixel7",
            "profile": "work",
            "app_events": [
                {"start_ts": t0 + 5000, "end_ts": t0 + 5600, "package_name": "com.slack", "app_label": "Slack"},
                {"start_ts": t0 + 5000, "end_ts": t0 + 5000, "package_name": "android.screen", "event_type": "unlock"},
            ],
        })

        # Sync into local mobile_cache.sqlite.
        res = mobile_sync.sync_from_hub(
            db_path=self.cache_db,
            hub_url=self.hub_url,
            token_file=self.token_file,
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["apps_synced"], 5)
        self.assertEqual(res["segments_synced"], 3)

        start = datetime.fromtimestamp(t0 - 60, tz=timezone.utc)
        end = datetime.fromtimestamp(t0 + 9000, tz=timezone.utc)
        cat_cfg = {
            "productive_categories": ["agent-orchestration", "deep-work", "research", "writing"],
            "drift_categories": ["drift", "gaming", "off-task"],
            "rules": [],
        }

        # Check mobile summary splits personal vs work cleanly.
        mob = mobile_analytics.compute_mobile_summary(start, end, "test", cat_cfg, db_path=self.cache_db)
        self.assertTrue(mob["available"])
        self.assertAlmostEqual(mob["by_profile"]["work"]["screen_minutes"], 10.0, places=1)
        self.assertAlmostEqual(mob["by_profile"]["personal"]["screen_minutes"], 13.3, places=1)
        self.assertEqual(mob["by_profile"]["work"]["unlocks"], 1)
        self.assertEqual(mob["by_profile"]["personal"]["unlocks"], 1)

        # Synthetic desktop + T3 activity: Home = 50% drift, Ritual Coffee = 90% deep-work.
        desktop_raw = {
            "segments": [
                {"s": t0 + 600, "e": t0 + 1800, "cat": "deep-work", "app": "kitty"},
                {"s": t0 + 1800, "e": t0 + 3000, "cat": "drift", "app": "firefox"},
                {"s": t0 + 5000, "e": t0 + 8000, "cat": "deep-work", "app": "t3code"},
            ],
            "input_events": [
                (t0 + 5000, t0 + 8000, {"presses": 1500}),
            ],
        }
        t3 = {
            "available": True,
            "_internal": {
                "human_msgs": [
                    (t0 + 1000, "th1", 50, "desktop"),
                    (t0 + 4200, "th2", 40, "mobile"),
                    (t0 + 5500, "th3", 60, "desktop"),
                    (t0 + 6000, "th3", 60, "desktop"),
                ]
            },
        }
        ven = mobile_analytics.compute_venue_analytics(start, end, "test", desktop_raw, t3, cat_cfg, db_path=self.cache_db)
        self.assertTrue(ven["available"])
        by_name = {v["place_name"]: v for v in ven["venues"]}
        self.assertIn("Home", by_name)
        self.assertIn("Ritual Coffee", by_name)
        self.assertAlmostEqual(by_name["Home"]["productive_pct"], 50.0, places=1)
        self.assertAlmostEqual(by_name["Ritual Coffee"]["productive_pct"], 100.0, places=1)
        self.assertEqual(by_name["Ritual Coffee"]["t3_prompts"], 2)
        self.assertAlmostEqual(by_name["Ritual Coffee"]["attributed_commute_minutes"], 20.0, places=1)
        # 50m productive / (50m desk + 20m commute) = 71.4% net yield
        self.assertAlmostEqual(by_name["Ritual Coffee"]["net_productive_yield_pct"], 71.4, places=1)
        self.assertEqual(ven["commute_summary"]["total_trips"], 1)
        self.assertEqual(ven["commute_summary"]["trips"][0]["mode"], "bike")

        # Gap during commute should be annotated with commute + mobile context.
        loc_segs = mobile_sync.load_location_segments(t0, t0 + 9000, db_path=self.cache_db)
        mob_evs = mobile_sync.load_mobile_app_events(t0, t0 + 9000, db_path=self.cache_db)
        gap_ann = mobile_analytics.annotate_gap(t0 + 3600, t0 + 4800, loc_segs, mob_evs)
        self.assertTrue(gap_ann["has_commute"])
        self.assertGreater(gap_ann["mobile_personal_minutes"], 3.0)


if __name__ == "__main__":
    unittest.main()
