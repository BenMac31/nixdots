#!/usr/bin/env python3
"""Pharmacokinetics, signal-vs-noise validation, and longitudinal tolerance analysis.

Correlates ActivityWatch window/cadence telemetry and `focus-guard` blocked-switch
events with timestamped `meds`, `wake`, `sleep`, `caffeine`, `meal`, and `side-effect`
markers. Designed to produce objective, confound-controlled N-of-1 data for
psychiatrist medication trials and long-term tolerance monitoring.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import random
import re
import sqlite3
import statistics
from zoneinfo import ZoneInfo

PT_TZ = ZoneInfo("America/Los_Angeles")

IMPULSE_APPS = {
    "signal",
    "proton-mail",
    "proton mail",
    "com.slack.slack",
    "slack",
    "discord",
    "vesktop",
    "steam",
    "org.prismlauncher.prismlauncher",
    "prismlauncher",
    "sober",
    "org.vinegarhq.sober",
}

IMPULSE_TITLES = (
    "/ x",
    "x.com",
    "amazon.com",
    "youtube",
    "yt.chocolatemoo",
    "reddit",
    "brave search",
    "wide putin",
    "twitch",
)

# Expected peak onset/plateau windows (minutes post-dose) by formulation class.
FORMULATION_WINDOWS = {
    "ir": (20.0, 150.0, 160.0, 270.0),       # (pk_lo, pk_hi, tr_lo, tr_hi)
    "xr": (45.0, 360.0, 420.0, 660.0),
    "vyvanse": (60.0, 480.0, 540.0, 780.0),
    "methylphenidate-ir": (20.0, 150.0, 160.0, 270.0),
    "methylphenidate-xr": (45.0, 360.0, 420.0, 660.0),
    "non-stimulant": (0.0, 720.0, 720.0, 1440.0),
}

DRUG_ALIASES = [
    (re.compile(r"\b(vyvanse|lisdexamfetamine)\b", re.I), "vyvanse", "vyvanse"),
    (re.compile(r"\b(adderall[\s_-]*xr|addy[\s_-]*xr|mixed[\s_-]*amp[\s_-]*xr)\b", re.I), "adderall-xr", "xr"),
    (re.compile(r"\b(mydayis)\b", re.I), "mydayis", "xr"),
    (re.compile(r"\b(concerta|focalin[\s_-]*xr|ritalin[\s_-]*la|methylphenidate[\s_-]*xr)\b", re.I), "methylphenidate-xr", "methylphenidate-xr"),
    (re.compile(r"\b(ritalin|focalin|methylphenidate)\b", re.I), "methylphenidate-ir", "methylphenidate-ir"),
    (re.compile(r"\b(strattera|atomoxetine|qelbree|guanfacine|intuniv|wellbutrin|bupropion)\b", re.I), "non-stimulant", "non-stimulant"),
    (re.compile(r"\b(adderall[\s_-]*ir|adderall|addy|boost)\b", re.I), "adderall-ir", "ir"),
]

MG_RE = re.compile(r"(\d+(?:\.\d+)?)\s*mg\b", re.I)
EMBEDDED_TIME_RE = re.compile(r"(?:at|@|~)\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", re.I)
SLEEP_HOURS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*h(?:r|rs|our|ours)?\b", re.I)


@dataclass
class DoseEvent:
    ts: float                 # effective intake UNIX timestamp (seconds)
    logged_ts: float          # marker creation timestamp
    day_key: str              # YYYY-MM-DD (5 AM waking day, PT)
    drug: str                 # normalized drug e.g. adderall-ir, vyvanse
    formulation: str          # ir, xr, vyvanse, ...
    dose_mg: float | None
    note: str
    confounds: list[str]      # e.g. ["acidic", "caffeine"]


def waking_day_key(dt: datetime, day_start_hour: int = 5) -> str:
    local = dt.astimezone(PT_TZ)
    if local.hour < day_start_hour:
        local = local - timedelta(days=1)
    return local.strftime("%Y-%m-%d")


def parse_at_timestamp(raw: str, ref_dt: datetime | None = None) -> datetime:
    """Parse human-friendly --at timestamps in Pacific Time."""
    base = (ref_dt or datetime.now(PT_TZ)).astimezone(PT_TZ)
    s = raw.strip()
    # Relative: "20m ago", "1.5h ago"
    m_rel = re.match(r"^(\d+(?:\.\d+)?)\s*(m|min|mins|h|hr|hrs)\s+ago$", s, re.I)
    if m_rel:
        val = float(m_rel.group(1))
        unit = m_rel.group(2).lower()
        delta = timedelta(minutes=val) if unit.startswith("m") else timedelta(hours=val)
        return base - delta

    # ISO timestamp
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=PT_TZ)
        return dt.astimezone(PT_TZ)
    except ValueError:
        pass

    # YYYY-MM-DD HH:MM [AM/PM]
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %I:%M %p", "%Y-%m-%d %I:%M%p", "%Y-%m-%d %I %p", "%Y-%m-%d %I%p"):
        try:
            return datetime.strptime(s.upper(), fmt).replace(tzinfo=PT_TZ)
        except ValueError:
            continue

    # Time only on reference day: "9:30 AM", "9:30am", "13:40", "9am"
    m_tm = re.match(r"^(\d{1,2})(?::(\d{2}))?\s*(am|pm)?$", s, re.I)
    if m_tm:
        hh = int(m_tm.group(1))
        mm = int(m_tm.group(2) or 0)
        ampm = (m_tm.group(3) or "").lower()
        if ampm == "pm" and hh != 12:
            hh += 12
        elif ampm == "am" and hh == 12:
            hh = 0
        cand = base.replace(hour=hh, minute=mm, second=0, microsecond=0)
        # If logging after midnight for an evening time (e.g. at 00:30 logging "10:00 PM"), shift back 1 day.
        if cand > base + timedelta(hours=2):
            cand -= timedelta(days=1)
        return cand

    raise ValueError(f"Unrecognized --at timestamp: {raw!r} (try '9:30am', '13:40', '20m ago', or 'YYYY-MM-DD HH:MM')")


def parse_dose_marker(logged_dt: datetime, note: str) -> DoseEvent:
    """Extract normalized drug, formulation, dose_mg, confounds, and true intake time."""
    local_logged = logged_dt.astimezone(PT_TZ)
    drug = "adderall-ir"
    formulation = "ir"
    for pat, d_name, form in DRUG_ALIASES:
        if pat.search(note):
            drug = d_name
            formulation = form
            break

    m_mg = MG_RE.search(note)
    dose_mg = float(m_mg.group(1)) if m_mg else None

    # Honor explicit embedded time (e.g. "10mg Addy at 9:30 AM PT", "Boost ~1:40 PM")
    effective_dt = local_logged
    m_tm = EMBEDDED_TIME_RE.search(note)
    if m_tm:
        hh = int(m_tm.group(1))
        mm = int(m_tm.group(2) or 0)
        ampm = (m_tm.group(3) or "").lower()
        if ampm == "pm" and hh != 12:
            hh += 12
        elif ampm == "am" and hh == 12:
            hh = 0
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            cand = local_logged.replace(hour=hh, minute=mm, second=0, microsecond=0)
            # Only accept if within +/- 6 hours of logged timestamp
            if abs((cand - local_logged).total_seconds()) <= 6 * 3600:
                effective_dt = cand

    low = note.lower()
    confounds = []
    if any(k in low for k in ("yuzu", "citrus", "orange", "lemon", "acidic", "vitamin c", "pomegranate", "soda")):
        confounds.append("acidic")
    if any(k in low for k in ("espresso", "coffee", "matcha", "caffeine", "energy drink")):
        confounds.append("caffeine")
    if any(k in low for k in ("slept", "back to bed", "nap")):
        confounds.append("slept_after")

    return DoseEvent(
        ts=effective_dt.timestamp(),
        logged_ts=local_logged.timestamp(),
        day_key=waking_day_key(effective_dt),
        drug=drug,
        formulation=formulation,
        dose_mg=dose_mg,
        note=note,
        confounds=confounds,
    )


def _load_focus_guard_blocks(events_path: Path, start_ts: float, end_ts: float) -> dict[int, int]:
    """Return minute_epoch -> count of blocked_switch events from focus-guard."""
    counts: dict[int, int] = defaultdict(int)
    if not events_path.exists():
        return counts
    try:
        with events_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if rec.get("kind") != "blocked_switch":
                    continue
                ts_raw = rec.get("ts")
                if not ts_raw:
                    continue
                try:
                    ts = datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00")).timestamp()
                except ValueError:
                    continue
                if start_ts <= ts < end_ts:
                    counts[int(ts // 60) * 60] += 1
    except Exception:
        pass
    return counts


def load_telemetry_window(
    aw_db: Path,
    start_dt: datetime,
    end_dt: datetime,
    *,
    focus_guard_events: Path | None = None,
    min_evdev_per_min: int = 12,
) -> tuple[dict[int, dict], list[DoseEvent], dict[str, dict]]:
    """Load 1-minute active telemetry grid, dose events, and per-day context (sleep/caffeine/meals)."""
    if not aw_db.exists():
        return {}, [], {}

    s_ns = int(start_dt.timestamp() * 1e9)
    e_ns = int(end_dt.timestamp() * 1e9)

    conn = sqlite3.connect(f"file:{aw_db}?mode=ro", uri=True)
    cur = conn.cursor()

    buckets = cur.execute("SELECT id, name, type FROM buckets").fetchall()
    by_type: dict[str, list[int]] = defaultdict(list)
    for bid, _name, btype in buckets:
        by_type[btype].append(bid)

    # 1. Load personal markers (meds, wake, sleep, caffeine, meal, side-effect)
    doses: list[DoseEvent] = []
    day_ctx: dict[str, dict] = defaultdict(
        lambda: {"wake_ts": None, "sleep_hours": None, "caffeine": [], "meals": [], "side_effects": []}
    )
    marker_ids = by_type.get("personal.marker", [])
    if marker_ids:
        q = f"SELECT starttime, data FROM events WHERE bucketrow IN ({','.join(map(str, marker_ids))}) AND starttime>=? AND starttime<? ORDER BY starttime"
        for st, ds in cur.execute(q, (s_ns, e_ns)):
            dt = datetime.fromtimestamp(st / 1e9, tz=PT_TZ)
            try:
                d = json.loads(ds)
            except Exception:
                continue
            tag = str(d.get("tag") or "").strip().lower()
            note = str(d.get("note") or "").strip()
            dk = waking_day_key(dt)
            if tag == "meds":
                ev = parse_dose_marker(dt, note)
                doses.append(ev)
                if "caffeine" in ev.confounds:
                    day_ctx[ev.day_key]["caffeine"].append(note)
                if "acidic" in ev.confounds:
                    day_ctx[ev.day_key]["meals"].append("acidic")
            elif tag == "wake":
                # Check if embedded wake time exists e.g. "Awake 9:30 AM PT"
                m_tm = re.search(r"(\d{1,2}):(\d{2})\s*(am|pm)", note, re.I)
                wdt = dt
                if m_tm:
                    hh, mm = int(m_tm.group(1)), int(m_tm.group(2))
                    if m_tm.group(3).lower() == "pm" and hh != 12:
                        hh += 12
                    elif m_tm.group(3).lower() == "am" and hh == 12:
                        hh = 0
                    cand = dt.replace(hour=hh, minute=mm, second=0, microsecond=0)
                    if abs((cand - dt).total_seconds()) <= 4 * 3600:
                        wdt = cand
                day_ctx[dk]["wake_ts"] = wdt.timestamp()
            elif tag == "sleep":
                m_sh = SLEEP_HOURS_RE.search(note)
                if m_sh:
                    day_ctx[dk]["sleep_hours"] = float(m_sh.group(1))
            elif tag == "caffeine":
                day_ctx[dk]["caffeine"].append(note or "caffeine")
            elif tag == "meal":
                day_ctx[dk]["meals"].append(note or "meal")
            elif tag in ("side-effect", "side_effect", "mood"):
                day_ctx[dk]["side_effects"].append(note or tag)

    # Deduplicate doses within 15 minutes of each other (e.g. backfill vs live)
    doses.sort(key=lambda x: x.ts)
    dedup_doses: list[DoseEvent] = []
    for ev in doses:
        if dedup_doses and abs(ev.ts - dedup_doses[-1].ts) < 900 and ev.drug == dedup_doses[-1].drug:
            # Prefer the one with explicit mg
            if ev.dose_mg is not None and dedup_doses[-1].dose_mg is None:
                dedup_doses[-1] = ev
            continue
        dedup_doses.append(ev)
    doses = dedup_doses

    # 2. Load non-AFK intervals
    not_afk: list[tuple[float, float]] = []
    afk_ids = by_type.get("afkstatus", [])
    if afk_ids:
        q = f"SELECT starttime, endtime, data FROM events WHERE bucketrow IN ({','.join(map(str, afk_ids))}) AND starttime>=? AND starttime<? ORDER BY starttime"
        for st, en, ds in cur.execute(q, (s_ns, e_ns)):
            try:
                if json.loads(ds).get("status") == "not-afk":
                    not_afk.append((st / 1e9, en / 1e9))
            except Exception:
                continue

    # Binary search helper for non-AFK check
    import bisect
    na_starts = [a for a, _ in not_afk]

    def is_not_afk(t: float) -> bool:
        if not not_afk:
            return True
        idx = bisect.bisect_right(na_starts, t) - 1
        return idx >= 0 and not_afk[idx][0] <= t <= not_afk[idx][1]

    # 3. Load evdev input cadence first (used both for sleep proxy and passive-block auto-filtering!)
    mins: dict[int, dict] = {}

    def get_m(ts_s: float) -> dict:
        m = int(ts_s // 60) * 60
        rec = mins.get(m)
        if rec is None:
            rec = {
                "day_key": waking_day_key(datetime.fromtimestamp(m, tz=PT_TZ)),
                "active_s": 0.0,
                "sw": 0,
                "imp": 0,
                "fg_blocked": 0,
                "keys": 0,
                "clicks": 0,
                "cad_s": 0.0,
                "streaks": [],
                "apps": defaultdict(float),
            }
            mins[m] = rec
        return rec

    last_evdev_by_day: dict[str, float] = {}
    first_evdev_by_day: dict[str, float] = {}
    cad_ids = by_type.get("input.cadence", [])
    if cad_ids:
        q = f"SELECT starttime, endtime, data FROM events WHERE bucketrow IN ({','.join(map(str, cad_ids))}) AND starttime>=? AND starttime<? ORDER BY starttime"
        for st, en, ds in cur.execute(q, (s_ns, e_ns)):
            st_s, en_s = st / 1e9, en / 1e9
            dur = en_s - st_s
            if dur <= 0.1 or dur > 1200:
                continue
            try:
                d = json.loads(ds)
            except Exception:
                continue
            keys = int(d.get("key_events", 0) or 0)
            clicks = int(d.get("click_events", 0) or 0)
            rec = get_m(st_s)
            rec["keys"] += keys
            rec["clicks"] += clicks
            rec["cad_s"] += dur
            if keys + clicks >= 5:
                dk = rec["day_key"]
                if dk not in first_evdev_by_day:
                    first_evdev_by_day[dk] = st_s
                last_evdev_by_day[dk] = max(last_evdev_by_day.get(dk, 0.0), en_s)

    # Estimate sleep hours from previous waking-day last input -> today's wake (or first input)
    all_days = sorted(set(list(first_evdev_by_day) + list(day_ctx)))
    for i, dk in enumerate(all_days):
        if day_ctx[dk]["sleep_hours"] is not None:
            continue
        prev_day = (datetime.strptime(dk, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
        prev_last = last_evdev_by_day.get(prev_day)
        today_start = day_ctx[dk]["wake_ts"] or first_evdev_by_day.get(dk)
        if prev_last and today_start and today_start > prev_last:
            gap_h = (today_start - prev_last) / 3600.0
            if 3.0 <= gap_h <= 14.0:
                day_ctx[dk]["sleep_hours"] = round(gap_h, 2)

    # 4. Load window switches & continuous streaks
    win_ids = by_type.get("currentwindow", [])
    if win_ids:
        q = f"SELECT starttime, endtime, data FROM events WHERE bucketrow IN ({','.join(map(str, win_ids))}) AND starttime>=? AND starttime<? ORDER BY starttime"
        prev_app = None
        prev_en = None
        cur_dur = 0.0
        cur_start = None
        for st, en, ds in cur.execute(q, (s_ns, e_ns)):
            st_s, en_s = st / 1e9, en / 1e9
            dur = en_s - st_s
            if dur <= 0.1 or dur > 1200 or not is_not_afk(st_s):
                prev_app = None
                continue
            try:
                d = json.loads(ds)
            except Exception:
                continue
            app = str(d.get("app") or "").strip().lower()
            ttl = str(d.get("title") or "").strip().lower()
            is_imp = (app in IMPULSE_APPS) or any(k in ttl for k in IMPULSE_TITLES)

            t = st_s
            while t < en_s:
                nxt = min(en_s, (int(t // 60) + 1) * 60)
                rec = get_m(t)
                rec["active_s"] += nxt - t
                rec["apps"][app] += nxt - t
                t = nxt

            if prev_en and (st_s - prev_en) > 30.0:
                if prev_app and cur_start:
                    get_m(cur_start)["streaks"].append(cur_dur)
                prev_app = None
                cur_dur = 0.0

            if app != prev_app:
                if prev_app is not None:
                    if cur_start:
                        get_m(cur_start)["streaks"].append(cur_dur)
                    rec = get_m(st_s)
                    rec["sw"] += 1
                    if is_imp:
                        rec["imp"] += 1
                prev_app = app
                cur_dur = dur
                cur_start = st_s
            else:
                cur_dur += dur
            prev_en = en_s

        if prev_app and cur_start:
            get_m(cur_start)["streaks"].append(cur_dur)

    conn.close()

    # 5. Fold in focus-guard blocked switches as attempted impulse switches
    fg_path = focus_guard_events or (Path.home() / ".local/state/focus-guard/events.jsonl")
    fg_counts = _load_focus_guard_blocks(fg_path, start_dt.timestamp(), end_dt.timestamp())
    for m, cnt in fg_counts.items():
        if m in mins:
            mins[m]["fg_blocked"] += cnt

    # 6. Auto-filter passive / in-person blocks (e.g. browser left open during a 2h talk)
    # Only apply when evdev cadence data actually exists for that minute's day.
    filtered: dict[int, dict] = {}
    for m, v in mins.items():
        if v["active_s"] < 15.0:
            continue
        # If evdev is present in this minute, require genuine user interaction (>= min_evdev_per_min)
        # OR at least 1 active switch (reading + occasional clicking still passes; dead-flat foreground talk drops).
        if v["cad_s"] >= 20.0 and (v["keys"] + v["clicks"]) < min_evdev_per_min and v["sw"] == 0:
            continue
        filtered[m] = v

    return filtered, doses, dict(day_ctx)


def _gauss_eval(
    mins: dict[int, dict],
    t_eval: float,
    sigma_s: float,
    *,
    censor_after: float | None = None,
) -> dict | None:
    wa = w_att = w_imp = w_log_d = w_dc = 0.0
    for m, v in mins.items():
        if censor_after is not None and m >= censor_after:
            continue
        dt = m - t_eval
        if abs(dt) > 3.0 * sigma_s:
            continue
        w = math.exp(-0.5 * (dt / sigma_s) ** 2)
        wa += w * v["active_s"]
        w_att += w * (v["sw"] + v["fg_blocked"])
        w_imp += w * (v["imp"] + v["fg_blocked"])
        for s in v["streaks"]:
            w_log_d += w * math.log(max(s, 1.0))
            w_dc += w
    if wa < 5.0 * 60.0:
        return None
    return {
        "attempted_sw_hr": w_att / (wa / 3600.0),
        "impulse_sw_hr": w_imp / (wa / 3600.0),
        "geom_dwell_s": math.exp(w_log_d / w_dc) if w_dc > 0 else 0.0,
    }


def _ols_slope(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 2:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    denom = sum((x - mx) ** 2 for x in xs)
    if denom <= 1e-9:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom


def compute_meds_report(
    mins: dict[int, dict],
    doses: list[DoseEvent],
    day_ctx: dict[str, dict],
    *,
    drug_filter: str | None = None,
    sigma_minutes: float = 15.0,
    n_perm: int = 1500,
) -> dict:
    """Compute smoothed PK curves, within-app confound controls, permutation p-values, and tolerance trends."""
    if drug_filter:
        doses = [d for d in doses if drug_filter.lower() in d.drug.lower()]

    if not doses:
        return {
            "available": False,
            "dose_count": 0,
            "message": "No `meds` markers found in window. Log with `telem mark meds \"adderall-ir 10mg\"` or SUPER+SHIFT+M.",
        }

    sigma_s = max(5.0, sigma_minutes) * 60.0
    doses_by_day: dict[str, list[DoseEvent]] = defaultdict(list)
    for d in doses:
        doses_by_day[d.day_key].append(d)

    # Group minutes by day for fast lookups
    mins_by_day: dict[str, dict[int, dict]] = defaultdict(dict)
    for m, v in mins.items():
        mins_by_day[v["day_key"]][m] = v

    # Per-dose metrics & observable check
    per_dose: list[dict] = []
    for d in doses:
        d_mins = mins_by_day.get(d.day_key, {})
        pk_lo, pk_hi, tr_lo, tr_hi = FORMULATION_WINDOWS.get(d.formulation, (20.0, 150.0, 160.0, 270.0))
        next_ts_list = [x.ts for x in doses_by_day[d.day_key] if x.ts > d.ts]
        next_ts = min(next_ts_list) if next_ts_list else None

        def _agg(lo_m: float, hi_m: float, respect_next: bool = True) -> dict | None:
            lo = d.ts + lo_m * 60.0
            hi = d.ts + hi_m * 60.0
            if respect_next and next_ts is not None and lo_m >= 0:
                hi = min(hi, next_ts)
            act = att = imp = fg = 0.0
            strks: list[float] = []
            for m, v in d_mins.items():
                if lo <= m < hi:
                    act += v["active_s"]
                    att += v["sw"] + v["fg_blocked"]
                    imp += v["imp"] + v["fg_blocked"]
                    fg += v["fg_blocked"]
                    strks.extend(v["streaks"])
            if act < 8.0 * 60.0:
                return None
            return {
                "active_min": round(act / 60.0, 1),
                "attempted_sw_hr": round(att / (act / 3600.0), 1),
                "impulse_sw_hr": round(imp / (act / 3600.0), 1),
                "fg_blocked": int(fg),
                "geom_dwell_s": round(math.exp(statistics.mean(math.log(max(s, 1.0)) for s in strks)), 1) if strks else 0.0,
            }

        pre = _agg(-60.0, 0.0, respect_next=False)
        peak = _agg(pk_lo, pk_hi, respect_next=True)
        trough = _agg(tr_lo, tr_hi, respect_next=True)
        ref = trough or pre
        delta_pct = None
        if peak and ref and ref["attempted_sw_hr"] > 0:
            delta_pct = round((peak["attempted_sw_hr"] / ref["attempted_sw_hr"] - 1.0) * 100.0, 1)

        # Estimate individual dose cliff (first offset >= 60m where sw/hr crosses midpoint to trough)
        t_cliff = None
        if peak and ref and ref["attempted_sw_hr"] > peak["attempted_sw_hr"] + 8.0:
            mid = 0.5 * (peak["attempted_sw_hr"] + ref["attempted_sw_hr"])
            censor = (next_ts - 600.0) if next_ts else None
            for off_m in range(int(pk_lo + 40), int(tr_hi) + 1, 10):
                pt = _gauss_eval(d_mins, d.ts + off_m * 60.0, sigma_s, censor_after=censor)
                if pt and pt["attempted_sw_hr"] >= mid:
                    t_cliff = off_m
                    break

        ctx = day_ctx.get(d.day_key, {})
        per_dose.append({
            "day": d.day_key,
            "time_pt": datetime.fromtimestamp(d.ts, tz=PT_TZ).strftime("%-I:%M %p PT"),
            "drug": d.drug,
            "formulation": d.formulation,
            "dose_mg": d.dose_mg,
            "confounds": d.confounds,
            "sleep_hours": ctx.get("sleep_hours"),
            "pre": pre,
            "peak": peak,
            "trough": trough,
            "delta_pct": delta_pct,
            "t_cliff_min": t_cliff,
        })

    # Group by drug arm for PK curves & tolerance analysis
    arms: dict[str, dict] = {}
    by_drug: dict[str, list[DoseEvent]] = defaultdict(list)
    for d in doses:
        by_drug[d.drug].append(d)

    for drug, d_list in sorted(by_drug.items()):
        form = d_list[0].formulation
        pk_lo, pk_hi, tr_lo, tr_hi = FORMULATION_WINDOWS.get(form, (20.0, 150.0, 160.0, 270.0))
        max_off = int(min(tr_hi, 360 if form == "ir" else 600))
        step = 10 if max_off <= 360 else 20

        curve: list[dict] = []
        for off_m in range(-60, max_off + 1, step):
            pts = []
            for d in d_list:
                if "slept_after" in d.confounds:
                    continue
                d_mins = mins_by_day.get(d.day_key, {})
                next_ts_list = [x.ts for x in doses_by_day[d.day_key] if x.ts > d.ts]
                next_ts = min(next_ts_list) if next_ts_list else None
                t_eval = d.ts + off_m * 60.0
                if off_m > 0 and next_ts is not None and t_eval >= next_ts - 600.0:
                    continue
                censor = (next_ts - 600.0) if (off_m > 0 and next_ts) else None
                pt = _gauss_eval(d_mins, t_eval, sigma_s, censor_after=censor)
                if pt:
                    pts.append(pt)
            if pts:
                sws = sorted(x["attempted_sw_hr"] for x in pts)
                imps = sorted(x["impulse_sw_hr"] for x in pts)
                dws = sorted(x["geom_dwell_s"] for x in pts)
                n = len(pts)
                curve.append({
                    "offset_min": off_m,
                    "n": n,
                    "attempted_sw_hr_med": round(statistics.median(sws), 1),
                    "attempted_sw_hr_q25": round(sws[max(0, n // 4)], 1),
                    "attempted_sw_hr_q75": round(sws[min(n - 1, (3 * n) // 4)], 1),
                    "impulse_sw_hr_med": round(statistics.median(imps), 1),
                    "geom_dwell_s_med": round(statistics.median(dws), 1),
                })

        # Pooled peak vs trough + within-app confound check + circular-shift permutation test
        drug_days = sorted({d.day_key for d in d_list})
        day_doses_ts = {dk: sorted(x.ts for x in d_list if x.day_key == dk) for dk in drug_days}

        def _score(dmap: dict[str, list[float]]) -> dict | None:
            pk = [0.0, 0.0, 0.0, []]
            tr = [0.0, 0.0, 0.0, []]
            app_buckets: dict[str, list[list[float]]] = defaultdict(lambda: [[0.0, 0.0], [0.0, 0.0]])
            for dk in drug_days:
                dts = dmap[dk]
                for m, v in mins_by_day.get(dk, {}).items():
                    prev = [t for t in dts if t <= m]
                    nxt = [t for t in dts if t > m]
                    since = (m - prev[-1]) / 60.0 if prev else 9999.0
                    until = (nxt[0] - m) / 60.0 if nxt else 9999.0
                    if pk_lo <= since <= pk_hi:
                        slot, idx = pk, 0
                    elif (tr_lo <= since <= tr_hi) or (until <= 60.0 and since > pk_hi):
                        slot, idx = tr, 1
                    else:
                        continue
                    slot[0] += v["active_s"]
                    slot[1] += v["sw"] + v["fg_blocked"]
                    slot[2] += v["imp"] + v["fg_blocked"]
                    slot[3].extend(v["streaks"])
                    dom = max(v["apps"], key=v["apps"].get) if v["apps"] else ""
                    if dom:
                        app_buckets[dom][idx][0] += v["active_s"]
                        app_buckets[dom][idx][1] += v["sw"] + v["fg_blocked"]
            if pk[0] < 300.0 or tr[0] < 300.0:
                return None
            within_app = {}
            for app, pair in app_buckets.items():
                if pair[0][0] >= 300.0 and pair[1][0] >= 300.0:
                    r_pk = pair[0][1] / (pair[0][0] / 3600.0)
                    r_tr = pair[1][1] / (pair[1][0] / 3600.0)
                    within_app[app] = {
                        "peak_sw_hr": round(r_pk, 1),
                        "trough_sw_hr": round(r_tr, 1),
                        "delta_pct": round((r_pk / r_tr - 1.0) * 100.0, 1) if r_tr > 0 else 0.0,
                        "peak_min": round(pair[0][0] / 60.0, 1),
                        "trough_min": round(pair[1][0] / 60.0, 1),
                    }
            return {
                "peak_min": round(pk[0] / 60.0, 1),
                "trough_min": round(tr[0] / 60.0, 1),
                "peak_sw_hr": pk[1] / (pk[0] / 3600.0),
                "trough_sw_hr": tr[1] / (tr[0] / 3600.0),
                "peak_imp_hr": pk[2] / (pk[0] / 3600.0),
                "trough_imp_hr": tr[2] / (tr[0] / 3600.0),
                "peak_dwell_s": math.exp(statistics.mean(math.log(max(s, 1.0)) for s in pk[3])) if pk[3] else 0.0,
                "trough_dwell_s": math.exp(statistics.mean(math.log(max(s, 1.0)) for s in tr[3])) if tr[3] else 0.0,
                "within_app": within_app,
            }

        obs = _score(day_doses_ts)
        perm_stats = None
        if obs and n_perm > 0:
            rng = random.Random(1337)
            c_sw = c_imp = c_dw = valid = 0
            d_sw = obs["peak_sw_hr"] - obs["trough_sw_hr"]
            d_imp = obs["peak_imp_hr"] - obs["trough_imp_hr"]
            d_dw = obs["peak_dwell_s"] - obs["trough_dwell_s"]
            for _ in range(n_perm):
                pm = {dk: [t + rng.uniform(-6 * 3600, 6 * 3600) for t in ts_list] for dk, ts_list in day_doses_ts.items()}
                r = _score(pm)
                if not r:
                    continue
                valid += 1
                if (r["peak_sw_hr"] - r["trough_sw_hr"]) <= d_sw:
                    c_sw += 1
                if (r["peak_imp_hr"] - r["trough_imp_hr"]) <= d_imp:
                    c_imp += 1
                if (r["peak_dwell_s"] - r["trough_dwell_s"]) >= d_dw:
                    c_dw += 1
            perm_stats = {
                "permutations": valid,
                "p_attempted_sw_drop": round((c_sw + 1) / (valid + 1), 4),
                "p_impulse_sw_drop": round((c_imp + 1) / (valid + 1), 4),
                "p_dwell_increase": round((c_dw + 1) / (valid + 1), 4),
            }

        # Estimate pooled T_cliff from curve
        pooled_cliff = None
        pk_pts = [c["attempted_sw_hr_med"] for c in curve if pk_lo <= c["offset_min"] <= pk_hi]
        tr_pts = [c["attempted_sw_hr_med"] for c in curve if tr_lo <= c["offset_min"] <= tr_hi or c["offset_min"] < 0]
        if pk_pts and tr_pts:
            pk_med = statistics.median(pk_pts)
            tr_med = statistics.median(tr_pts)
            if tr_med > pk_med + 8.0:
                mid = 0.5 * (pk_med + tr_med)
                for c in curve:
                    if c["offset_min"] >= pk_lo + 40 and c["attempted_sw_hr_med"] >= mid:
                        pooled_cliff = c["offset_min"]
                        break

        # Longitudinal tolerance check grouped by ISO week
        arm_doses = [p for p in per_dose if p["drug"] == drug and p["peak"] is not None]
        by_week: dict[str, list[dict]] = defaultdict(list)
        for p in arm_doses:
            iso_yr, iso_wk, _ = datetime.strptime(p["day"], "%Y-%m-%d").isocalendar()
            by_week[f"{iso_yr}-W{iso_wk:02d}"].append(p)

        weekly_rows = []
        wk_xs, wk_deltas, wk_cliffs, wk_sleeps = [], [], [], []
        for idx, (wk, items) in enumerate(sorted(by_week.items())):
            deltas = [x["delta_pct"] for x in items if x["delta_pct"] is not None]
            cliffs = [x["t_cliff_min"] for x in items if x["t_cliff_min"] is not None]
            sleeps = [x["sleep_hours"] for x in items if x["sleep_hours"] is not None]
            pks = [x["peak"]["attempted_sw_hr"] for x in items if x["peak"]]
            row = {
                "week": wk,
                "observable_doses": len(items),
                "median_peak_sw_hr": round(statistics.median(pks), 1) if pks else None,
                "median_delta_pct": round(statistics.median(deltas), 1) if deltas else None,
                "median_t_cliff_min": round(statistics.median(cliffs), 1) if cliffs else None,
                "mean_sleep_hours": round(statistics.mean(sleeps), 2) if sleeps else None,
            }
            weekly_rows.append(row)
            if row["median_delta_pct"] is not None:
                wk_xs.append(float(idx))
                wk_deltas.append(row["median_delta_pct"])
            if row["median_t_cliff_min"] is not None:
                wk_cliffs.append((float(idx), row["median_t_cliff_min"]))
            if row["mean_sleep_hours"] is not None:
                wk_sleeps.append((float(idx), row["mean_sleep_hours"]))

        delta_slope = _ols_slope(wk_xs, wk_deltas)
        cliff_slope = _ols_slope([a for a, _ in wk_cliffs], [b for _, b in wk_cliffs])
        sleep_slope = _ols_slope([a for a, _ in wk_sleeps], [b for _, b in wk_sleeps])

        if len(weekly_rows) < 3 or len(arm_doses) < 10:
            tol_verdict = f"insufficient_data (have {len(arm_doses)} observable doses across {len(weekly_rows)} week(s); need >=10 doses over >=3 weeks)"
        else:
            # Positive delta_slope means delta_pct is moving from e.g. -35% toward 0% (shrinking effect).
            shrinking_effect = (delta_slope is not None and delta_slope >= 4.0)
            shortening_cliff = (cliff_slope is not None and cliff_slope <= -10.0)
            sleep_falling = (sleep_slope is not None and sleep_slope <= -0.35)
            if (shrinking_effect or shortening_cliff) and sleep_falling:
                tol_verdict = "confounded_by_sleep_debt (efficacy trend dipped alongside falling sleep; stabilize sleep before concluding tolerance)"
            elif shrinking_effect or shortening_cliff:
                tol_verdict = "possible_tolerance_drift (discuss with psychiatrist; effect size or duration trending down across weeks)"
            else:
                tol_verdict = "no_tolerance_detected (peak stability and effective duration holding steady across weeks)"

        obs_clean = None
        if obs:
            obs_clean = {
                "peak_min": obs["peak_min"],
                "trough_min": obs["trough_min"],
                "peak_attempted_sw_hr": round(obs["peak_sw_hr"], 1),
                "trough_attempted_sw_hr": round(obs["trough_sw_hr"], 1),
                "attempted_sw_delta_pct": round((obs["peak_sw_hr"] / obs["trough_sw_hr"] - 1.0) * 100.0, 1) if obs["trough_sw_hr"] > 0 else 0.0,
                "peak_impulse_sw_hr": round(obs["peak_imp_hr"], 1),
                "trough_impulse_sw_hr": round(obs["trough_imp_hr"], 1),
                "impulse_sw_delta_pct": round((obs["peak_imp_hr"] / obs["trough_imp_hr"] - 1.0) * 100.0, 1) if obs["trough_imp_hr"] > 0 else 0.0,
                "peak_geom_dwell_s": round(obs["peak_dwell_s"], 1),
                "trough_geom_dwell_s": round(obs["trough_dwell_s"], 1),
                "within_app": obs["within_app"],
            }

        power_note = "high" if len(arm_doses) >= 12 else ("moderate" if len(arm_doses) >= 7 else "low_n")
        arms[drug] = {
            "drug": drug,
            "formulation": form,
            "total_doses": len(d_list),
            "observable_doses": len(arm_doses),
            "statistical_power": power_note,
            "pooled_t_cliff_min": pooled_cliff,
            "summary": obs_clean,
            "permutation": perm_stats,
            "curve": curve,
            "tolerance": {
                "verdict": tol_verdict,
                "delta_pct_slope_per_week": round(delta_slope, 2) if delta_slope is not None else None,
                "t_cliff_slope_min_per_week": round(cliff_slope, 1) if cliff_slope is not None else None,
                "sleep_slope_hr_per_week": round(sleep_slope, 2) if sleep_slope is not None else None,
                "by_week": weekly_rows,
            },
        }

    return {
        "available": True,
        "sigma_minutes": sigma_minutes,
        "dose_count": len(doses),
        "days_with_doses": sorted(doses_by_day.keys()),
        "arms": arms,
        "per_dose": per_dose,
    }


def render_meds_markdown(rep: dict) -> str:
    if not rep.get("available"):
        return f"## Medication Pharmacokinetics & Tolerance Report\n\n{rep.get('message', 'No data.')}"
    lines = [
        f"## Medication Pharmacokinetics & Tolerance Report (Gaussian sigma={rep['sigma_minutes']:.0f}m)",
        f"- **Total doses logged:** {rep['dose_count']} across {len(rep['days_with_doses'])} day(s) ({', '.join(rep['days_with_doses'])})",
        "",
    ]
    for drug, arm in rep["arms"].items():
        s = arm.get("summary")
        p = arm.get("permutation")
        tol = arm.get("tolerance") or {}
        lines.append(f"### Arm: `{drug}` ({arm['formulation']}) | {arm['observable_doses']}/{arm['total_doses']} observable doses (power: `{arm['statistical_power']}`)")
        if s:
            lines.append(
                f"- **Attempted Switches/hr:** Peak `{s['peak_attempted_sw_hr']}` ({s['peak_min']}m) vs Trough `{s['trough_attempted_sw_hr']}` ({s['trough_min']}m) -> **`{s['attempted_sw_delta_pct']:+.1f}%`**"
                + (f" (perm p=`{p['p_attempted_sw_drop']}`)" if p else "")
            )
            lines.append(
                f"- **Impulse Switches/hr:** Peak `{s['peak_impulse_sw_hr']}` vs Trough `{s['trough_impulse_sw_hr']}` -> **`{s['impulse_sw_delta_pct']:+.1f}%`**"
                + (f" (perm p=`{p['p_impulse_sw_drop']}`)" if p else "")
            )
            lines.append(
                f"- **Geom Mean Dwell:** Peak `{s['peak_geom_dwell_s']}s` vs Trough `{s['trough_geom_dwell_s']}s`"
                + (f" (perm p=`{p['p_dwell_increase']}`)" if p else "")
            )
            if arm.get("pooled_t_cliff_min"):
                lines.append(f"- **Effective Duration (`T_cliff`):** `~{arm['pooled_t_cliff_min']}m` ({arm['pooled_t_cliff_min']/60.0:.1f}h post-dose)")
            if s.get("within_app"):
                wa = ", ".join(
                    f"`{a}`: {v['peak_sw_hr']} vs {v['trough_sw_hr']} ({v['delta_pct']:+.1f}%)"
                    for a, v in sorted(s["within_app"].items(), key=lambda kv: -kv[1]["peak_min"])[:4]
                )
                lines.append(f"- **Within-app confound control:** {wa}")
        lines.append(f"- **Longitudinal tolerance:** `{tol.get('verdict')}`")
        lines.append("")

    lines.append("### Per-Dose Breakdown")
    lines.append("| Day | Time | Drug | mg | Sleep | Pre sw/hr | Peak sw/hr | Trough sw/hr | Delta | Cliff | Confounds |")
    lines.append("|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|")
    for pd in rep["per_dose"]:
        pre_s = f"{pd['pre']['attempted_sw_hr']:.0f}" if pd["pre"] else "-"
        pk_s = f"{pd['peak']['attempted_sw_hr']:.0f}" if pd["peak"] else "-"
        tr_s = f"{pd['trough']['attempted_sw_hr']:.0f}" if pd["trough"] else "-"
        dl_s = f"{pd['delta_pct']:+.0f}%" if pd["delta_pct"] is not None else "-"
        cl_s = f"{pd['t_cliff_min']}m" if pd["t_cliff_min"] is not None else "-"
        sl_s = f"{pd['sleep_hours']:.1f}h" if pd["sleep_hours"] is not None else "-"
        mg_s = f"{pd['dose_mg']:g}" if pd["dose_mg"] is not None else "?"
        cf_s = ", ".join(pd["confounds"]) if pd["confounds"] else "-"
        lines.append(f"| {pd['day']} | {pd['time_pt']} | {pd['drug']} | {mg_s} | {sl_s} | {pre_s} | {pk_s} | {tr_s} | {dl_s} | {cl_s} | {cf_s} |")
    return "\n".join(lines)


def render_meds_html(rep: dict) -> str:
    """Render a self-contained printable clinical HTML report for psychiatrist visits."""
    if not rep.get("available"):
        return f"<html><body><h2>No medication markers found</h2><p>{rep.get('message','')}</p></body></html>"

    # Build one SVG curve panel per medication arm
    arm_sections = []
    for drug, arm in rep["arms"].items():
        curve = arm.get("curve") or []
        s = arm.get("summary") or {}
        p = arm.get("permutation") or {}
        tol = arm.get("tolerance") or {}
        svg = ""
        if len(curve) >= 2:
            min_x = min(c["offset_min"] for c in curve)
            max_x = max(c["offset_min"] for c in curve)
            span_x = max(60.0, float(max_x - min_x))
            ymax = max(120.0, max(c["attempted_sw_hr_q75"] for c in curve) * 1.15)
            sx = lambda ox: 46.0 + ((ox - min_x) / span_x) * 608.0
            sy = lambda val: 196.0 - (max(0.0, min(ymax, val)) / ymax) * 168.0
            pts_med = " ".join(f"{sx(c['offset_min']):.1f},{sy(c['attempted_sw_hr_med']):.1f}" for c in curve)
            pts_imp = " ".join(f"{sx(c['offset_min']):.1f},{sy(c['impulse_sw_hr_med']):.1f}" for c in curve)
            poly_iqr = " ".join(
                [f"{sx(c['offset_min']):.1f},{sy(c['attempted_sw_hr_q75']):.1f}" for c in curve]
                + [f"{sx(c['offset_min']):.1f},{sy(c['attempted_sw_hr_q25']):.1f}" for c in reversed(curve)]
            )
            x0 = sx(0)
            cliff_el = ""
            if arm.get("pooled_t_cliff_min") is not None:
                xc = sx(arm["pooled_t_cliff_min"])
                cliff_el = f'<line x1="{xc:.1f}" y1="24" x2="{xc:.1f}" y2="196" stroke="#f87171" stroke-dasharray="4,3" stroke-width="1.6" /><text x="{xc+4:.1f}" y="38" font-size="9.5" fill="#f87171" font-weight="700">T_cliff ~{arm["pooled_t_cliff_min"]}m</text>'
            ticks = "".join(
                f'<text x="{sx(t):.1f}" y="212" text-anchor="middle" font-size="9.5" fill="#64748b">{t:+d}m</text>'
                for t in range(int(min_x), int(max_x) + 1, 60)
            )
            svg = f"""
            <svg viewBox="0 0 700 226" xmlns="http://www.w3.org/2000/svg">
              <line x1="46" y1="28" x2="654" y2="28" stroke="currentColor" stroke-opacity="0.1" stroke-dasharray="3,3" />
              <line x1="46" y1="112" x2="654" y2="112" stroke="currentColor" stroke-opacity="0.1" stroke-dasharray="3,3" />
              <line x1="46" y1="196" x2="654" y2="196" stroke="currentColor" stroke-opacity="0.25" />
              <line x1="{x0:.1f}" y1="22" x2="{x0:.1f}" y2="196" stroke="#fbbf24" stroke-width="2" stroke-dasharray="4,3" />
              <text x="{x0:.1f}" y="16" text-anchor="middle" font-size="9.5" font-weight="700" fill="#d97706">T=0 Dose</text>
              {cliff_el}
              <polygon points="{poly_iqr}" fill="#10b981" fill-opacity="0.16" />
              <polyline fill="none" stroke="#10b981" stroke-width="2.5" points="{pts_med}" />
              <polyline fill="none" stroke="#0284c7" stroke-width="1.8" stroke-dasharray="5,4" points="{pts_imp}" />
              <text x="40" y="199" text-anchor="end" font-size="9.5" fill="#64748b">0</text>
              <text x="40" y="115" text-anchor="end" font-size="9.5" fill="#64748b">{ymax/2:.0f}</text>
              <text x="40" y="31" text-anchor="end" font-size="9.5" fill="#64748b">{ymax:.0f}</text>
              {ticks}
            </svg>"""

        pk_line = ""
        if s:
            pk_line = (
                f"Peak <strong>{s['peak_attempted_sw_hr']}</strong> vs Trough <strong>{s['trough_attempted_sw_hr']}</strong> attempted sw/hr "
                f"(<strong>{s['attempted_sw_delta_pct']:+.1f}%</strong>, perm p={p.get('p_attempted_sw_drop', '-')}) · "
                f"Impulse {s['peak_impulse_sw_hr']} vs {s['trough_impulse_sw_hr']}/hr ({s['impulse_sw_delta_pct']:+.1f}%) · "
                f"Geom Dwell {s['peak_geom_dwell_s']}s vs {s['trough_geom_dwell_s']}s"
            )
        arm_sections.append(f"""
        <div class="panel">
          <div class="ptitle"><span>{drug} ({arm['formulation']}) · {arm['observable_doses']} observable doses (power: {arm['statistical_power']})</span>
          <span class="hint">Tolerance: {tol.get('verdict','')}</span></div>
          <div class="meta">{pk_line}</div>
          {svg}
        </div>""")

    rows_html = ""
    for pd in rep["per_dose"]:
        pre_s = f"{pd['pre']['attempted_sw_hr']:.0f}" if pd["pre"] else "-"
        pk_s = f"{pd['peak']['attempted_sw_hr']:.0f}" if pd["peak"] else "-"
        tr_s = f"{pd['trough']['attempted_sw_hr']:.0f}" if pd["trough"] else "-"
        dl_s = f"{pd['delta_pct']:+.0f}%" if pd["delta_pct"] is not None else "-"
        cl_s = f"{pd['t_cliff_min']}m" if pd["t_cliff_min"] is not None else "-"
        sl_s = f"{pd['sleep_hours']:.1f}h" if pd["sleep_hours"] is not None else "-"
        mg_s = f"{pd['dose_mg']:g}mg" if pd["dose_mg"] is not None else "?"
        cf_s = ", ".join(pd["confounds"]) if pd["confounds"] else "-"
        rows_html += f"<tr><td>{pd['day']}</td><td>{pd['time_pt']}</td><td>{pd['drug']}</td><td>{mg_s}</td><td>{sl_s}</td><td>{pre_s}</td><td>{pk_s}</td><td>{tr_s}</td><td>{dl_s}</td><td>{cl_s}</td><td>{cf_s}</td></tr>"

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><title>Clinical ADHD Telemetry Report</title>
<style>
  :root {{ --bg: #0f172a; --surface: rgba(255,255,255,0.04); --border: rgba(255,255,255,0.12); --text: #eceef2; --muted: #9aa3b2; }}
  @media (prefers-color-scheme: light), print {{ :root {{ --bg: #ffffff; --surface: #f8fafc; --border: #cbd5e1; --text: #0f172a; --muted: #475569; }} }}
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Inter", sans-serif; background: var(--bg); color: var(--text); margin: 0; padding: 14px; font-size: 13px; }}
  h1 {{ font-size: 17px; margin: 0 0 4px; }}
  .sub {{ color: var(--muted); font-size: 11.5px; margin-bottom: 12px; }}
  .panel {{ background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 12px 14px; margin-bottom: 12px; }}
  .ptitle {{ display: flex; justify-content: space-between; gap: 8px; flex-wrap: wrap; font-weight: 700; font-size: 12.5px; margin-bottom: 6px; }}
  .hint {{ color: var(--muted); font-weight: 400; font-size: 11px; }}
  .meta {{ font-size: 11.5px; color: var(--muted); margin-bottom: 8px; }}
  .meta strong {{ color: var(--text); }}
  svg {{ display: block; width: 100%; height: auto; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 11.5px; font-variant-numeric: tabular-nums; }}
  th, td {{ text-align: left; padding: 5px 6px; border-bottom: 1px solid var(--border); }}
  th {{ color: var(--muted); font-size: 10.5px; text-transform: uppercase; }}
</style></head><body>
  <h1>Objective ADHD Medication Telemetry Report</h1>
  <div class="sub">Gaussian kernel sigma={rep['sigma_minutes']:.0f}m · {rep['dose_count']} doses across {len(rep['days_with_doses'])} days · Includes focus-guard attempted switches &amp; passive-block auto-filtering</div>
  {''.join(arm_sections)}
  <div class="panel">
    <div class="ptitle"><span>Per-Dose Log (Attempted Switches / hr)</span></div>
    <table><thead><tr><th>Day</th><th>Time</th><th>Drug</th><th>Dose</th><th>Sleep</th><th>Pre</th><th>Peak</th><th>Trough</th><th>Delta</th><th>Cliff</th><th>Confounds</th></tr></thead>
    <tbody>{rows_html}</tbody></table>
  </div>
</body></html>"""
