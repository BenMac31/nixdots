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
        "name": "telemetry_mark",
        "description": "Log a lightweight timestamped personal marker (e.g. tag='meds', 'stuck', 'walk', 'low-sleep') with optional note.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tag": {"type": "string", "description": "Short tag (e.g. meds, stuck, walk, meeting)."},
                "note": {"type": "string", "description": "Optional short note."},
            },
            "required": ["tag"],
        },
    },
    {
        "name": "telemetry_sql",
        "description": "Run a read-only SQLite query (SELECT/WITH/PRAGMA) against local T3 Code DB ('t3'), ActivityWatch DB ('aw'), or triage DB ('triage').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Read-only SQLite SELECT/WITH query."},
                "db": {"type": "string", "enum": ["t3", "aw", "triage"], "description": "Target DB: 't3' (default), 'aw', or 'triage'."},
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
    elif name == "telemetry_mark":
        cmd = ["mark", "--json", str(args["tag"])]
        if args.get("note"):
            cmd.append(str(args["note"]))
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
