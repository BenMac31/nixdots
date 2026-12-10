#!/usr/bin/env python3
"""Dose-aligned pharmacokinetic (PK) timeline summary for telem-hub.

Mirrors the exact formulation windows, drug aliases, and 5:00 AM PT waking-day
boundary from `meds_pk.py` so Grail Desktop & Mobile render the same onset/peak/
trough bands that `telem meds` analyzes.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from typing import Any
from zoneinfo import ZoneInfo

PT_TZ = ZoneInfo("America/Los_Angeles")
WAKING_DAY_START_HOUR = 5
DEFAULT_LATEST_SAFE_DOSE_HOUR = 17  # 5:00 PM PT
DEFAULT_IR_REDOSE_MINUTES = 210     # 3.5 hours

# Exact windows from meds_pk.py: (onset_end, peak_start, peak_end, trough_start, trough_end) in minutes.
FORMULATION_WINDOWS: dict[str, tuple[float, float, float, float, float]] = {
    "ir": (20.0, 20.0, 150.0, 160.0, 270.0),
    "xr": (45.0, 45.0, 360.0, 420.0, 660.0),
    "vyvanse": (60.0, 60.0, 480.0, 540.0, 780.0),
    "methylphenidate-ir": (20.0, 20.0, 150.0, 160.0, 270.0),
    "methylphenidate-xr": (45.0, 45.0, 360.0, 420.0, 660.0),
    "non-stimulant": (0.0, 0.0, 720.0, 720.0, 1440.0),
}

DRUG_ALIASES: list[tuple[re.Pattern[str], str, str]] = [
    (re.compile(r"\b(vyvanse|lisdexamfetamine)\b", re.I), "vyvanse", "vyvanse"),
    (re.compile(r"\b(adderall[\s_-]*xr|addy[\s_-]*xr|mixed[\s_-]*amp[\s_-]*xr)\b", re.I), "adderall-xr", "xr"),
    (re.compile(r"\b(mydayis)\b", re.I), "mydayis", "xr"),
    (re.compile(r"\b(concerta|focalin[\s_-]*xr|ritalin[\s_-]*la|methylphenidate[\s_-]*xr)\b", re.I), "methylphenidate-xr", "methylphenidate-xr"),
    (re.compile(r"\b(ritalin|focalin|methylphenidate)\b", re.I), "methylphenidate-ir", "methylphenidate-ir"),
    (re.compile(r"\b(strattera|atomoxetine|qelbree|guanfacine|intuniv|wellbutrin|bupropion)\b", re.I), "non-stimulant", "non-stimulant"),
    (re.compile(r"\b(adderall[\s_-]*ir|adderall|addy|boost)\b", re.I), "adderall-ir", "ir"),
]

MG_RE = re.compile(r"(\d+(?:\.\d+)?)\s*mg\b", re.I)


def waking_day_key(ts: float, day_start_hour: int = WAKING_DAY_START_HOUR) -> str:
    local = datetime.fromtimestamp(ts, tz=PT_TZ)
    if local.hour < day_start_hour:
        local = local - timedelta(days=1)
    return local.strftime("%Y-%m-%d")


def waking_day_bounds(day_key: str, day_start_hour: int = WAKING_DAY_START_HOUR) -> tuple[float, float]:
    y, m, d = (int(x) for x in day_key.split("-"))
    start = datetime(y, m, d, day_start_hour, 0, 0, tzinfo=PT_TZ)
    end = start + timedelta(days=1)
    return start.timestamp(), end.timestamp()


def parse_meds_note(note: str) -> dict[str, Any]:
    drug = ""
    formulation = ""
    for pat, norm_drug, norm_form in DRUG_ALIASES:
        if pat.search(note):
            drug = norm_drug
            formulation = norm_form
            break
    if not drug:
        drug = "adderall-ir"
    if not formulation:
        formulation = "ir"
    dose_mg: float | None = None
    m = MG_RE.search(note)
    if m:
        try:
            dose_mg = float(m.group(1))
        except ValueError:
            dose_mg = None
    confounds: list[str] = []
    if re.search(r"\b(oj|orange juice|vitamin c|acidic|citric)\b", note, re.I):
        confounds.append("acidic")
    if re.search(r"\b(coffee|espresso|caffeine|matcha|energy drink)\b", note, re.I):
        confounds.append("caffeine")
    if re.search(r"\b(empty stomach|fasted)\b", note, re.I):
        confounds.append("empty-stomach")
    if re.search(r"\b(with meal|with food|breakfast|lunch|eggs)\b", note, re.I):
        confounds.append("meal")
    return {
        "drug": drug,
        "formulation": formulation,
        "dose_mg": dose_mg,
        "confounds": confounds,
    }


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def build_pk_day_summary(
    markers: list[dict[str, Any]],
    day_key: str,
    now_ts: float,
    latest_safe_dose_hour: int = DEFAULT_LATEST_SAFE_DOSE_HOUR,
    ir_redose_minutes: int = DEFAULT_IR_REDOSE_MINUTES,
) -> dict[str, Any]:
    y, m, d = (int(x) for x in day_key.split("-"))
    latest_safe_ts = datetime(y, m, d, latest_safe_dose_hour, 0, 0, tzinfo=PT_TZ).timestamp()

    meds = sorted(
        (mk for mk in markers if str(mk.get("tag") or "").lower() == "meds"),
        key=lambda x: float(x.get("ts") or 0.0),
    )

    doses: list[dict[str, Any]] = []
    windows: list[dict[str, Any]] = []

    for idx, mk in enumerate(meds, start=1):
        at_ts = float(mk["ts"])
        note = str(mk.get("note") or "")
        parsed = parse_meds_note(note)
        onset_end, pk_lo, pk_hi, tr_lo, tr_hi = FORMULATION_WINDOWS.get(
            parsed["formulation"], FORMULATION_WINDOWS["ir"]
        )
        onset_end_ts = at_ts + onset_end * 60.0
        peak_start_ts = at_ts + pk_lo * 60.0
        peak_end_ts = at_ts + pk_hi * 60.0
        trough_start_ts = at_ts + tr_lo * 60.0
        trough_end_ts = at_ts + tr_hi * 60.0

        doses.append({
            "marker_uid": str(mk.get("marker_uid") or ""),
            "dose_number": idx,
            "drug": parsed["drug"],
            "formulation": parsed["formulation"],
            "dose_mg": parsed["dose_mg"],
            "at": _iso(at_ts),
            "ts": at_ts,
            "note": note,
            "confounds": parsed["confounds"],
            "onset_end_at": _iso(onset_end_ts),
            "peak_start_at": _iso(peak_start_ts),
            "peak_end_at": _iso(peak_end_ts),
            "trough_start_at": _iso(trough_start_ts),
            "trough_end_at": _iso(trough_end_ts),
        })

        tag = f"{parsed['drug']} {parsed['dose_mg']:g}mg" if parsed["dose_mg"] is not None else parsed["drug"]
        if onset_end_ts > at_ts:
            windows.append({
                "start_at": _iso(at_ts),
                "end_at": _iso(onset_end_ts),
                "phase": "onset",
                "drug": parsed["drug"],
                "dose_mg": parsed["dose_mg"],
                "dose_number": idx,
                "label": f"Dose {idx} onset ({tag})",
            })
        windows.append({
            "start_at": _iso(peak_start_ts),
            "end_at": _iso(peak_end_ts),
            "phase": "peak",
            "drug": parsed["drug"],
            "dose_mg": parsed["dose_mg"],
            "dose_number": idx,
            "label": f"Dose {idx} peak ({tag})",
        })
        windows.append({
            "start_at": _iso(trough_start_ts),
            "end_at": _iso(trough_end_ts),
            "phase": "trough",
            "drug": parsed["drug"],
            "dose_mg": parsed["dose_mg"],
            "dose_number": idx,
            "label": f"Dose {idx} wear-off",
        })

    windows.sort(key=lambda w: w["start_at"])

    current_phase = "none"
    active_dose_number: int | None = None
    if doses:
        prio = {"peak": 3, "onset": 2, "trough": 1}
        best = 0
        for d_row in doses:
            if d_row["ts"] <= now_ts:
                at_ts = d_row["ts"]
                onset_end, pk_lo, pk_hi, tr_lo, tr_hi = FORMULATION_WINDOWS.get(
                    d_row["formulation"], FORMULATION_WINDOWS["ir"]
                )
                elapsed_min = (now_ts - at_ts) / 60.0
                phase = None
                if 0 <= elapsed_min < onset_end:
                    phase = "onset"
                elif pk_lo <= elapsed_min < pk_hi:
                    phase = "peak"
                elif tr_lo <= elapsed_min < tr_hi:
                    phase = "trough"
                if phase and prio[phase] >= best:
                    best = prio[phase]
                    current_phase = phase
                    active_dose_number = d_row["dose_number"]
        if current_phase == "none" and now_ts >= doses[-1]["ts"]:
            current_phase = "worn_off"

    last = doses[-1] if doses else None
    minutes_since_last = max(0, round((now_ts - last["ts"]) / 60.0)) if last else None
    next_redose_at: str | None = None
    if last and last["formulation"] in ("ir", "methylphenidate-ir"):
        cand_ts = last["ts"] + ir_redose_minutes * 60.0
        if cand_ts <= latest_safe_ts:
            next_redose_at = _iso(cand_ts)

    return {
        "day_key": day_key,
        "now": _iso(now_ts),
        "doses": doses,
        "windows": windows,
        "current_phase": current_phase,
        "active_dose_number": active_dose_number,
        "minutes_since_last_dose": minutes_since_last,
        "next_redose_at": next_redose_at,
        "latest_safe_dose_at": _iso(latest_safe_ts),
    }
