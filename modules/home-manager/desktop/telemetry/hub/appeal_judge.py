#!/usr/bin/env python3
"""Official-CLI Agent Judge & Day Replanner for morning wake-delay appeals.

Instead of a hardcoded single-shot prompt or raw HTTP calls against cliproxy,
this spawns an official Claude Code (`claude`) CLI agent (with official Codex
(`codex exec`) fallback) on ben-comms-hub. The agent inspects Ben's live
calendar, Comms Hub messages/triage/todos, KPIs, Wake Guard history, and
overnight phone-activity telemetry via `wake_agent_cli.py`, makes an un-railed
judgment call, replans `[Auto-Plan]` blocks if approving, and submits its
verdict back into `telem.sqlite`.
"""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from typing import Any, Callable
from zoneinfo import ZoneInfo

import pk_summary
import wake_guard


PT_TZ = ZoneInfo("America/Los_Angeles")
POOL_BASE_URL = os.environ.get("GRAPHIDE_POOL_BASE_URL", "http://127.0.0.1:8317").rstrip("/")
POOL_KEY_FILE = Path(os.environ.get("GRAPHIDE_POOL_KEY_FILE", "/etc/comms-hub/secrets/graphide-pool.key"))

DEFAULT_CLAUDE_MODEL = os.environ.get("WAKE_AGENT_CLAUDE_MODEL", "claude-sonnet-5-5")
DEFAULT_CODEX_MODEL = os.environ.get("WAKE_AGENT_CODEX_MODEL", "gpt-6.2-sol")
DEFAULT_AGENT_TIMEOUT_SEC = float(os.environ.get("WAKE_AGENT_TIMEOUT_SEC", "90"))
DEFAULT_LONG_POLL_SEC = float(os.environ.get("WAKE_AGENT_WAIT_SEC", "55"))

AGENT_CLI_PATH = Path(__file__).resolve().parent / "wake_agent_cli.py"

_INFLIGHT_LOCK = threading.Lock()
_INFLIGHT_EVENTS: dict[int, threading.Event] = {}


def _read_pool_key(key_file: Path = POOL_KEY_FILE) -> str:
    env_key = os.environ.get("GRAPHIDE_POOL_KEY", "").strip()
    if env_key:
        return env_key
    try:
        if key_file.exists():
            return key_file.read_text(encoding="utf-8").strip()
    except Exception:
        pass
    return ""


def _find_bin(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    home = Path.home()
    for cand in (
        home / ".npm-global" / "bin" / name,
        Path("/home/benadmin/.npm-global/bin") / name,
        Path("/usr/local/bin") / name,
    ):
        if cand.exists() and os.access(cand, os.X_OK):
            return str(cand)
    return None


def _build_agent_prompt(
    appeal_id: int,
    day_key: str,
    now_pt_str: str,
    reason: str,
    requested_minutes: int,
    db_path: str,
) -> str:
    cli = f"{sys.executable} {AGENT_CLI_PATH} --db {db_path}"
    return (
        f"Ben just submitted a morning wake-delay appeal from his ringing Grail Mobile alarm.\n\n"
        f"- Appeal ID: {appeal_id}\n"
        f"- Current time: {now_pt_str} (waking day {day_key})\n"
        f"- Requested delay: {requested_minutes} minutes\n"
        f"- Ben's written reason: {json.dumps(reason)}\n\n"
        f"CONTEXT:\n"
        f"Ben is a startup founder (Graphide) with ADHD who uses a forced-vertical QR alarm + laptop Wake Guard so he does not burn 3 hours every morning. "
        f"When he has a genuine late night (e.g. an event, poker till 2 AM, flight, late customer incident, illness), powering off his phone leads to sleeping until noon with no plan. "
        f"This appeal system exists so he can explain why he wants more sleep and have an honest, high-agency agent judge whether he actually should sleep longer or needs to get up now.\n\n"
        f"YOUR TOOLS (run via Bash):\n"
        f"1. `{cli} snapshot`  (current calendar for today+tomorrow, KPIs, Wake Guard config/override, recent 7d appeals, recent 48h markers, overnight phone activity/quiet gap)\n"
        f"2. `{cli} inbox --limit 15`  (live Comms Hub triage cards, active P0 alarm windows, open work/promises, recent Slack/Discord/email/SMS messages)\n"
        f"3. `{cli} todos --limit 20`  (Ben's live todos)\n"
        f"4. `{cli} search \"<query>\" --limit 8`  (hybrid search across all messages if you want to verify a person, meeting, or last night's context)\n"
        f"5. `{cli} replace-auto-plan --day {day_key} --blocks-json '[{{\"start_pt\":\"HH:MM\",\"end_pt\":\"HH:MM\",\"title\":\"...\",\"description\":\"...\"}}]'`  (replaces ONLY `[Auto-Plan]` blocks on {day_key}; never touches real human meetings)\n"
        f"6. `{cli} submit-verdict --appeal-id {appeal_id} --decision approve|deny --reason \"...\" [--wake-pt HH:MM] [--meds-pt HH:MM] [--checkpoints-pt HH:MM,HH:MM,HH:MM]`\n\n"
        f"HOW TO DECIDE:\n"
        f"- There are NO rigid flowchart rules. Inspect his actual context first (at minimum run `snapshot` and `inbox`; run `search` or `todos` if relevant).\n"
        f"- Weigh real commitments (hard morning meetings, urgent customer/cofounder messages, active P0 windows), actual overnight sleep evidence vs. vague half-asleep rationalization, and recent patterns.\n"
        f"- If he genuinely needs recovery sleep and his morning can absorb it (or a shorter counter-offer fits cleanly before his first real commitment), APPROVE the specific wake time you think is right, replan today's `[Auto-Plan]` blocks cleanly around his real meetings (placing high-leverage KPI sprints in his post-meds focus peak), and call `submit-verdict --decision approve ...`.\n"
        f"- If he needs to get up now (real morning commitment, urgent customer/Dan issue, or pure weak excuse/pattern of dodging alarms), DENY firmly and concisely via `submit-verdict --decision deny --reason \"...\"`.\n"
        f"- Keep `--reason` crisp (1-3 plain sentences, Pacific Time, no em dashes) because it renders directly on his ringing phone screen.\n"
        f"- Be fast (aim to finish in 2-4 tool calls). Always finish by calling `submit-verdict`."
    )


def _prepare_agent_home(db_path: str) -> Path:
    agent_home = Path(db_path).resolve().parent / "agent-home"
    agent_home.mkdir(parents=True, exist_ok=True)
    # Propagate ~/.codex/config.toml into the writable agent home so codex fallback works under ProtectSystem=strict.
    src_codex = Path("/home/benadmin/.codex/config.toml")
    if src_codex.exists():
        dst_dir = agent_home / ".codex"
        dst_dir.mkdir(parents=True, exist_ok=True)
        dst_cfg = dst_dir / "config.toml"
        if not dst_cfg.exists():
            try:
                dst_cfg.write_text(src_codex.read_text(encoding="utf-8"), encoding="utf-8")
            except Exception:
                pass
    return agent_home


def _run_official_claude(prompt: str, pool_key: str, db_path: str, timeout_sec: float) -> dict[str, Any]:
    claude_bin = _find_bin("claude")
    if not claude_bin:
        raise FileNotFoundError("official claude CLI not found")

    agent_home = _prepare_agent_home(db_path)
    env = dict(os.environ)
    env["HOME"] = str(agent_home)
    env["ANTHROPIC_BASE_URL"] = POOL_BASE_URL
    env["ANTHROPIC_API_KEY"] = pool_key
    env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    env["DISABLE_AUTOUPDATER"] = "1"
    # Ensure npm-global bin and python are on PATH.
    extra_path = f"{Path(claude_bin).parent}:{Path(sys.executable).parent}"
    env["PATH"] = f"{extra_path}:{env.get('PATH', '')}"

    cmd = [
        claude_bin,
        "-p",
        prompt,
        "--model",
        DEFAULT_CLAUDE_MODEL,
        "--dangerously-skip-permissions",
        "--output-format",
        "json",
        "--no-session-persistence",
        "--max-turns",
        "10",
    ]
    res = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout_sec,
        env=env,
        cwd="/tmp",
    )
    return {
        "harness": "claude-code",
        "model": DEFAULT_CLAUDE_MODEL,
        "returncode": res.returncode,
        "stdout": res.stdout[-32000:],
        "stderr": res.stderr[-4000:],
    }


def _run_official_codex(prompt: str, pool_key: str, db_path: str, timeout_sec: float) -> dict[str, Any]:
    codex_bin = _find_bin("codex")
    if not codex_bin:
        raise FileNotFoundError("official codex CLI not found")

    agent_home = _prepare_agent_home(db_path)
    env = dict(os.environ)
    env["HOME"] = str(agent_home)
    env["OPENAI_API_KEY"] = pool_key
    extra_path = f"{Path(codex_bin).parent}:{Path(sys.executable).parent}"
    env["PATH"] = f"{extra_path}:{env.get('PATH', '')}"

    cmd = [
        codex_bin,
        "exec",
        "--skip-git-repo-check",
        "--dangerously-bypass-approvals-and-sandbox",
        "--model",
        DEFAULT_CODEX_MODEL,
        prompt,
    ]
    res = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout_sec,
        env=env,
        cwd="/tmp",
    )
    return {
        "harness": "codex-cli",
        "model": DEFAULT_CODEX_MODEL,
        "returncode": res.returncode,
        "stdout": res.stdout[-32000:],
        "stderr": res.stderr[-4000:],
    }


def run_official_agent(
    appeal_id: int,
    day_key: str,
    now_pt_str: str,
    reason: str,
    requested_minutes: int,
    db_path: str,
    timeout_sec: float = DEFAULT_AGENT_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Run the official Claude Code CLI (falling back to official Codex CLI only on startup/crash failure)."""
    pool_key = _read_pool_key()
    if not pool_key:
        raise RuntimeError("missing_graphide_pool_key")

    prompt = _build_agent_prompt(appeal_id, day_key, now_pt_str, reason, requested_minutes, db_path)
    errors: list[str] = []

    for runner in (_run_official_claude, _run_official_codex):
        try:
            result = runner(prompt, pool_key, db_path, timeout_sec)
        except Exception as exc:
            errors.append(f"{runner.__name__}: {exc}")
            continue

        # Check if the agent actually called `submit-verdict`.
        conn = sqlite3.connect(db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute("SELECT status FROM wake_guard_appeals WHERE id = ?", (appeal_id,)).fetchone()
            if row is not None and row["status"] == "completed":
                return result
        finally:
            conn.close()

        errors.append(f"{result['harness']} exited rc={result['returncode']} without calling submit-verdict")

    raise RuntimeError("; ".join(errors) or "official_agent_failed")


def _row_to_response(row: sqlite3.Row) -> dict[str, Any]:
    try:
        plan_blocks = json.loads(row["plan_json"] or "[]")
        if not isinstance(plan_blocks, list):
            plan_blocks = []
    except Exception:
        plan_blocks = []
    try:
        checkpoints_pt = json.loads(row["checkpoints_json"] or "[]")
        if not isinstance(checkpoints_pt, list):
            checkpoints_pt = []
    except Exception:
        checkpoints_pt = []

    status = str(row["status"] or "completed")
    decision = str(row["decision"] or "pending")
    return {
        "ok": True,
        "appeal_id": int(row["id"]),
        "day_key": str(row["day_key"]),
        "status": status,
        "decision": decision,
        "granted_minutes": int(row["granted_minutes"] or 0),
        "verdict_reason": str(row["verdict_reason"] or ""),
        "new_meds_pt": row["new_meds_pt"],
        "new_wake_pt": row["new_wake_pt"],
        "new_checkpoints_pt": checkpoints_pt,
        "plan_blocks": plan_blocks,
        "harness": str(row["harness"] or ""),
        "model": str(row["model"] or ""),
        "requested_at": float(row["requested_at"]),
        "completed_at": float(row["completed_at"]) if row["completed_at"] is not None else None,
    }


def get_appeal(conn: sqlite3.Connection, appeal_id: int, include_transcript: bool = False) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM wake_guard_appeals WHERE id = ?", (appeal_id,)).fetchone()
    if row is None:
        return None
    out = _row_to_response(row)
    if include_transcript:
        out["reason"] = str(row["reason"] or "")
        out["requested_minutes"] = int(row["requested_minutes"] or 0)
        raw_tr = str(row["transcript_json"] or "")
        try:
            out["transcript"] = json.loads(raw_tr) if raw_tr else None
        except Exception:
            out["transcript"] = raw_tr
    return out


def list_appeals(conn: sqlite3.Connection, limit: int = 15, include_transcript: bool = False) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM wake_guard_appeals ORDER BY requested_at DESC LIMIT ?",
        (max(1, min(50, int(limit))),),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = _row_to_response(r)
        item["reason"] = str(r["reason"] or "")
        item["requested_minutes"] = int(r["requested_minutes"] or 0)
        if include_transcript:
            raw_tr = str(r["transcript_json"] or "")
            try:
                item["transcript"] = json.loads(raw_tr) if raw_tr else None
            except Exception:
                item["transcript"] = raw_tr
        out.append(item)
    return out


def _save_agent_metadata(
    db_path: str,
    appeal_id: int,
    harness: str,
    model: str,
    transcript_obj: Any,
    fallback_error: str | None = None,
) -> None:
    conn = sqlite3.connect(db_path, timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT status FROM wake_guard_appeals WHERE id = ?", (appeal_id,)).fetchone()
        tr_json = json.dumps(transcript_obj, ensure_ascii=False)[:48000]
        if row is not None and row["status"] == "completed":
            conn.execute(
                "UPDATE wake_guard_appeals SET harness = ?, model = ?, transcript_json = ? WHERE id = ?",
                (harness, model, tr_json, appeal_id),
            )
        else:
            msg = f"Agent error ({fallback_error or 'no verdict submitted'}). Alarm stays active; try again or get up."
            conn.execute(
                """
                UPDATE wake_guard_appeals
                SET status = 'error',
                    decision = 'deny',
                    granted_minutes = 0,
                    verdict_reason = ?,
                    harness = ?,
                    model = ?,
                    transcript_json = ?,
                    completed_at = ?
                WHERE id = ?
                """,
                (msg[:360], harness, model, tr_json, time.time(), appeal_id),
            )
        conn.commit()
    finally:
        conn.close()


def submit_appeal(
    db_path: str | Path,
    body: dict[str, Any],
    now_ts: float | None = None,
    agent_runner: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Create a pending appeal, launch the official CLI agent asynchronously, and long-poll for its verdict."""
    now = time.time() if now_ts is None else float(now_ts)
    reason = str(body.get("reason") or "").strip()[:1000]
    if not reason:
        raise ValueError("reason is required")
    requested_minutes = int(body.get("requested_minutes") or body.get("requestedMinutes") or 60)
    requested_minutes = max(15, min(240, requested_minutes))
    wait_seconds = float(body.get("wait_seconds") if body.get("wait_seconds") is not None else DEFAULT_LONG_POLL_SEC)
    wait_seconds = max(0.0, min(90.0, wait_seconds))

    day_key = pk_summary.waking_day_key(now)
    now_pt_str = datetime.fromtimestamp(now, tz=PT_TZ).strftime("%Y-%m-%d %H:%M PT (%A)")
    db_str = str(db_path)

    conn = sqlite3.connect(db_str, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        wake_guard.init_schema(conn)
        cur = conn.execute(
            """
            INSERT INTO wake_guard_appeals (
                day_key, requested_at, requested_minutes, reason,
                status, decision, granted_minutes, verdict_reason, plan_json, checkpoints_json
            ) VALUES (?, ?, ?, ?, 'pending', 'pending', 0, '', '[]', '[]')
            """,
            (day_key, now, requested_minutes, reason),
        )
        appeal_id = int(cur.lastrowid)
        conn.commit()
    finally:
        conn.close()

    done_evt = threading.Event()
    with _INFLIGHT_LOCK:
        _INFLIGHT_EVENTS[appeal_id] = done_evt

    runner = agent_runner or run_official_agent

    def _worker() -> None:
        try:
            res = runner(appeal_id, day_key, now_pt_str, reason, requested_minutes, db_str)
            _save_agent_metadata(
                db_str,
                appeal_id,
                harness=str(res.get("harness") or "claude-code"),
                model=str(res.get("model") or ""),
                transcript_obj=res,
            )
        except Exception as exc:
            _save_agent_metadata(
                db_str,
                appeal_id,
                harness="error",
                model="",
                transcript_obj={"error": str(exc)},
                fallback_error=str(exc),
            )
        finally:
            done_evt.set()
            with _INFLIGHT_LOCK:
                _INFLIGHT_EVENTS.pop(appeal_id, None)

    threading.Thread(target=_worker, daemon=True, name=f"wake-appeal-{appeal_id}").start()

    if wait_seconds > 0:
        done_evt.wait(timeout=wait_seconds)

    conn2 = sqlite3.connect(db_str, timeout=15.0)
    conn2.row_factory = sqlite3.Row
    try:
        res = get_appeal(conn2, appeal_id)
        if res is None:
            raise RuntimeError("appeal_disappeared")
        return res
    finally:
        conn2.close()
