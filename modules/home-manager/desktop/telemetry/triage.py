#!/usr/bin/env python3
"""Goal-aware 2-tier semantic triage engine (`triage.sqlite`) for `telem audit`."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import urllib.error
import urllib.request


VALID_BUCKETS = ("critical", "enabling", "tangential", "off-task", "drift")

DEFAULT_TRIAGE_DB = Path(os.environ.get("TELEM_TRIAGE_DB", str(Path.home() / ".local/share/telemetry/triage.sqlite")))
DEFAULT_GOALS_FILE = Path(os.environ.get("TELEM_GOALS", str(Path.home() / ".config/telemetry/goals.md")))
DEFAULT_POOL_URL = os.environ.get("TELEM_AI_POOL_URL", "http://xiaserver:8317")
DEFAULT_POOL_KEY_FILE = Path(os.environ.get("GRAPHIDE_POOL_KEY_FILE", str(Path.home() / ".config/graphide/pool-key")))
DEFAULT_TRIAGE_MODELS = ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "claude-haiku-4-5-20251001")

OFF_TASK_HINTS = (
    "/projects/mic",
    "projects/mic",
    "securicats",
    "/downloads/bs",
    "downloads/bs",
    "beat saber",
    "beatsaber",
    "graphy-chan",
    "quest modding",
    "orbis",
    "deeptime",
    "balatro",
    "bloons",
    "steam",
    "celeste",
    "dead cells",
)

TANGENTIAL_INFRA_HINTS = (
    "~/nixos",
    "/home/greencheetah/nixos",
    "nixdots",
    "home-manager",
    "hyprland",
    "quickshell",
    "vim-composer",
    "personal telemetry",
)

CRITICAL_OUTREACH_DOMAINS = (
    "ben-comms-hub.prairiedog-galaxy.ts.net",
    "qm.ycombinator.com",
    "messages.ycombinator.com",
    "bookface.ycombinator.com",
)

DRIFT_DOMAINS = (
    "x.com",
    "twitter.com",
    "youtube.com",
    "youtu.be",
    "reddit.com",
    "news.ycombinator.com",
    "twitch.tv",
    "instagram.com",
    "tiktok.com",
    "netflix.com",
    "crunchyroll.com",
    "anilist.co",
)


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def open_triage_db(db_path: Path = DEFAULT_TRIAGE_DB) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA busy_timeout = 3000;")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS triage_cache (
            unit_id TEXT NOT NULL,
            prompt_count INTEGER NOT NULL,
            goals_hash TEXT NOT NULL,
            bucket TEXT NOT NULL,
            confidence REAL NOT NULL,
            reason TEXT NOT NULL,
            tier TEXT NOT NULL,
            model TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            PRIMARY KEY (unit_id, prompt_count, goals_hash)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS triage_overrides (
            unit_id TEXT PRIMARY KEY,
            bucket TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def load_goals(path: Path = DEFAULT_GOALS_FILE) -> tuple[str, str]:
    if path.exists():
        text = path.read_text(encoding="utf-8", errors="ignore").strip()
    else:
        text = (
            "P0 goals: Graphide revenue, outbound customer acquisition, customer CI reliability, fundraising.\n"
            "Buckets: critical, enabling, tangential, off-task, drift."
        )
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    return text, digest


def set_override(unit_id: str, bucket: str, note: str = "", db_path: Path = DEFAULT_TRIAGE_DB) -> dict:
    b = bucket.strip().lower()
    if b not in VALID_BUCKETS:
        raise ValueError(f"Invalid bucket {bucket!r}. Must be one of: {', '.join(VALID_BUCKETS)}")
    conn = open_triage_db(db_path)
    try:
        now = _utc_iso()
        conn.execute(
            """
            INSERT INTO triage_overrides (unit_id, bucket, note, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(unit_id) DO UPDATE SET
                bucket = excluded.bucket,
                note = excluded.note,
                updated_at = excluded.updated_at
            """,
            (unit_id.strip(), b, note.strip(), now),
        )
        conn.commit()
        return {"unit_id": unit_id.strip(), "bucket": b, "note": note.strip(), "updated_at": now}
    finally:
        conn.close()


def list_overrides(db_path: Path = DEFAULT_TRIAGE_DB, limit: int = 50) -> list[dict]:
    if not db_path.exists():
        return []
    conn = open_triage_db(db_path)
    try:
        rows = conn.execute(
            "SELECT unit_id, bucket, note, updated_at FROM triage_overrides ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _tier1_classify(unit: dict) -> dict | None:
    proj = str(unit.get("project") or "").lower()
    repo = str(unit.get("repo") or "").lower()
    cwd = str(unit.get("cwd") or "").lower()
    title = str(unit.get("title") or "").lower()
    domain = str(unit.get("domain") or "").lower()
    category = str(unit.get("category") or "").lower()
    has_prompts = int(unit.get("prompt_count") or 0) > 0 or bool(unit.get("first_prompts") or unit.get("last_prompts"))
    blob = f"{proj} {repo} {cwd} {title}"

    if domain and any(domain == d or domain.endswith("." + d) for d in CRITICAL_OUTREACH_DOMAINS):
        return {
            "bucket": "critical",
            "confidence": 0.95,
            "reason": f"Core outreach / YC founder comms tool ({domain})",
            "tier": "tier1",
            "model": "",
        }

    if category in ("drift", "gaming") or (domain and any(domain == d or domain.endswith("." + d) for d in DRIFT_DOMAINS)):
        return {
            "bucket": "drift",
            "confidence": 0.95,
            "reason": f"Matched drift/entertainment domain or app ({domain or category})",
            "tier": "tier1",
            "model": "",
        }

    # Drop the hard `mic` Tier-1 off-task short-circuit whenever any prompt exists so
    # Tier-2 LLM judges customer/Graphide work opened in the wrong workspace by actual prompt text.
    is_mic_only = proj == "mic" or repo == "mic" or "/projects/mic" in cwd or "projects/mic" in cwd
    non_mic_off_task = any(
        h in blob for h in OFF_TASK_HINTS if h not in ("/projects/mic", "projects/mic")
    )
    if non_mic_off_task or (category == "off-task" and not (is_mic_only and has_prompts)):
        return {
            "bucket": "off-task",
            "confidence": 0.98,
            "reason": f"Personal side project or non-Graphide repo ({unit.get('project') or unit.get('repo') or 'matched path'})",
            "tier": "tier1",
            "model": "",
        }
    if is_mic_only and not has_prompts:
        return {
            "bucket": "off-task",
            "confidence": 0.92,
            "reason": "Non-prompt activity in personal workspace (mic)",
            "tier": "tier1",
            "model": "",
        }

    if category == "infra-overhead" or any(h in blob for h in TANGENTIAL_INFRA_HINTS):
        return {
            "bucket": "tangential",
            "confidence": 0.85,
            "reason": f"Local NixOS/tooling infra overhead ({unit.get('project') or unit.get('repo') or 'nixos'})",
            "tier": "tier1",
            "model": "",
        }

    return None


def _heuristic_fallback(unit: dict, p0_markers: list[str] | None = None) -> dict:
    blob = " ".join([
        str(unit.get("project") or ""),
        str(unit.get("repo") or ""),
        str(unit.get("title") or ""),
        " ".join(str(t) for t in (unit.get("titles_seen") or [])[:5]),
        " ".join(unit.get("first_prompts") or []),
        " ".join(unit.get("last_prompts") or []),
    ]).lower()

    if p0_markers:
        for marker in p0_markers:
            tokens = [tok for tok in re.findall(r"[a-z0-9]{3,}", marker.lower()) if tok not in ("the", "and", "for", "today", "deadline")]
            if tokens and any(tok in blob for tok in tokens):
                return {
                    "bucket": "critical",
                    "confidence": 0.75,
                    "reason": f"Matched today's P0 marker ({marker[:60]})",
                    "tier": "fallback",
                    "model": "",
                }

    critical_kw = (
        "outbound", "outreach", "prospect", "customer", "investor", "fundrais",
        "bookface", "launch yc", "product hunt", "billing", "stripe", "pricing",
        "onboard", "torus", "volaren", "contably", "contour", "versine", "demo",
        "sales", "revenue", "pitch", "meeting", "call", "email", "cold email",
    )
    enabling_kw = (
        "prod", "outage", "broken", "fix ", "bug", "ci-base", "ci-patches",
        "deploy", "auth", "login", "migration", "pr ", "review", "test",
    )
    tangential_kw = (
        "comms-hub", "grail", "telemetry", "t3code", "t3 ", "quickshell",
        "theme", "font", "keybind", "refactor", "cleanup", "advertising",
    )

    if any(k in blob for k in critical_kw):
        return {"bucket": "critical", "confidence": 0.6, "reason": "Keyword heuristic: customer/revenue/GTM signal", "tier": "fallback", "model": ""}
    if any(k in blob for k in tangential_kw):
        return {"bucket": "tangential", "confidence": 0.55, "reason": "Keyword heuristic: internal tooling/infra polish", "tier": "fallback", "model": ""}
    if any(k in blob for k in enabling_kw):
        return {"bucket": "enabling", "confidence": 0.5, "reason": "Keyword heuristic: engineering/delivery work", "tier": "fallback", "model": ""}
    if str(unit.get("category") or "") == "calls":
        return {"bucket": "critical", "confidence": 0.55, "reason": "Voice/video call", "tier": "fallback", "model": ""}
    return {"bucket": "tangential", "confidence": 0.45, "reason": "Unclear strategic tie without LLM triage", "tier": "fallback", "model": ""}


def _read_pool_key() -> str:
    env_key = os.environ.get("GRAPHIDE_POOL_KEY", "").strip()
    if env_key:
        return env_key
    if DEFAULT_POOL_KEY_FILE.exists():
        try:
            return DEFAULT_POOL_KEY_FILE.read_text(encoding="utf-8").strip()
        except Exception:
            return ""
    return ""


def _call_llm_batch(
    batch: list[dict],
    goals_text: str,
    overrides: list[dict],
    comms_context: str = "",
) -> tuple[dict[str, dict], str]:
    api_key = _read_pool_key()
    if not api_key:
        return {}, ""

    compact_units = []
    for u in batch:
        item = {
            "unit_id": u["unit_id"],
            "source": u.get("source", ""),
            "project": u.get("project") or u.get("repo") or "",
            "title": str(u.get("title") or "")[:140],
            "first_prompts": [str(p)[:220] for p in (u.get("first_prompts") or [])[:2]],
            "last_prompts": [str(p)[:220] for p in (u.get("last_prompts") or [])[:2]],
            "human_min": round(float(u.get("human_sec") or 0.0) / 60.0, 1),
            "agent_min": round(float(u.get("agent_sec") or 0.0) / 60.0, 1),
        }
        titles_seen = [str(t)[:120] for t in (u.get("titles_seen") or [])[:5] if t]
        if len(titles_seen) > 1:
            item["titles_seen"] = titles_seen
        compact_units.append(item)

    cal_lines = ""
    if overrides:
        cal_lines = "\n\nRecent human calibration overrides:\n" + "\n".join(
            f"- {o['unit_id']} => {o['bucket']}" + (f" ({o['note']})" if o.get("note") else "")
            for o in overrides[:12]
        )

    extra_ctx = f"\n\nToday's calendar/ops context:\n{comms_context}" if comms_context else ""

    system_prompt = (
        "You are a ruthless, honest strategic triage classifier for a startup founder with ADHD.\n"
        "Classify each work unit into exactly ONE bucket: critical, enabling, tangential, off-task, or drift.\n"
        "Be skeptical of premature tooling/infra optimization and side projects disguised as work.\n"
        "Return ONLY a JSON array of objects: "
        '[{"unit_id": "...", "bucket": "critical|enabling|tangential|off-task|drift", "confidence": 0.0-1.0, "reason": "<one crisp line <=110 chars>"}].\n'
        "No markdown fences, no commentary outside the JSON array."
    )
    user_prompt = (
        f"Goals & rubric:\n{goals_text}{extra_ctx}{cal_lines}\n\n"
        f"Work units to classify:\n{json.dumps(compact_units, ensure_ascii=False)}"
    )

    for model in DEFAULT_TRIAGE_MODELS:
        payload = {
            "model": model,
            "temperature": 0.1,
            "max_tokens": 2000,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        req = urllib.request.Request(
            f"{DEFAULT_POOL_URL.rstrip('/')}/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=20.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            content = data["choices"][0]["message"]["content"].strip()
            # Strip accidental markdown code fences if present.
            m = re.search(r"\[[\s\S]*\]", content)
            if not m:
                continue
            parsed = json.loads(m.group(0))
            if not isinstance(parsed, list):
                continue
            results: dict[str, dict] = {}
            for item in parsed:
                if not isinstance(item, dict):
                    continue
                uid = str(item.get("unit_id") or "")
                bucket = str(item.get("bucket") or "").strip().lower()
                if not uid or bucket not in VALID_BUCKETS:
                    continue
                try:
                    conf = max(0.0, min(1.0, float(item.get("confidence") or 0.7)))
                except (TypeError, ValueError):
                    conf = 0.7
                reason = str(item.get("reason") or "").strip()[:140]
                results[uid] = {
                    "bucket": bucket,
                    "confidence": round(conf, 2),
                    "reason": reason or f"LLM triage ({bucket})",
                    "tier": "tier2-llm",
                    "model": model,
                }
            if results:
                return results, model
        except Exception:
            continue
    return {}, ""


def triage_units(
    units: list[dict],
    use_llm: bool = True,
    comms_context: str = "",
    db_path: Path = DEFAULT_TRIAGE_DB,
    goals_path: Path = DEFAULT_GOALS_FILE,
    p0_markers: list[str] | None = None,
) -> dict[str, dict]:
    """Return mapping of unit_id -> {bucket, confidence, reason, tier, model}."""
    if not units:
        return {}

    goals_text, goals_hash = load_goals(goals_path)
    clean_p0 = [m.strip() for m in (p0_markers or []) if m and m.strip()]
    if clean_p0:
        p0_block = "\n\nToday's explicit P0 deadline overrides (classify directly related work as critical):\n" + "\n".join(
            f"- {m}" for m in clean_p0
        )
        goals_text = goals_text + p0_block
        goals_hash = hashlib.sha256(goals_text.encode("utf-8")).hexdigest()[:16]
    conn = open_triage_db(db_path)
    try:
        overrides_rows = conn.execute(
            "SELECT unit_id, bucket, note, updated_at FROM triage_overrides ORDER BY updated_at DESC"
        ).fetchall()
        overrides_map = {r["unit_id"]: dict(r) for r in overrides_rows}
        overrides_list = [dict(r) for r in overrides_rows]

        results: dict[str, dict] = {}
        need_llm: list[dict] = []

        for u in units:
            uid = u["unit_id"]
            pcount = int(u.get("prompt_count") or 0)

            # 1. Human override always wins.
            if uid in overrides_map:
                ov = overrides_map[uid]
                results[uid] = {
                    "bucket": ov["bucket"],
                    "confidence": 1.0,
                    "reason": ov["note"] or "Manual override via telem tag",
                    "tier": "override",
                    "model": "",
                }
                continue

            # 2. Deterministic Tier 1 rules.
            t1 = _tier1_classify(u)
            if t1 is not None:
                results[uid] = t1
                continue

            # 3. Cached Tier 2 classification.
            cached = conn.execute(
                """
                SELECT bucket, confidence, reason, tier, model
                FROM triage_cache
                WHERE unit_id = ? AND prompt_count = ? AND goals_hash = ?
                """,
                (uid, pcount, goals_hash),
            ).fetchone()
            if cached is not None:
                results[uid] = dict(cached)
                continue

            need_llm.append(u)

        if need_llm and use_llm:
            now = _utc_iso()
            for i in range(0, len(need_llm), 16):
                batch = need_llm[i:i + 16]
                llm_res, _ = _call_llm_batch(batch, goals_text, overrides_list, comms_context=comms_context)
                for u in batch:
                    uid = u["unit_id"]
                    pcount = int(u.get("prompt_count") or 0)
                    if uid in llm_res:
                        res = llm_res[uid]
                        results[uid] = res
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO triage_cache
                            (unit_id, prompt_count, goals_hash, bucket, confidence, reason, tier, model, created_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (uid, pcount, goals_hash, res["bucket"], res["confidence"], res["reason"], res["tier"], res["model"], now),
                        )
            conn.commit()

        # Any remaining units (offline, --no-llm, or omitted by LLM) get deterministic fallback.
        for u in need_llm:
            uid = u["unit_id"]
            if uid not in results:
                results[uid] = _heuristic_fallback(u, p0_markers=clean_p0)

        return results
    finally:
        conn.close()
