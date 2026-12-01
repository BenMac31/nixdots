#!/usr/bin/env python3
"""Local stdio MCP server exposing personal ADHD telemetry and T3 Code productivity metrics."""

from __future__ import annotations

import json
import os
import subprocess
import sys


TELEM_BIN = os.environ.get("TELEM_BIN", "telem")

WINDOW_PROPS = {
    "today": {"type": "boolean", "description": "Today (local midnight to now). Default when no other window is given."},
    "yesterday": {"type": "boolean", "description": "Yesterday (full local day)."},
    "days": {"type": "integer", "description": "Last N calendar days including today (e.g. 7 for last week)."},
    "hours": {"type": "number", "description": "Last H hours (e.g. 4 for the last 4 hours)."},
    "since": {"type": "string", "description": "Start date (YYYY-MM-DD) or ISO timestamp."},
    "until": {"type": "string", "description": "End date (YYYY-MM-DD) or ISO timestamp."},
}

TOOLS = [
    {
        "name": "telemetry_status",
        "description": "Check health of local ActivityWatch server, active collector buckets, and T3 Code statev2.sqlite.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "telemetry_summary",
        "description": (
            "Unified personal ADHD telemetry summary combining desktop windows, browser domains, calls/media, "
            "context-switch rate, focus streaks, drift episodes, and T3 Code productivity & correlation."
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
        "description": "Noise-filtered chronological activity blocks across apps, browser domains, calls, and personal markers.",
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
            "List unplanned drift/gaming episodes, what activity immediately preceded each drift, whether a T3 agent "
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
        "description": "Run a read-only SQLite query (SELECT/WITH/PRAGMA) against local T3 Code DB ('t3') or ActivityWatch DB ('aw').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Read-only SQLite SELECT/WITH query."},
                "db": {"type": "string", "enum": ["t3", "aw"], "description": "Target DB: 't3' (default) or 'aw'."},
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


def run_telem(args_list: list[str], timeout: int = 30) -> tuple[int, str, str]:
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
                    "serverInfo": {"name": "telemetry", "version": "0.1.0"},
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
