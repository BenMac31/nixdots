#!/usr/bin/env python3
"""Unit tests for meds_pk pharmacokinetic curves, confound controls, and tolerance detection."""

from datetime import datetime, timedelta
import unittest
from zoneinfo import ZoneInfo

import meds_pk as mp

PT = ZoneInfo("America/Los_Angeles")


def _build_synthetic_multiweek(
    peak_sw_by_week: list[float],
    sleep_by_week: list[float],
    trough_sw: float = 100.0,
) -> tuple[dict[int, dict], list[mp.DoseEvent], dict[str, dict]]:
    """Create 4 weeks x 3 days/week = 12 observable doses on a clean 1-min grid."""
    mins: dict[int, dict] = {}
    doses: list[mp.DoseEvent] = []
    day_ctx: dict[str, dict] = {}
    base_day = datetime(2026, 11, 2, 10, 0, tzinfo=PT)  # Monday

    for wk_idx, (pk_sw, slp) in enumerate(zip(peak_sw_by_week, sleep_by_week)):
        for d_off in (0, 2, 4):  # Mon, Wed, Fri
            dose_dt = base_day + timedelta(weeks=wk_idx, days=d_off)
            dk = dose_dt.strftime("%Y-%m-%d")
            day_ctx[dk] = {"wake_ts": (dose_dt - timedelta(hours=1)).timestamp(), "sleep_hours": slp, "caffeine": [], "meals": [], "side_effects": []}
            doses.append(mp.DoseEvent(
                ts=dose_dt.timestamp(),
                logged_ts=dose_dt.timestamp(),
                day_key=dk,
                drug="adderall-ir",
                formulation="ir",
                dose_mg=10.0,
                note="adderall-ir 10mg",
                confounds=[],
            ))
            # Populate -60m to +260m relative to dose
            for off_m in range(-60, 260):
                m_ts = int((dose_dt + timedelta(minutes=off_m)).timestamp() // 60) * 60
                if 20 <= off_m <= 150:
                    rate = pk_sw
                else:
                    rate = trough_sw
                sw_per_min = rate / 60.0
                mins[m_ts] = {
                    "day_key": dk,
                    "active_s": 60.0,
                    "sw": sw_per_min,
                    "imp": sw_per_min * 0.25,
                    "fg_blocked": 0,
                    "keys": 60,
                    "clicks": 20,
                    "cad_s": 60.0,
                    "streaks": [max(3.0, 3600.0 / max(rate, 10.0))],
                    "apps": {"librewolf": 60.0},
                }
    return mins, doses, day_ctx


class MedsPkTests(unittest.TestCase):
    def test_parse_at_timestamp(self) -> None:
        ref = datetime(2026, 12, 7, 10, 30, tzinfo=PT)
        dt1 = mp.parse_at_timestamp("9:15am", ref)
        self.assertEqual((dt1.hour, dt1.minute), (9, 15))
        dt2 = mp.parse_at_timestamp("20m ago", ref)
        self.assertEqual((dt2.hour, dt2.minute), (10, 10))
        dt3 = mp.parse_at_timestamp("2026-12-05 14:00", ref)
        self.assertEqual((dt3.year, dt3.month, dt3.day, dt3.hour), (2026, 12, 5, 14))

    def test_parse_dose_marker_embedded_time_and_confounds(self) -> None:
        logged = datetime(2026, 12, 6, 10, 33, tzinfo=PT)
        ev = mp.parse_dose_marker(logged, "10mg Addy at 9:30 AM PT with yuzu tonic and espresso")
        self.assertEqual(ev.drug, "adderall-ir")
        self.assertEqual(ev.formulation, "ir")
        self.assertEqual(ev.dose_mg, 10.0)
        self.assertEqual(datetime.fromtimestamp(ev.ts, tz=PT).hour, 9)
        self.assertEqual(datetime.fromtimestamp(ev.ts, tz=PT).minute, 30)
        self.assertIn("acidic", ev.confounds)
        self.assertIn("caffeine", ev.confounds)

        ev_vyv = mp.parse_dose_marker(logged, "vyvanse 30mg")
        self.assertEqual(ev_vyv.drug, "vyvanse")
        self.assertEqual(ev_vyv.formulation, "vyvanse")
        self.assertEqual(ev_vyv.dose_mg, 30.0)

    def test_tolerance_distinguishes_stable_vs_drift_vs_sleep_debt(self) -> None:
        # 1. Stable efficacy across 4 weeks -> no_tolerance_detected
        m1, d1, c1 = _build_synthetic_multiweek([55.0, 56.0, 54.0, 55.0], [7.5, 7.6, 7.4, 7.5])
        r1 = mp.compute_meds_report(m1, d1, c1, n_perm=100)
        self.assertTrue(r1["arms"]["adderall-ir"]["tolerance"]["verdict"].startswith("no_tolerance_detected"))

        # 2. Shrinking efficacy on stable sleep -> possible_tolerance_drift
        m2, d2, c2 = _build_synthetic_multiweek([50.0, 65.0, 80.0, 95.0], [7.5, 7.5, 7.5, 7.5])
        r2 = mp.compute_meds_report(m2, d2, c2, n_perm=100)
        self.assertTrue(r2["arms"]["adderall-ir"]["tolerance"]["verdict"].startswith("possible_tolerance_drift"))

        # 3. Shrinking efficacy alongside dropping sleep -> confounded_by_sleep_debt
        m3, d3, c3 = _build_synthetic_multiweek([50.0, 65.0, 80.0, 95.0], [8.0, 7.0, 6.0, 5.0])
        r3 = mp.compute_meds_report(m3, d3, c3, n_perm=100)
        self.assertTrue(r3["arms"]["adderall-ir"]["tolerance"]["verdict"].startswith("confounded_by_sleep_debt"))

    def test_focus_guard_blocked_switches_fold_into_attempted(self) -> None:
        m, d, c = _build_synthetic_multiweek([40.0], [7.5], trough_sw=100.0)
        # Add 1 blocked switch per minute during peak -> adds +60/hr to attempted switches!
        for k, v in m.items():
            if v["sw"] < 1.0:
                v["fg_blocked"] = 1
        rep = mp.compute_meds_report(m, d, c, n_perm=0)
        arm = rep["arms"]["adderall-ir"]
        self.assertAlmostEqual(arm["summary"]["peak_attempted_sw_hr"], 100.0, delta=2.0)
        html = mp.render_meds_html(rep)
        self.assertIn("<svg", html)
        self.assertIn("adderall-ir", html)


if __name__ == "__main__":
    unittest.main()
