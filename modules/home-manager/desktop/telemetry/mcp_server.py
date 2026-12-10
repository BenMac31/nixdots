#!/usr/bin/env python3
"""Local stdio MCP server exposing personal ADHD telemetry, T3 Code metrics, and v2 goal-aware audits."""

from __future__ import annotations

import json
import os
import subprocess
import sys


TELEM_BIN = os.environ.get("TELEM_BIN", "telem")

WINDOW_PROPS = {
    "today": {"type": "boolean", "description": "Today's waking workday (default 5:00 AM local to now)."},
    "yesterday": {"type": "boolean", "description": "Yesterday's full waking workday (5:00 AM to 5:00 AM local)."},
    "days": {"type": "integer", "description": "Last N waking days including today (e.g. 7 for last week)."},
    "hours": {"type": "number", "description": "Last H hours (e.g. 4 for the last 4 hours)."},
    "since": {"type": "string", "description": "Start date (YYYY-MM-DD) or ISO timestamp."},
    "until": {"type": "string", "description": "End date (YYYY-MM-DD) or ISO timestamp."},
    "day_start_hour": {"type": "integer", "description": "Local waking-day start hour 0-23 (default 5 for 5:00 AM)."},
    "midnight": {"type": "boolean", "description": "Shortcut for day_start_hour=0 (midnight boundary)."},
}

TOOLS = [
    {
        "name": "telemetry_status",
        "description": "Check health of local ActivityWatch server, all v2 collector buckets (including T3 renderer hook, input cadence, terminal), triage DB, and T3 Code statev2.sqlite.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "telemetry_audit",
        "description": (
            "v2 Strategic Productivity Audit: measures TRUE human time (composing/reading/reviewing/waiting, "
            "never inflated by background agent compute) across 5 goal-aware buckets (critical, enabling, tangential, "
            "off-task, drift), ranks top work units (T3 threads + standalone Claude/Codex CLI sessions + terminal/browser blocks) "
            "by human cost & attention tax, compares inputs vs. external outputs (ben-comms-hub outbound sent/replies + git commits), "
            "and identifies top drift triggers."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **WINDOW_PROPS,
                "no_llm": {"type": "boolean", "description": "Skip Tier 2 LLM triage and use cached/deterministic rules only."},
                "format": {"type": "string", "enum": ["markdown", "json"], "description": "Output format (default json)."},
            },
        },
    },
    {
        "name": "telemetry_tag",
        "description": (
            "Persist a manual strategic triage override for a work unit ID (e.g. 't3:<thread_id>' or 'cli:claude:<session_id>') "
            "into triage.sqlite. Overrides immediately update audits and calibrate future LLM triage."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "unit_id": {"type": "string", "description": "Work unit ID from telemetry_audit (e.g. t3:<id>, cli:claude:<id>)."},
                "bucket": {"type": "string", "enum": ["critical", "enabling", "tangential", "off-task", "drift"]},
                "note": {"type": "string", "description": "Optional reason/calibration note."},
            },
            "required": ["unit_id", "bucket"],
        },
    },
    {
        "name": "telemetry_summary",
        "description": (
            "Unified personal ADHD telemetry summary combining desktop windows, browser domains, terminal repos, "
            "calls/media, context-switch rate, focus streaks, drift episodes, and T3 Code productivity & correlation."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **WINDOW_PROPS,
                "project": {"type": "string", "description": "Optional T3 project title substring filter."},
                "format": {"type": "string", "enum": ["markdown", "json"], "description": "Output format (default json)."},
            },
        },
    },
    {
        "name": "telemetry_t3_metrics",
        "description": (
            "Deep T3 Code productivity metrics from local statev2.sqlite: human prompts, active hours, "
            "agent-minutes, exact peak & average agent concurrency multiplier, human-in-the-loop response latency, "
            "live waiting inbox threads, per-project & per-model breakdowns, PRs linked, and hourly profile."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **WINDOW_PROPS,
                "project": {"type": "string", "description": "Optional project title substring filter."},
                "format": {"type": "string", "enum": ["markdown", "json"], "description": "Output format (default json)."},
            },
        },
    },
    {
        "name": "telemetry_correlate",
        "description": (
            "Cross-correlate T3 Code runs with desktop/browser/Pomodoro telemetry: what screen categories you spent "
            "time in while agents were running, where you were when runs completed, return-to-T3 latency, and Pomodoro alignment."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **WINDOW_PROPS,
                "project": {"type": "string", "description": "Optional project title substring filter."},
            },
        },
    },
    {
        "name": "telemetry_timeline",
        "description": "Noise-filtered chronological activity blocks across apps, browser domains, terminal repos, calls, and personal markers.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **WINDOW_PROPS,
                "min_seconds": {"type": "number", "description": "Drop blocks shorter than this many seconds (default 30)."},
            },
        },
    },
    {
        "name": "telemetry_drift",
        "description": (
            "List unplanned drift/off-task episodes, what activity immediately preceded each drift, whether a T3 agent "
            "was running at drift start, and high-frequency context-switch ping-pong bursts."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **WINDOW_PROPS,
                "min_minutes": {"type": "number", "description": "Minimum drift episode duration in minutes (default 5)."},
            },
        },
    },
    {
        "name": "telemetry_packet",
        "description": (
            "Single-call comprehensive telemetry bundle combining strategic audit (with wall-clock reconciliation), "
            "hourly activity/evdev/T3/Comms table, >15m gaps + calendar mic-check + suggested gap questions, "
            "detailed Comms Hub breakdown, markers, and T3 summary. Start daily reviews with this + telemetry_slices."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **WINDOW_PROPS,
                "no_llm": {"type": "boolean", "description": "Skip Tier 2 LLM triage inside audit."},
                "min_gap_minutes": {"type": "number", "description": "Minimum AFK/sensor gap duration in minutes (default 15)."},
                "format": {"type": "string", "enum": ["markdown", "json"], "description": "Output format (default json)."},
            },
        },
    },
    {
        "name": "telemetry_slices",
        "description": (
            "Export N chronological Markdown slice files interleaving T3 top-level user+assistant transcripts, "
            "5-minute ActivityWatch + evdev input cadence blocks, Comms Hub events, and markers. "
            "Returns a manifest of file paths ready to hand directly to parallel worker delegates."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **WINDOW_PROPS,
                "out": {"type": "string", "description": "Output directory path (default /tmp/telem-slices)."},
                "n": {"type": "integer", "description": "Number of chronological slices (default 4)."},
                "max_chars": {"type": "integer", "description": "Max characters per T3 message excerpt (default 1200)."},
            },
        },
    },
    {
        "name": "telemetry_hourly",
        "description": (
            "Unified hourly table joining desktop active minutes, evdev keystrokes/kpm/clicks, "
            "T3 human prompts (desktop vs mobile), T3 agent minutes, and Comms Hub drafts created/sent/scheduled/rejected."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **WINDOW_PROPS,
                "format": {"type": "string", "enum": ["markdown", "json"], "description": "Output format (default json)."},
            },
        },
    },
    {
        "name": "telemetry_gaps",
        "description": (
            "Detect every >15m AFK/locked/sleep/sensor-gap block, cross-check calendar events against laptop mic activity "
            "(flagging no_mic_detected), list mobile T3 prompts inside AFK gaps, list markers, and emit suggested batched questions."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **WINDOW_PROPS,
                "min_minutes": {"type": "number", "description": "Minimum gap duration in minutes (default 15)."},
                "format": {"type": "string", "enum": ["markdown", "json"], "description": "Output format (default json)."},
            },
        },
    },
    {
        "name": "telemetry_comms",
        "description": (
            "Detailed Comms Hub breakdown: outbound drafts by status (sent/scheduled/rejected/pending_approval), "
            "hourly draft creation/send curve, outbound raw_events grouped by recipient domain (prospect vs vendor/ops vs internal), "
            "inbound counts, and calendar events."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **WINDOW_PROPS,
                "format": {"type": "string", "enum": ["markdown", "json"], "description": "Output format (default json)."},
            },
        },
    },
    {
        "name": "telemetry_mark",
        "description": "Log a lightweight timestamped personal marker (e.g. tag='meds', 'wake', 'sleep', 'caffeine', 'meal', 'side-effect', 'p0', 'outreach-manual') with optional note and optional backdated PT timestamp, or list markers.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tag": {"type": "string", "description": "Short tag (e.g. meds, wake, sleep, caffeine, meal, side-effect, p0, outreach-manual)."},
                "note": {"type": "string", "description": "Optional short note (e.g. 'adderall-ir 10mg', 'espresso', 'protein', '7.5h', 'calm')."},
                "at": {"type": "string", "description": "Optional backdate time in PT (e.g. '9:30am', '13:40', '20m ago', '2026-12-05 14:00')."},
                "list": {"type": "boolean", "description": "List markers instead of logging a new one."},
                "days": {"type": "integer", "description": "Days to include when list=true."},
            },
        },
    },
    {
        "name": "telemetry_meds",
        "description": (
            "Dose-aligned Gaussian pharmacokinetic analysis, within-app confound control, circular-shift permutation "
            "signal-vs-noise testing, focus-guard attempted-switch folding, and multi-week longitudinal tolerance tracking."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **WINDOW_PROPS,
                "drug": {"type": "string", "description": "Optional drug substring filter (e.g. adderall-ir, vyvanse)."},
                "sigma": {"type": "number", "description": "Gaussian smoothing bandwidth in minutes (default 15)."},
                "html_path": {"type": "string", "description": "Optional output path for a printable clinical HTML report."},
                "format": {"type": "string", "enum": ["markdown", "json"], "description": "Output format (default json)."},
            },
        },
    },
    {
        "name": "telemetry_venues",
        "description": (
            "Compare productivity across physical venues (cafes, home, office, coworking) and summarize commutes "
            "(duration, distance, route, mode). Joins location segments with desktop productive/drift %, evdev KPM, "
            "T3 prompts, dual-profile mobile screen time, and net productive yield including commute overhead."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **WINDOW_PROPS,
                "sync": {"type": "boolean", "description": "Sync fresh data from telem-hub before computing."},
                "format": {"type": "string", "enum": ["markdown", "json"], "description": "Output format (default json)."},
            },
        },
    },
    {
        "name": "telemetry_mobile",
        "description": (
            "Mobile phone telemetry across both Work and Personal Android profiles: screen time, unlocks, "
            "category breakdown (productive/comms/drift), top apps per profile, and hourly distribution."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **WINDOW_PROPS,
                "profile": {"type": "string", "enum": ["all", "personal", "work"], "description": "Filter by Android profile (default all)."},
                "sync": {"type": "boolean", "description": "Sync fresh data from telem-hub before computing."},
                "format": {"type": "string", "enum": ["markdown", "json"], "description": "Output format (default json)."},
            },
        },
    },
    {
        "name": "telemetry_place",
        "description": (
            "Manage saved venues (geofences + Wi-Fi BSSID fingerprints) on telem-hub: list places, add/rename a venue "
            "(with optional here=true to attach current laptop Wi-Fi + latest phone GPS), delete a place, or trigger sync."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "add", "delete", "sync", "recompute"], "description": "Action (default list)."},
                "name": {"type": "string", "description": "Venue name (for add) or place ID (for delete)."},
                "venue_type": {"type": "string", "enum": ["home", "office", "cafe", "coworking", "gym", "restaurant", "transit", "errand", "other"]},
                "here": {"type": "boolean", "description": "Attach current laptop Wi-Fi BSSID/SSID and latest phone GPS."},
                "lat": {"type": "number"},
                "lon": {"type": "number"},
                "radius": {"type": "number", "description": "Geofence radius in meters (default 65)."},
                "bssid": {"type": "string", "description": "Optional Wi-Fi BSSID MAC address."},
                "ssid": {"type": "string", "description": "Optional non-generic Wi-Fi SSID."},
            },
        },
    },
    {
        "name": "telemetry_sql",
        "description": "Run a read-only SQLite query (SELECT/WITH/PRAGMA) against local T3 Code DB ('t3'), ActivityWatch DB ('aw'), triage DB ('triage'), or synced mobile/venue cache DB ('mobile').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Read-only SQLite SELECT/WITH query."},
                "db": {"type": "string", "enum": ["t3", "aw", "triage", "mobile"], "description": "Target DB: 't3' (default), 'aw', 'triage', or 'mobile'."},
                "limit": {"type": "integer", "description": "Max rows returned (default 100, max 500)."},
            },
            "required": ["query"],
        },
    },
]


def _append_window_args(cmd: list[str], args: dict) -> None:
    if args.get("today"):
        cmd.append("--today")
    if args.get("yesterday"):
        cmd.append("--yesterday")
    if args.get("days") is not None:
        cmd += ["--days", str(int(args["days"]))]
    if args.get("hours") is not None:
        cmd += ["--hours", str(float(args["hours"]))]
    if args.get("since"):
        cmd += ["--since", str(args["since"])]
    if args.get("until"):
        cmd += ["--until", str(args["until"])]
    if args.get("day_start_hour") is not None:
        cmd += ["--day-start-hour", str(int(args["day_start_hour"]))]
    if args.get("midnight"):
        cmd.append("--midnight")


def run_telem(args_list: list[str], timeout: int = 60) -> tuple[int, str, str]:
    proc = subprocess.run(
        [TELEM_BIN, *args_list],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return proc.returncode, proc.stdout, proc.stderr


def call_tool(name: str, args: dict) -> dict:
    if name == "telemetry_status":
        cmd = ["status", "--json"]
    elif name == "telemetry_audit":
        cmd = ["audit"]
        _append_window_args(cmd, args)
        if args.get("no_llm"):
            cmd.append("--no-llm")
        if args.get("format", "json") == "json":
            cmd.append("--json")
    elif name == "telemetry_tag":
        cmd = ["tag", "--json", str(args["unit_id"]), str(args["bucket"])]
        if args.get("note"):
            cmd.append(str(args["note"]))
    elif name == "telemetry_summary":
        cmd = ["summary"]
        _append_window_args(cmd, args)
        if args.get("project"):
            cmd += ["--project", str(args["project"])]
        if args.get("format", "json") == "json":
            cmd.append("--json")
    elif name == "telemetry_t3_metrics":
        cmd = ["t3"]
        _append_window_args(cmd, args)
        if args.get("project"):
            cmd += ["--project", str(args["project"])]
        if args.get("format", "json") == "json":
            cmd.append("--json")
    elif name == "telemetry_correlate":
        cmd = ["correlate"]
        _append_window_args(cmd, args)
        if args.get("project"):
            cmd += ["--project", str(args["project"])]
    elif name == "telemetry_timeline":
        cmd = ["timeline", "--json"]
        _append_window_args(cmd, args)
        if args.get("min_seconds") is not None:
            cmd += ["--min-seconds", str(float(args["min_seconds"]))]
    elif name == "telemetry_drift":
        cmd = ["drift", "--json"]
        _append_window_args(cmd, args)
        if args.get("min_minutes") is not None:
            cmd += ["--min-minutes", str(float(args["min_minutes"]))]
    elif name == "telemetry_packet":
        cmd = ["packet"]
        _append_window_args(cmd, args)
        if args.get("no_llm"):
            cmd.append("--no-llm")
        if args.get("min_gap_minutes") is not None:
            cmd += ["--min-gap-minutes", str(float(args["min_gap_minutes"]))]
        if args.get("format", "json") == "json":
            cmd.append("--json")
    elif name == "telemetry_slices":
        cmd = ["slices", "--json"]
        _append_window_args(cmd, args)
        if args.get("out"):
            cmd += ["--out", str(args["out"])]
        if args.get("n") is not None:
            cmd += ["--n", str(int(args["n"]))]
        if args.get("max_chars") is not None:
            cmd += ["--max-chars", str(int(args["max_chars"]))]
    elif name == "telemetry_hourly":
        cmd = ["hourly"]
        _append_window_args(cmd, args)
        if args.get("format", "json") == "json":
            cmd.append("--json")
    elif name == "telemetry_gaps":
        cmd = ["gaps"]
        _append_window_args(cmd, args)
        if args.get("min_minutes") is not None:
            cmd += ["--min-minutes", str(float(args["min_minutes"]))]
        if args.get("format", "json") == "json":
            cmd.append("--json")
    elif name == "telemetry_comms":
        cmd = ["comms"]
        _append_window_args(cmd, args)
        if args.get("format", "json") == "json":
            cmd.append("--json")
    elif name == "telemetry_mark":
        if args.get("list"):
            cmd = ["mark", "--list", "--json"]
            if args.get("days") is not None:
                cmd += ["--days", str(int(args["days"]))]
        else:
            if not args.get("tag"):
                return {"isError": True, "content": [{"type": "text", "text": "telemetry_mark requires tag unless list=true"}]}
            cmd = ["mark", "--json", str(args["tag"])]
            if args.get("note"):
                cmd.append(str(args["note"]))
            if args.get("at"):
                cmd += ["--at", str(args["at"])]
    elif name == "telemetry_meds":
        cmd = ["meds"]
        _append_window_args(cmd, args)
        if args.get("drug"):
            cmd += ["--drug", str(args["drug"])]
        if args.get("sigma") is not None:
            cmd += ["--sigma", str(float(args["sigma"]))]
        if args.get("html_path"):
            cmd += ["--html", str(args["html_path"])]
        if args.get("format", "json") == "json":
            cmd.append("--json")
    elif name == "telemetry_venues":
        cmd = ["venues"]
        _append_window_args(cmd, args)
        if args.get("sync"):
            cmd.append("--sync")
        if args.get("format", "json") == "json":
            cmd.append("--json")
    elif name == "telemetry_mobile":
        cmd = ["mobile"]
        _append_window_args(cmd, args)
        if args.get("profile"):
            cmd += ["--profile", str(args["profile"])]
        if args.get("sync"):
            cmd.append("--sync")
        if args.get("format", "json") == "json":
            cmd.append("--json")
    elif name == "telemetry_place":
        action = str(args.get("action") or "list")
        cmd = ["place", action, "--json"]
        if args.get("name"):
            cmd.append(str(args["name"]))
        if args.get("venue_type"):
            cmd += ["--type", str(args["venue_type"])]
        if args.get("here"):
            cmd.append("--here")
        if args.get("lat") is not None:
            cmd += ["--lat", str(float(args["lat"]))]
        if args.get("lon") is not None:
            cmd += ["--lon", str(float(args["lon"]))]
        if args.get("radius") is not None:
            cmd += ["--radius", str(float(args["radius"]))]
        if args.get("bssid"):
            cmd += ["--bssid", str(args["bssid"])]
        if args.get("ssid"):
            cmd += ["--ssid", str(args["ssid"])]
    elif name == "telemetry_sql":
        limit = min(500, max(1, int(args.get("limit") or 100)))
        cmd = ["sql", str(args["query"]), "--db", str(args.get("db") or "t3"), "--limit", str(limit)]
    else:
        return {"isError": True, "content": [{"type": "text", "text": f"Unknown tool: {name}"}]}

    rc, out, err = run_telem(cmd)
    if rc != 0:
        return {"isError": True, "content": [{"type": "text", "text": f"telem failed (rc={rc}):\n{err}\n{out}"}]}
    return {"content": [{"type": "text", "text": out}]}


def respond(req_id, result=None, error=None) -> None:
    msg = {"jsonrpc": "2.0", "id": req_id}
    if error is not None:
        msg["error"] = error
    else:
        msg["result"] = result
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def main() -> int:
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        req_id = req.get("id")
        method = req.get("method")
        if method == "initialize":
            respond(
                req_id,
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "telemetry", "version": "0.2.0"},
                },
            )
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            respond(req_id, {"tools": TOOLS})
        elif method == "tools/call":
            params = req.get("params") or {}
            try:
                res = call_tool(params.get("name", ""), params.get("arguments") or {})
                respond(req_id, res)
            except Exception as exc:
                respond(req_id, {"isError": True, "content": [{"type": "text", "text": str(exc)}]})
        elif req_id is not None:
            respond(req_id, error={"code": -32601, "message": f"Method not found: {method}"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
