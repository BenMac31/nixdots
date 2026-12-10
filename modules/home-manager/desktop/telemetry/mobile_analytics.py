#!/usr/bin/env python3
"""Mobile (work vs personal profile), venue, commute, and venue-x-productivity analytics."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import mobile_sync


IGNORED_ANDROID_PACKAGES = {
    "com.android.systemui",
    "com.google.android.apps.nexuslauncher",
    "com.android.launcher3",
    "app.lawnchair",
    "com.teslacoilsw.launcher",
    "com.android.permissioncontroller",
    "com.google.android.permissioncontroller",
    "com.android.settings",
    "com.google.android.packageinstaller",
    "com.android.vending",
}

ANDROID_PACKAGE_CATEGORIES = {
    "drift": (
        "com.twitter.android",
        "com.google.android.youtube",
        "com.github.libretube",
        "org.schabi.newpipe",
        "com.instagram.android",
        "com.reddit.frontpage",
        "app.vger.voyager",
        "ani.dantotsu",
        "com.zhiliaoapp.musically",
        "tv.twitch.android.app",
        "com.facebook.katana",
        "com.netflix.mediaclient",
        "com.crunchyroll.crunchyroid",
        "com.snapchat.android",
        "com.bsky.app",
        "xyz.blueskyweb.app",
    ),
    "agent-orchestration": (
        "com.t3tools",
        "com.anthropic.claude",
        "com.openai.chatgpt",
        "com.google.android.apps.bard",
        "ai.perplexity.app",
    ),
    "comms": (
        "com.slack",
        "com.discord",
        "com.aliucord",
        "org.thoughtcrime.securesms",
        "im.molly.app",
        "com.cheogram.android",
        "org.telegram.messenger",
        "com.whatsapp",
        "ch.protonmail.android",
        "com.google.android.gm",
        "com.google.android.calendar",
        "com.linkedin.android",
        "com.graphide.commshub",
        "com.graphide.grail",
        "com.android.messaging",
        "com.google.android.apps.messaging",
        "com.android.dialer",
        "com.google.android.dialer",
    ),
    "writing": (
        "md.obsidian",
        "com.google.android.apps.docs",
        "notion.id",
        "com.google.android.keep",
    ),
    "deep-work": (
        "com.github.android",
        "com.termux",
        "com.linear.app",
    ),
    "infra-overhead": (
        "com.ben.telem",
        "net.typeblog.shelter",
        "com.tailscale.ipn",
        "net.mullvad.mullvadvpn",
        "com.looker.droidify",
    ),
    "research": (
        "org.mozilla.firefox",
        "org.ironfoxoss.ironfox",
        "com.brave.browser",
        "com.android.chrome",
        "app.vanadium.browser",
        "org.wikipedia",
        "com.amazon.kindle",
    ),
    "calls": (
        "us.zoom.videomeetings",
        "com.google.android.apps.tachyon",
        "com.google.android.apps.meetings",
    ),
    "media": (
        "com.spotify.music",
        "com.apple.android.music",
        "com.google.android.apps.youtube.music",
        "com.audible.application",
        "au.com.shiftyjelly.pocketcasts",
    ),
    "navigation": (
        "com.google.android.apps.maps",
        "net.osmand",
        "app.organicmaps",
        "com.ubercab",
        "me.lyft.android",
        "com.citymapper.app.release",
        "com.thetransitapp.droid",
    ),
}


def _local_tz():
    return datetime.now().astimezone().tzinfo


def _fmt_time(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(_local_tz()).strftime("%-I:%M %p %Z")


def _fmt_dur(seconds: float) -> str:
    s = int(round(max(0.0, seconds)))
    if s < 60:
        return f"{s}s"
    m, rem = divmod(s, 60)
    if m < 60:
        return f"{m}m" if rem == 0 else f"{m}m {rem}s"
    h, m = divmod(m, 60)
    return f"{h}h {m}m"


def classify_mobile_app(
    package_name: str,
    app_label: str,
    cat_cfg: dict | None = None,
) -> str:
    pkg = (package_name or "").strip().lower()
    lbl = (app_label or "").strip().lower()
    for cat, prefixes in ANDROID_PACKAGE_CATEGORIES.items():
        if any(pkg == p or pkg.startswith(p + ".") for p in prefixes):
            return cat
    if cat_cfg:
        for rule in cat_cfg.get("rules") or []:
            cat = str(rule.get("category") or "other")
            apps = [str(a).lower() for a in (rule.get("apps") or [])]
            if any(a in lbl or a in pkg for a in apps if a):
                return cat
    return "other"


def _overlap(a1: float, a2: float, b1: float, b2: float) -> float:
    return max(0.0, min(a2, b2) - max(a1, b1))


def compute_mobile_summary(
    start: datetime,
    end: datetime,
    window_label: str,
    cat_cfg: dict,
    profile_filter: str = "all",
    db_path: Path = mobile_sync.DEFAULT_MOBILE_DB,
) -> dict[str, Any]:
    s_ts = start.timestamp()
    e_ts = end.timestamp()
    raw = mobile_sync.load_mobile_app_events(s_ts, e_ts, db_path=db_path)

    total_sec = 0.0
    by_profile: dict[str, dict[str, Any]] = {
        "personal": {"screen_sec": 0.0, "unlocks": 0, "by_category": Counter(), "by_app": Counter()},
        "work": {"screen_sec": 0.0, "unlocks": 0, "by_category": Counter(), "by_app": Counter()},
    }
    by_category: Counter = Counter()
    by_app: dict[tuple[str, str, str], float] = defaultdict(float)  # (profile, app_label, pkg) -> sec
    hourly: dict[str, dict[str, float]] = defaultdict(lambda: {"personal_sec": 0.0, "work_sec": 0.0})
    tz = _local_tz()

    for ev in raw:
        prof = str(ev.get("profile") or "personal").lower()
        if prof not in ("personal", "work"):
            prof = "personal"
        if profile_filter != "all" and prof != profile_filter:
            continue
        etype = str(ev.get("event_type") or "app").lower()
        st = max(s_ts, float(ev["start_ts"]))
        en = min(e_ts, float(ev["end_ts"]))
        if etype in ("unlock", "screen_on"):
            if s_ts <= float(ev["start_ts"]) <= e_ts:
                by_profile[prof]["unlocks"] += 1
            continue
        if etype != "app":
            continue
        dur = max(0.0, en - st)
        if dur < 1.0:
            continue
        pkg = str(ev.get("package_name") or "").strip()
        if pkg.lower() in IGNORED_ANDROID_PACKAGES:
            continue
        label = str(ev.get("app_label") or pkg).strip()
        cat = classify_mobile_app(pkg, label, cat_cfg)

        total_sec += dur
        by_profile[prof]["screen_sec"] += dur
        by_profile[prof]["by_category"][cat] += dur
        by_profile[prof]["by_app"][label] += dur
        by_category[cat] += dur
        by_app[(prof, label, pkg)] += dur

        hkey = datetime.fromtimestamp(st, tz=timezone.utc).astimezone(tz).strftime("%Y-%m-%d %H:00")
        hourly[hkey][f"{prof}_sec"] += dur

    drift_cats = set(cat_cfg.get("drift_categories") or ["drift", "gaming", "off-task"])
    prod_cats = set(cat_cfg.get("productive_categories") or ["agent-orchestration", "deep-work", "research", "writing"])

    prof_out = {}
    for prof, d in by_profile.items():
        sec = d["screen_sec"]
        prof_out[prof] = {
            "screen_minutes": round(sec / 60.0, 1),
            "unlocks": d["unlocks"],
            "drift_minutes": round(sum(v for k, v in d["by_category"].items() if k in drift_cats) / 60.0, 1),
            "productive_minutes": round(sum(v for k, v in d["by_category"].items() if k in prod_cats) / 60.0, 1),
            "comms_minutes": round(d["by_category"].get("comms", 0.0) / 60.0, 1),
            "by_category_minutes": {k: round(v / 60.0, 1) for k, v in d["by_category"].most_common()},
            "top_apps": [
                {"app": app, "minutes": round(v / 60.0, 1)}
                for app, v in d["by_app"].most_common(10)
            ],
        }

    top_apps_all = sorted(by_app.items(), key=lambda kv: kv[1], reverse=True)[:15]
    return {
        "window": window_label,
        "available": len(raw) > 0,
        "profile_filter": profile_filter,
        "total_screen_minutes": round(total_sec / 60.0, 1),
        "total_unlocks": sum(d["unlocks"] for d in by_profile.values()),
        "by_profile": prof_out,
        "by_category_minutes": {k: round(v / 60.0, 1) for k, v in by_category.most_common()},
        "top_apps": [
            {
                "profile": prof,
                "app": label,
                "package": pkg,
                "category": classify_mobile_app(pkg, label, cat_cfg),
                "minutes": round(sec / 60.0, 1),
            }
            for (prof, label, pkg), sec in top_apps_all
        ],
        "hourly": [
            {
                "hour": hk,
                "personal_minutes": round(v["personal_sec"] / 60.0, 1),
                "work_minutes": round(v["work_sec"] / 60.0, 1),
            }
            for hk, v in sorted(hourly.items())
        ],
    }


def render_mobile_markdown(data: dict[str, Any]) -> str:
    lines = [f"# Mobile Telemetry ({data['window']})"]
    if not data.get("available"):
        lines.append("_No mobile app events synced in this window yet._")
        return "\n".join(lines)

    p = data["by_profile"]["personal"]
    w = data["by_profile"]["work"]
    lines += [
        f"- **Total screen time:** {data['total_screen_minutes']}m ({data['total_unlocks']} unlocks)",
        f"- **Work profile:** {w['screen_minutes']}m ({w['unlocks']} unlocks | prod {w['productive_minutes']}m, comms {w['comms_minutes']}m, drift {w['drift_minutes']}m)",
        f"- **Personal profile:** {p['screen_minutes']}m ({p['unlocks']} unlocks | prod {p['productive_minutes']}m, comms {p['comms_minutes']}m, drift {p['drift_minutes']}m)",
        "",
        "## Top Mobile Apps",
        "| Profile | App | Category | Minutes |",
        "| --- | --- | --- | ---: |",
    ]
    for a in data.get("top_apps") or []:
        lines.append(f"| `{a['profile']}` | {a['app']} | `{a['category']}` | {a['minutes']}m |")
    return "\n".join(lines)


def compute_venue_analytics(
    start: datetime,
    end: datetime,
    window_label: str,
    desktop_raw: dict[str, Any],
    t3: dict[str, Any],
    cat_cfg: dict[str, Any],
    db_path: Path = mobile_sync.DEFAULT_MOBILE_DB,
) -> dict[str, Any]:
    """Join location segments (venues & commutes) with desktop, evdev, T3, and dual-profile mobile productivity."""
    s_ts = start.timestamp()
    e_ts = end.timestamp()
    loc_segs = mobile_sync.load_location_segments(s_ts, e_ts, db_path=db_path)
    mob_events = mobile_sync.load_mobile_app_events(s_ts, e_ts, db_path=db_path)

    desk_segs = desktop_raw.get("segments") or []
    input_evs = desktop_raw.get("input_events") or []
    human_msgs = t3.get("_internal", {}).get("human_msgs", []) if t3.get("available") else []

    prod_cats = set(cat_cfg.get("productive_categories") or ["agent-orchestration", "deep-work", "research", "writing"])
    drift_cats = set(cat_cfg.get("drift_categories") or ["drift", "gaming", "off-task"])

    venue_stats: dict[str, dict[str, Any]] = {}
    commutes: list[dict[str, Any]] = []
    timeline: list[dict[str, Any]] = []

    def _ensure_venue(name: str, vtype: str) -> dict[str, Any]:
        if name not in venue_stats:
            venue_stats[name] = {
                "place_name": name,
                "venue_type": vtype,
                "visits": 0,
                "stay_sec": 0.0,
                "desktop_active_sec": 0.0,
                "productive_sec": 0.0,
                "comms_sec": 0.0,
                "drift_sec": 0.0,
                "infra_sec": 0.0,
                "switches": 0,
                "keystrokes": 0,
                "t3_prompts_desktop": 0,
                "t3_prompts_mobile": 0,
                "mobile_work_sec": 0.0,
                "mobile_personal_sec": 0.0,
                "mobile_drift_sec": 0.0,
                "attributed_commute_sec": 0.0,
                "wifi_ssids": set(),
                "lat": None,
                "lon": None,
            }
        return venue_stats[name]

    for seg in loc_segs:
        st = max(s_ts, float(seg["start_ts"]))
        en = min(e_ts, float(seg["end_ts"]))
        dur = max(0.0, en - st)
        if dur < 10.0:
            continue
        kind = str(seg["kind"])

        # Mobile activity inside this location segment.
        mob_work = 0.0
        mob_pers = 0.0
        mob_drift = 0.0
        for mev in mob_events:
            if str(mev.get("event_type") or "app") != "app":
                continue
            pkg = str(mev.get("package_name") or "")
            if pkg.lower() in IGNORED_ANDROID_PACKAGES:
                continue
            ov = _overlap(st, en, float(mev["start_ts"]), float(mev["end_ts"]))
            if ov <= 0:
                continue
            prof = str(mev.get("profile") or "personal").lower()
            if prof == "work":
                mob_work += ov
            else:
                mob_pers += ov
            if classify_mobile_app(pkg, str(mev.get("app_label") or ""), cat_cfg) in drift_cats:
                mob_drift += ov

        # T3 prompts inside this location segment.
        t3_desk = 0
        t3_mob = 0
        for ts, _tid, _tlen, csrc in human_msgs:
            if st <= ts <= en:
                if csrc == "mobile":
                    t3_mob += 1
                else:
                    t3_desk += 1

        if kind == "commute":
            c_rec = {
                "start": _fmt_time(st),
                "end": _fmt_time(en),
                "start_ts": st,
                "end_ts": en,
                "duration_minutes": round(dur / 60.0, 1),
                "origin": str(seg.get("origin_place") or ""),
                "destination": str(seg.get("dest_place") or ""),
                "route": f"{seg.get('origin_place') or '?'} -> {seg.get('dest_place') or '?'}",
                "mode": str(seg.get("commute_mode") or "unknown"),
                "distance_km": round(float(seg.get("distance_m") or 0.0) / 1000.0, 2),
                "avg_speed_kmh": round(float(seg.get("avg_speed_mps") or 0.0) * 3.6, 1),
                "mobile_work_minutes": round(mob_work / 60.0, 1),
                "mobile_personal_minutes": round(mob_pers / 60.0, 1),
                "t3_mobile_prompts": t3_mob,
            }
            commutes.append(c_rec)
            timeline.append({
                "kind": "commute",
                "start": c_rec["start"],
                "end": c_rec["end"],
                "duration_minutes": c_rec["duration_minutes"],
                "label": str(seg["place_name"]),
                "mode": c_rec["mode"],
                "distance_km": c_rec["distance_km"],
            })
            continue

        # Venue stay.
        name = str(seg["place_name"])
        vtype = str(seg.get("venue_type") or "other")
        vs = _ensure_venue(name, vtype)
        vs["visits"] += 1
        vs["stay_sec"] += dur
        vs["mobile_work_sec"] += mob_work
        vs["mobile_personal_sec"] += mob_pers
        vs["mobile_drift_sec"] += mob_drift
        vs["t3_prompts_desktop"] += t3_desk
        vs["t3_prompts_mobile"] += t3_mob
        if seg.get("wifi_ssid"):
            vs["wifi_ssids"].add(str(seg["wifi_ssid"]))
        if vs["lat"] is None and seg.get("lat") is not None:
            vs["lat"] = float(seg["lat"])
            vs["lon"] = float(seg["lon"])

        # Desktop activity overlapping this venue stay.
        prev_app = None
        seg_desk_sec = 0.0
        seg_prod_sec = 0.0
        for ds in desk_segs:
            ov = _overlap(st, en, float(ds["s"]), float(ds["e"]))
            if ov <= 0:
                continue
            cat = str(ds.get("category") or ds.get("cat") or "other")
            seg_desk_sec += ov
            vs["desktop_active_sec"] += ov
            if cat in prod_cats:
                seg_prod_sec += ov
                vs["productive_sec"] += ov
            elif cat in drift_cats:
                vs["drift_sec"] += ov
            elif cat == "comms":
                vs["comms_sec"] += ov
            elif cat == "infra-overhead":
                vs["infra_sec"] += ov
            app = str(ds.get("app") or "")
            if prev_app is not None and app != prev_app:
                vs["switches"] += 1
            prev_app = app

        # Evdev keystrokes inside this venue stay.
        for is_s, is_e, idata in input_evs:
            if is_e < st or is_s > en:
                continue
            span = max(1.0, is_e - is_s)
            ov = _overlap(st, en, is_s, is_e)
            if ov > 0:
                keys = int(idata.get("presses") or idata.get("keystrokes") or 0)
                vs["keystrokes"] += int(round(keys * (ov / span)))

        timeline.append({
            "kind": "venue",
            "start": _fmt_time(st),
            "end": _fmt_time(en),
            "duration_minutes": round(dur / 60.0, 1),
            "place_name": name,
            "venue_type": vtype,
            "desktop_active_minutes": round(seg_desk_sec / 60.0, 1),
            "productive_minutes": round(seg_prod_sec / 60.0, 1),
            "mobile_minutes": round((mob_work + mob_pers) / 60.0, 1),
        })

    # Attribute commute overhead to non-home destination/origin venues so Ben can compare net yield.
    for c in commutes:
        c_sec = c["duration_minutes"] * 60.0
        orig = c["origin"]
        dest = c["destination"]
        orig_is_home = orig in venue_stats and venue_stats[orig]["venue_type"] == "home"
        dest_is_home = dest in venue_stats and venue_stats[dest]["venue_type"] == "home"
        if dest in venue_stats and not dest_is_home and (orig_is_home or orig not in venue_stats):
            venue_stats[dest]["attributed_commute_sec"] += c_sec
        elif orig in venue_stats and not orig_is_home and (dest_is_home or dest not in venue_stats):
            venue_stats[orig]["attributed_commute_sec"] += c_sec
        else:
            if orig in venue_stats and not orig_is_home:
                venue_stats[orig]["attributed_commute_sec"] += c_sec * 0.5
            if dest in venue_stats and not dest_is_home:
                venue_stats[dest]["attributed_commute_sec"] += c_sec * 0.5

    venues_out = []
    for vs in sorted(venue_stats.values(), key=lambda x: x["stay_sec"], reverse=True):
        desk_sec = vs["desktop_active_sec"]
        stay_sec = vs["stay_sec"]
        prod_pct = round(100.0 * vs["productive_sec"] / desk_sec, 1) if desk_sec > 0 else 0.0
        drift_pct = round(100.0 * vs["drift_sec"] / desk_sec, 1) if desk_sec > 0 else 0.0
        kpm = round(vs["keystrokes"] / (desk_sec / 60.0), 1) if desk_sec >= 60.0 else 0.0
        switches_hr = round(vs["switches"] / (desk_sec / 3600.0), 1) if desk_sec >= 300.0 else 0.0
        denom = desk_sec + vs["attributed_commute_sec"]
        net_yield_pct = round(100.0 * vs["productive_sec"] / denom, 1) if denom > 0 else 0.0

        venues_out.append({
            "place_name": vs["place_name"],
            "venue_type": vs["venue_type"],
            "visits": vs["visits"],
            "stay_minutes": round(stay_sec / 60.0, 1),
            "desktop_active_minutes": round(desk_sec / 60.0, 1),
            "productive_minutes": round(vs["productive_sec"] / 60.0, 1),
            "productive_pct": prod_pct,
            "drift_minutes": round(vs["drift_sec"] / 60.0, 1),
            "drift_pct": drift_pct,
            "comms_minutes": round(vs["comms_sec"] / 60.0, 1),
            "switches_per_hour": switches_hr,
            "kpm": kpm,
            "t3_prompts": vs["t3_prompts_desktop"] + vs["t3_prompts_mobile"],
            "t3_prompts_desktop": vs["t3_prompts_desktop"],
            "t3_prompts_mobile": vs["t3_prompts_mobile"],
            "mobile_work_minutes": round(vs["mobile_work_sec"] / 60.0, 1),
            "mobile_personal_minutes": round(vs["mobile_personal_sec"] / 60.0, 1),
            "mobile_drift_minutes": round(vs["mobile_drift_sec"] / 60.0, 1),
            "attributed_commute_minutes": round(vs["attributed_commute_sec"] / 60.0, 1),
            "net_productive_yield_pct": net_yield_pct,
            "wifi_ssids": sorted(vs["wifi_ssids"]),
            "lat": vs["lat"],
            "lon": vs["lon"],
        })

    # Route & mode rollups for commutes.
    by_mode: dict[str, dict[str, float]] = defaultdict(lambda: {"trips": 0, "minutes": 0.0, "distance_km": 0.0})
    by_route: dict[str, dict[str, float]] = defaultdict(lambda: {"trips": 0, "minutes": 0.0, "distance_km": 0.0})
    for c in commutes:
        m = by_mode[c["mode"]]
        m["trips"] += 1
        m["minutes"] += c["duration_minutes"]
        m["distance_km"] += c["distance_km"]
        rt = by_route[c["route"]]
        rt["trips"] += 1
        rt["minutes"] += c["duration_minutes"]
        rt["distance_km"] += c["distance_km"]

    total_commute_min = round(sum(c["duration_minutes"] for c in commutes), 1)
    total_distance_km = round(sum(c["distance_km"] for c in commutes), 2)

    return {
        "window": window_label,
        "available": len(loc_segs) > 0,
        "venues": venues_out,
        "commute_summary": {
            "total_minutes": total_commute_min,
            "total_trips": len(commutes),
            "total_distance_km": total_distance_km,
            "by_mode": {
                k: {
                    "trips": int(v["trips"]),
                    "minutes": round(v["minutes"], 1),
                    "distance_km": round(v["distance_km"], 2),
                }
                for k, v in sorted(by_mode.items(), key=lambda kv: kv[1]["minutes"], reverse=True)
            },
            "by_route": [
                {
                    "route": rk,
                    "trips": int(v["trips"]),
                    "total_minutes": round(v["minutes"], 1),
                    "avg_minutes": round(v["minutes"] / v["trips"], 1) if v["trips"] else 0.0,
                    "distance_km": round(v["distance_km"], 2),
                }
                for rk, v in sorted(by_route.items(), key=lambda kv: kv[1]["minutes"], reverse=True)
            ],
            "trips": commutes,
        },
        "timeline": timeline,
    }


def render_venues_markdown(data: dict[str, Any]) -> str:
    lines = [f"# Venues, Commutes & Productivity ({data['window']})"]
    if not data.get("available"):
        lines.append("_No location segments synced in this window yet._")
        return "\n".join(lines)

    cs = data["commute_summary"]
    lines += [
        f"- **Commuting:** {cs['total_minutes']}m across {cs['total_trips']} trips ({cs['total_distance_km']} km)",
        "",
        "## Productivity by Venue",
        "| Venue | Type | Visits | Stay | Desk | Prod % | Drift % | Net Yield % (incl. travel) | T3 Prompts | Mobile (W/P) | Travel |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for v in data["venues"]:
        lines.append(
            f"| {v['place_name']} | `{v['venue_type']}` | {v['visits']} | {v['stay_minutes']}m | "
            f"{v['desktop_active_minutes']}m | {v['productive_pct']}% | {v['drift_pct']}% | "
            f"{v['net_productive_yield_pct']}% | {v['t3_prompts']} | "
            f"{v['mobile_work_minutes']}m/{v['mobile_personal_minutes']}m | {v['attributed_commute_minutes']}m |"
        )

    if cs["by_route"]:
        lines += [
            "",
            "## Commute Routes",
            "| Route | Trips | Avg | Total | Distance |",
            "| --- | ---: | ---: | ---: | ---: |",
        ]
        for r in cs["by_route"]:
            lines.append(f"| {r['route']} | {r['trips']} | {r['avg_minutes']}m | {r['total_minutes']}m | {r['distance_km']} km |")

    return "\n".join(lines)


def annotate_gap(
    gs: float,
    ge: float,
    loc_segs: list[dict[str, Any]],
    mob_events: list[dict[str, Any]],
) -> dict[str, Any]:
    """Summarize location/commute and dual-profile mobile activity inside a desktop AFK/away gap."""
    locs: list[str] = []
    has_commute = False
    for seg in loc_segs:
        ov = _overlap(gs, ge, float(seg["start_ts"]), float(seg["end_ts"]))
        if ov < 60.0:
            continue
        mins = round(ov / 60.0, 1)
        if seg["kind"] == "commute":
            has_commute = True
            mode = seg.get("commute_mode") or "travel"
            locs.append(f"{seg['place_name']} ({mins}m, {mode})")
        else:
            locs.append(f"At {seg['place_name']} ({mins}m)")

    mob_work = 0.0
    mob_pers = 0.0
    apps: Counter = Counter()
    for mev in mob_events:
        if str(mev.get("event_type") or "app") != "app":
            continue
        pkg = str(mev.get("package_name") or "")
        if pkg.lower() in IGNORED_ANDROID_PACKAGES:
            continue
        ov = _overlap(gs, ge, float(mev["start_ts"]), float(mev["end_ts"]))
        if ov < 5.0:
            continue
        prof = str(mev.get("profile") or "personal").lower()
        if prof == "work":
            mob_work += ov
        else:
            mob_pers += ov
        lbl = str(mev.get("app_label") or pkg)
        apps[f"{lbl} ({prof[0]})"] += ov

    return {
        "location_context": locs,
        "has_commute": has_commute,
        "mobile_work_minutes": round(mob_work / 60.0, 1),
        "mobile_personal_minutes": round(mob_pers / 60.0, 1),
        "mobile_top_apps": [f"{a} {round(s / 60.0, 1)}m" for a, s in apps.most_common(4)],
    }
