#!/usr/bin/env python3
"""Personal ADHD telemetry + T3 Code productivity + goal-aware audit CLI (`telem` v2)."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import statistics
import subprocess
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request

import triage as triage_mod


DEFAULT_AW_HOST = os.environ.get("TELEM_AW_HOST", "127.0.0.1")
DEFAULT_AW_PORT = int(os.environ.get("TELEM_AW_PORT", "5600"))
DEFAULT_AW_DB = Path(os.environ.get("TELEM_AW_DB", str(Path.home() / ".local/share/activitywatch/aw-server-rust/sqlite.db")))
DEFAULT_T3_DB = Path(os.environ.get("TELEM_T3_DB", str(Path.home() / ".t3/userdata/statev2.sqlite")))
DEFAULT_TRIAGE_DB = Path(os.environ.get("TELEM_TRIAGE_DB", str(Path.home() / ".local/share/telemetry/triage.sqlite")))
DEFAULT_CATEGORIES = Path(os.environ.get("TELEM_CATEGORIES", str(Path.home() / ".config/telemetry/categories.toml")))
DEFAULT_GOALS = Path(os.environ.get("TELEM_GOALS", str(Path.home() / ".config/telemetry/goals.md")))
DEFAULT_COMMS_DIR = Path(os.environ.get("TELEM_COMMS_HUB_DIR", str(Path.home() / ".config/comms-hub")))

BROWSER_APP_HINTS = ("brave", "librewolf", "firefox", "chromium", "chrome", "qutebrowser", "zen")
TERMINAL_APP_HINTS = ("kitty", "foot", "alacritty", "ghostty", "wezterm")
STRATEGIC_BUCKETS = triage_mod.VALID_BUCKETS


def local_tz():
    return datetime.now().astimezone().tzinfo


def parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    s = ts.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def fmt_local_time(dt: datetime | None) -> str:
    if dt is None:
        return "-"
    lt = dt.astimezone(local_tz())
    return lt.strftime("%-I:%M %p %Z")


def fmt_local_dt(dt: datetime | None) -> str:
    if dt is None:
        return "-"
    lt = dt.astimezone(local_tz())
    return lt.strftime("%Y-%m-%d %-I:%M %p %Z")


def fmt_dur(seconds: float) -> str:
    s = int(round(max(0.0, seconds)))
    if s < 60:
        return f"{s}s"
    m, rem = divmod(s, 60)
    if m < 60:
        return f"{m}m" if rem == 0 else f"{m}m {rem}s"
    h, m = divmod(m, 60)
    return f"{h}h {m}m"


def resolve_window(
    today: bool = False,
    yesterday: bool = False,
    days: int | None = None,
    hours: float | None = None,
    since: str | None = None,
    until: str | None = None,
    default_days: int = 1,
    day_start_hour: int = 5,
    midnight: bool = False,
) -> tuple[datetime, datetime, str]:
    tz = local_tz()
    now_local = datetime.now(tz)
    dsh = 0 if midnight else max(0, min(23, int(day_start_hour)))

    day_anchor = now_local.replace(hour=dsh, minute=0, second=0, microsecond=0)
    if now_local < day_anchor:
        day_anchor -= timedelta(days=1)

    if since or until:
        if since:
            if "T" in since:
                s_dt = parse_iso(since)
            else:
                s_dt = datetime.fromisoformat(since).replace(hour=dsh, minute=0, second=0, microsecond=0, tzinfo=tz)
        else:
            s_dt = day_anchor
        if until:
            if "T" in until:
                u_dt = parse_iso(until)
            else:
                u_dt = datetime.fromisoformat(until).replace(hour=dsh, minute=0, second=0, microsecond=0, tzinfo=tz) + timedelta(days=1)
        else:
            u_dt = now_local
        assert s_dt is not None and u_dt is not None
        label = f"{fmt_local_dt(s_dt)} to {fmt_local_dt(u_dt)}"
        return s_dt.astimezone(timezone.utc), u_dt.astimezone(timezone.utc), label

    if hours is not None:
        s_dt = now_local - timedelta(hours=hours)
        return s_dt.astimezone(timezone.utc), now_local.astimezone(timezone.utc), f"last {hours:g}h"

    boundary_tag = f" ({dsh}:00 AM day)" if dsh != 0 else " (midnight day)"
    if yesterday:
        s_dt = day_anchor - timedelta(days=1)
        u_dt = day_anchor
        return s_dt.astimezone(timezone.utc), u_dt.astimezone(timezone.utc), f"yesterday {s_dt.strftime('%Y-%m-%d')}{boundary_tag}"

    if today or (days is None and default_days == 1):
        return day_anchor.astimezone(timezone.utc), now_local.astimezone(timezone.utc), f"today {day_anchor.strftime('%Y-%m-%d')}{boundary_tag}"

    n = max(1, int(days if days is not None else default_days))
    s_dt = day_anchor - timedelta(days=n - 1)
    return s_dt.astimezone(timezone.utc), now_local.astimezone(timezone.utc), f"last {n}d ({s_dt.strftime('%Y-%m-%d')} to {day_anchor.strftime('%Y-%m-%d')}){boundary_tag}"


IGNORED_URL_SCHEMES = (
    "moz-extension",
    "chrome-extension",
    "about",
    "chrome",
    "brave",
    "edge",
    "view-source",
    "file",
    "devtools",
)

UUID_HOST_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)

IGNORED_BROWSER_TITLE_SUBSTRINGS = (
    "tridactyl top tips",
    "new tab",
    "secure site not available",
    "problem loading page",
    "server not found",
    "unable to connect",
    "address isn't valid",
    "about:blank",
    "about:newtab",
    "about:home",
)

BARE_BROWSER_TITLES = {
    "",
    "librewolf",
    "librewolf private browsing",
    "firefox",
    "mozilla firefox",
    "firefox private browsing",
    "brave",
    "brave browser",
    "chromium",
    "google chrome",
    "zen browser",
}


def sanitize_url(url: str | None, keep_raw: bool = False) -> tuple[str, str]:
    if not url:
        return "", ""
    try:
        parsed = urllib.parse.urlsplit(url)
    except Exception:
        return "", ""
    scheme = (parsed.scheme or "").lower()
    if scheme in IGNORED_URL_SCHEMES:
        return "", ""
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if not host or UUID_HOST_RE.match(host):
        return "", ""
    if keep_raw:
        return host, url
    clean = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
    return host, clean


def _is_ignored_web_or_chrome(app: str, domain: str, url: str, title: str) -> bool:
    """Return True for browser chrome, extension/new-tab flashes, and error pages."""
    app_l = (app or "").lower()
    dom_l = (domain or "").lower()
    url_l = (url or "").lower().strip()
    title_l = re.sub(r"\s+", " ", (title or "").strip()).lower()

    if any(url_l.startswith(f"{sc}:") for sc in IGNORED_URL_SCHEMES):
        return True
    if dom_l and UUID_HOST_RE.match(dom_l):
        return True
    if any(sub in title_l for sub in IGNORED_BROWSER_TITLE_SUBSTRINGS):
        return True
    is_browser = any(h in app_l for h in BROWSER_APP_HINTS)
    if is_browser and not dom_l:
        cleaned = re.sub(r"\s*[—–-]\s*(librewolf|firefox|brave|chromium|chrome).*$", "", title_l).strip()
        if title_l in BARE_BROWSER_TITLES or cleaned in BARE_BROWSER_TITLES:
            return True
    return False


def load_categories(path: Path = DEFAULT_CATEGORIES) -> dict:
    fallback = {
        "productive_categories": ["agent-orchestration", "deep-work", "research", "writing"],
        "infra_categories": ["infra-overhead"],
        "off_task_categories": ["off-task", "gaming"],
        "drift_categories": ["drift", "gaming", "off-task"],
        "rules": [],
    }
    if not path.exists():
        return fallback
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        return {
            "productive_categories": list(data.get("productive_categories", fallback["productive_categories"])),
            "infra_categories": list(data.get("infra_categories", fallback["infra_categories"])),
            "off_task_categories": list(data.get("off_task_categories", fallback["off_task_categories"])),
            "drift_categories": list(data.get("drift_categories", fallback["drift_categories"])),
            "rules": list(data.get("rules", [])),
        }
    except Exception:
        return fallback


def classify_event(app: str, title: str, domain: str, cat_cfg: dict, path_hint: str = "") -> str:
    app_l = (app or "").lower()
    title_l = (title or "").lower()
    dom_l = (domain or "").lower()
    path_l = (path_hint or "").lower()
    blob = f"{app_l} {dom_l} {path_l} {title_l}"

    for rule in cat_cfg.get("rules", []):
        cat = str(rule.get("category") or "other")
        for p in rule.get("paths", []):
            if path_l and str(p).lower() in path_l:
                return cat
        for d in rule.get("domains", []):
            dl = str(d).lower()
            if dom_l and (dom_l == dl or dom_l.endswith("." + dl)):
                return cat
        for a in rule.get("apps", []):
            if str(a).lower() in app_l:
                return cat
        for t in rule.get("titles", []):
            if str(t).lower() in title_l:
                return cat
        rx = rule.get("regex")
        if rx:
            try:
                if re.search(rx, blob, re.IGNORECASE):
                    return cat
            except re.error:
                pass
    return "other"


class AWReader:
    def __init__(self, host: str = DEFAULT_AW_HOST, port: int = DEFAULT_AW_PORT):
        self.base = f"http://{host}:{port}/api/0"

    def _get(self, path: str, timeout: float = 4.0):
        req = urllib.request.Request(f"{self.base}{path}", method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _post(self, path: str, body: dict | list, timeout: float = 4.0):
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base}{path}",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return json.loads(raw.decode("utf-8")) if raw else None

    def info(self) -> dict | None:
        try:
            return self._get("/info", timeout=2.0)
        except Exception:
            return None

    def buckets(self) -> dict:
        try:
            res = self._get("/buckets/")
            return res if isinstance(res, dict) else {}
        except Exception:
            return {}

    def events(self, bucket_id: str, start: datetime, end: datetime, limit: int = 100000) -> list[dict]:
        qs = urllib.parse.urlencode({
            "start": start.isoformat(),
            "end": end.isoformat(),
            "limit": str(limit),
        })
        try:
            res = self._get(f"/buckets/{urllib.parse.quote(bucket_id, safe='')}/events?{qs}", timeout=8.0)
            return res if isinstance(res, list) else []
        except Exception:
            return []

    def add_marker(self, tag: str, note: str = "", at: datetime | None = None) -> dict:
        hostname = socket.gethostname()
        bucket_id = f"aw-watcher-markers_{hostname}"
        try:
            self._post(
                f"/buckets/{urllib.parse.quote(bucket_id, safe='')}",
                {"client": "telem", "type": "personal.marker", "hostname": hostname},
            )
        except urllib.error.HTTPError as exc:
            if exc.code not in (304, 409):
                raise
        ts_utc = at.astimezone(timezone.utc) if at is not None else datetime.now(timezone.utc)
        ev = {
            "timestamp": ts_utc.isoformat().replace("+00:00", "Z"),
            "duration": 0,
            "data": {"tag": tag.strip(), "note": note.strip()},
        }
        self._post(f"/buckets/{urllib.parse.quote(bucket_id, safe='')}/events", [ev])
        return {"bucket": bucket_id, "timestamp": fmt_local_dt(ts_utc), "tag": tag.strip(), "note": note.strip()}


def _ev_interval(ev: dict, start_ts: float, end_ts: float) -> tuple[float, float] | None:
    dt = parse_iso(ev.get("timestamp"))
    if dt is None:
        return None
    s = dt.timestamp()
    dur = float(ev.get("duration") or 0.0)
    e = s + max(0.0, dur)
    cs = max(s, start_ts)
    ce = min(e, end_ts)
    if ce <= cs:
        return None
    return cs, ce


def merge_intervals(intervals: list[tuple[float, float]], max_gap: float = 0.0) -> list[tuple[float, float]]:
    if not intervals:
        return []
    ordered = sorted(intervals)
    out = [ordered[0]]
    for s, e in ordered[1:]:
        ps, pe = out[-1]
        if s <= pe + max_gap:
            out[-1] = (ps, max(pe, e))
        else:
            out.append((s, e))
    return out


def interval_overlap_total(a: list[tuple[float, float]], b: list[tuple[float, float]]) -> float:
    if not a or not b:
        return 0.0
    ma = merge_intervals(a)
    mb = merge_intervals(b)
    i = j = 0
    total = 0.0
    while i < len(ma) and j < len(mb):
        s = max(ma[i][0], mb[j][0])
        e = min(ma[i][1], mb[j][1])
        if e > s:
            total += e - s
        if ma[i][1] < mb[j][1]:
            i += 1
        else:
            j += 1
    return total


def open_ro_sqlite(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise FileNotFoundError(f"SQLite DB not found: {path}")
    uri = f"file:{urllib.parse.quote(str(path))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=3.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON;")
    conn.execute("PRAGMA busy_timeout = 3000;")
    return conn


def percentile(vals: list[float], p: float) -> float | None:
    if not vals:
        return None
    s = sorted(vals)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * (p / 100.0)
    f = int(k)
    c = min(len(s) - 1, f + 1)
    if f == c:
        return s[f]
    return s[f] + (s[c] - s[f]) * (k - f)


def _known_t3_session_ids(db_path: Path = DEFAULT_T3_DB) -> set[str]:
    """Collect native session UUIDs owned by T3 Code so CLI ingest never double-counts them."""
    ids: set[str] = set()
    if not db_path.exists():
        return ids
    try:
        conn = open_ro_sqlite(db_path)
    except Exception:
        return ids
    try:
        for table in ("orchestration_v2_projection_provider_sessions", "orchestration_v2_projection_provider_threads"):
            try:
                for row in conn.execute(f"SELECT provider_session_id FROM {table} WHERE provider_session_id IS NOT NULL"):
                    sid = str(row[0])
                    ids.add(sid)
                    if ":" in sid:
                        ids.add(sid.rsplit(":", 1)[-1])
            except Exception:
                continue
        try:
            for row in conn.execute("SELECT provider_session_id FROM projection_thread_sessions WHERE provider_session_id IS NOT NULL"):
                sid = str(row[0])
                ids.add(sid)
                if ":" in sid:
                    ids.add(sid.rsplit(":", 1)[-1])
        except Exception:
            pass
    finally:
        conn.close()
    return ids


def _extract_claude_text(content) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                if item.get("type") == "text" and item.get("text"):
                    parts.append(str(item["text"]).strip())
            elif isinstance(item, str):
                parts.append(item.strip())
        return "\n".join(p for p in parts if p).strip()
    return ""


def _repo_label_from_cwd(cwd: str) -> str:
    if not cwd:
        return "(unknown)"
    p = Path(cwd)
    home = Path.home()
    cur = p
    while True:
        if (cur / ".git").exists():
            return cur.name
        if cur == cur.parent or cur == home or len(cur.parts) <= 2:
            break
        cur = cur.parent
    return p.name or cwd


def _decode_claude_proj_dir(dirname: str) -> str:
    if dirname.startswith("-"):
        guess = "/" + dirname.lstrip("-").replace("-", "/")
        if Path(guess).exists():
            return guess
    return dirname


def _is_boilerplate_codex_prompt(text: str) -> bool:
    t = text.lstrip()
    prefixes = (
        "# AGENTS.md",
        "<INSTRUCTIONS>",
        "<environment_context>",
        "<permissions instructions>",
        "<skills_instructions>",
        "<collaboration_mode>",
        "<multi_agent_",
        "You are Codex",
    )
    return any(t.startswith(p) for p in prefixes)


def load_cli_agent_sessions(start: datetime, end: datetime, db_path: Path = DEFAULT_T3_DB) -> list[dict]:
    """Ingest standalone Claude CLI and Codex CLI sessions, deduplicating T3-managed sessions."""
    t3_ids = _known_t3_session_ids(db_path)
    start_ts = start.timestamp()
    end_ts = end.timestamp()
    sessions: list[dict] = []

    # 1. Standalone Claude CLI (~/.claude/projects/*/*.jsonl)
    claude_root = Path.home() / ".claude" / "projects"
    if claude_root.exists():
        for proj_dir in claude_root.iterdir():
            if not proj_dir.is_dir():
                continue
            for jf in proj_dir.glob("*.jsonl"):
                try:
                    st = jf.stat()
                except OSError:
                    continue
                if st.st_mtime < start_ts - 60:
                    continue
                sid = jf.stem
                if sid in t3_ids:
                    continue

                cwd = ""
                user_prompts: list[tuple[float, str]] = []
                asst_times: list[float] = []
                is_t3_owned = False
                try:
                    with jf.open("r", encoding="utf-8", errors="ignore") as fh:
                        for line in fh:
                            if '"type":"user"' not in line and '"type":"assistant"' not in line and '"cwd"' not in line:
                                continue
                            try:
                                obj = json.loads(line)
                            except Exception:
                                continue
                            if not cwd and obj.get("cwd"):
                                cwd = str(obj["cwd"])
                                if "/.t3/" in cwd or "/var/lib/agent-scratch/" in cwd:
                                    is_t3_owned = True
                                    break
                            if obj.get("isSidechain") or obj.get("isMeta"):
                                continue
                            ts_dt = parse_iso(obj.get("timestamp"))
                            if ts_dt is None:
                                continue
                            ts = ts_dt.timestamp()
                            if ts < start_ts or ts > end_ts:
                                continue
                            typ = obj.get("type")
                            if typ == "user":
                                origin = obj.get("origin")
                                if isinstance(origin, dict) and origin.get("kind") and origin.get("kind") != "human":
                                    continue
                                msg = obj.get("message") or {}
                                text = _extract_claude_text(msg.get("content"))
                                if not text:
                                    continue
                                skip_prefixes = (
                                    "<command-name>",
                                    "<local-command-",
                                    "<task-notification>",
                                    "<system-reminder>",
                                    "Base directory for this skill:",
                                    "[Request interrupted by user",
                                )
                                if text.startswith(skip_prefixes):
                                    continue
                                user_prompts.append((ts, text))
                            elif typ == "assistant":
                                asst_times.append(ts)
                except Exception:
                    continue

                if is_t3_owned or not user_prompts:
                    continue
                if not cwd:
                    cwd = _decode_claude_proj_dir(proj_dir.name)
                if "/.t3/" in cwd or "/var/lib/agent-scratch/" in cwd:
                    continue

                user_prompts.sort(key=lambda x: x[0])
                asst_times.sort()
                # Compute agent turn duration between each user prompt and next assistant reply before next user prompt.
                agent_sec = 0.0
                for i, (uts, _) in enumerate(user_prompts):
                    next_u = user_prompts[i + 1][0] if i + 1 < len(user_prompts) else end_ts
                    turn_assts = [a for a in asst_times if uts <= a < next_u]
                    if turn_assts:
                        agent_sec += min(1800.0, max(5.0, turn_assts[-1] - uts))

                est_comp = sum(min(180.0, max(12.0, len(t) / 5.0)) for _, t in user_prompts)
                est_read = len(user_prompts) * 40.0
                title = re.sub(r"\s+", " ", user_prompts[0][1])[:95]
                sessions.append({
                    "unit_id": f"cli:claude:{sid}",
                    "source": "claude-cli",
                    "project": _repo_label_from_cwd(cwd),
                    "repo": _repo_label_from_cwd(cwd),
                    "cwd": cwd,
                    "title": title,
                    "prompt_count": len(user_prompts),
                    "first_prompts": [re.sub(r"\s+", " ", t)[:240] for _, t in user_prompts[:2]],
                    "last_prompts": [re.sub(r"\s+", " ", t)[:240] for _, t in user_prompts[-2:]],
                    "prompt_timestamps": [ts for ts, _ in user_prompts],
                    "agent_sec": round(agent_sec, 1),
                    "est_composing_sec": round(est_comp, 1),
                    "est_reading_sec": round(est_read, 1),
                    "first_ts": user_prompts[0][0],
                    "last_ts": max(user_prompts[-1][0], asst_times[-1] if asst_times else user_prompts[-1][0]),
                })

    # 2. Standalone Codex CLI (~/.codex/sessions/YYYY/MM/DD/*.jsonl)
    codex_root = Path.home() / ".codex" / "sessions"
    if codex_root.exists():
        # Scan only UTC date directories overlapping [start - 1d, end + 1d].
        cur_day = (start - timedelta(days=1)).date()
        end_day = (end + timedelta(days=1)).date()
        while cur_day <= end_day:
            day_dir = codex_root / f"{cur_day.year:04d}" / f"{cur_day.month:02d}" / f"{cur_day.day:02d}"
            cur_day += timedelta(days=1)
            if not day_dir.is_dir():
                continue
            for jf in day_dir.glob("*.jsonl"):
                try:
                    if jf.stat().st_mtime < start_ts - 60:
                        continue
                except OSError:
                    continue

                sid = jf.stem
                cwd = ""
                is_t3_owned = False
                user_prompts = []
                asst_times = []
                try:
                    with jf.open("r", encoding="utf-8", errors="ignore") as fh:
                        for line in fh:
                            try:
                                obj = json.loads(line)
                            except Exception:
                                continue
                            typ = obj.get("type")
                            payload = obj.get("payload") or {}
                            if typ == "session_meta":
                                meta_id = str(payload.get("session_id") or payload.get("id") or "")
                                if meta_id:
                                    sid = meta_id
                                if sid in t3_ids:
                                    is_t3_owned = True
                                    break
                                if payload.get("cwd"):
                                    cwd = str(payload["cwd"])
                                if "/.t3/" in cwd or "/var/lib/agent-scratch/" in cwd:
                                    is_t3_owned = True
                                    break
                                src = str(payload.get("source") or "").lower()
                                if "t3" in src or payload.get("originator") == "t3code":
                                    is_t3_owned = True
                                    break
                                continue

                            ts_dt = parse_iso(obj.get("timestamp"))
                            if ts_dt is None:
                                continue
                            ts = ts_dt.timestamp()
                            if ts < start_ts or ts > end_ts:
                                continue

                            if typ == "event_msg" and payload.get("type") == "user_message":
                                txt = str(payload.get("message") or "").strip()
                                if txt and not _is_boilerplate_codex_prompt(txt):
                                    user_prompts.append((ts, txt))
                            elif typ == "response_item" and payload.get("type") == "message":
                                role = payload.get("role")
                                if role == "user":
                                    parts = [
                                        str(c.get("text") or "").strip()
                                        for c in (payload.get("content") or [])
                                        if isinstance(c, dict) and c.get("type") in ("input_text", "text")
                                    ]
                                    txt = "\n".join(p for p in parts if p).strip()
                                    if txt and not _is_boilerplate_codex_prompt(txt):
                                        # Deduplicate against event_msg user_message at same second.
                                        if not user_prompts or abs(user_prompts[-1][0] - ts) > 2.0 or user_prompts[-1][1] != txt:
                                            user_prompts.append((ts, txt))
                                elif role == "assistant":
                                    asst_times.append(ts)
                except Exception:
                    continue

                if is_t3_owned or not user_prompts:
                    continue
                user_prompts.sort(key=lambda x: x[0])
                asst_times.sort()
                agent_sec = 0.0
                for i, (uts, _) in enumerate(user_prompts):
                    next_u = user_prompts[i + 1][0] if i + 1 < len(user_prompts) else end_ts
                    turn_assts = [a for a in asst_times if uts <= a < next_u]
                    if turn_assts:
                        agent_sec += min(1800.0, max(5.0, turn_assts[-1] - uts))

                est_comp = sum(min(180.0, max(12.0, len(t) / 5.0)) for _, t in user_prompts)
                est_read = len(user_prompts) * 40.0
                title = re.sub(r"\s+", " ", user_prompts[0][1])[:95]
                sessions.append({
                    "unit_id": f"cli:codex:{sid}",
                    "source": "codex-cli",
                    "project": _repo_label_from_cwd(cwd),
                    "repo": _repo_label_from_cwd(cwd),
                    "cwd": cwd,
                    "title": title,
                    "prompt_count": len(user_prompts),
                    "first_prompts": [re.sub(r"\s+", " ", t)[:240] for _, t in user_prompts[:2]],
                    "last_prompts": [re.sub(r"\s+", " ", t)[:240] for _, t in user_prompts[-2:]],
                    "prompt_timestamps": [ts for ts, _ in user_prompts],
                    "agent_sec": round(agent_sec, 1),
                    "est_composing_sec": round(est_comp, 1),
                    "est_reading_sec": round(est_read, 1),
                    "first_ts": user_prompts[0][0],
                    "last_ts": max(user_prompts[-1][0], asst_times[-1] if asst_times else user_prompts[-1][0]),
                })

    # Merge duplicate CLI session IDs (e.g., Codex rollout continuations sharing one session_id).
    merged_by_id: dict[str, dict] = {}
    for s in sessions:
        uid = s["unit_id"]
        if uid not in merged_by_id:
            merged_by_id[uid] = s
        else:
            prev = merged_by_id[uid]
            prev["prompt_count"] += s["prompt_count"]
            prev["agent_sec"] = round(prev["agent_sec"] + s["agent_sec"], 1)
            prev["est_composing_sec"] = round(prev["est_composing_sec"] + s["est_composing_sec"], 1)
            prev["est_reading_sec"] = round(prev["est_reading_sec"] + s["est_reading_sec"], 1)
            prev["prompt_timestamps"] = sorted(prev["prompt_timestamps"] + s["prompt_timestamps"])
            prev["first_ts"] = min(prev["first_ts"], s["first_ts"])
            prev["last_ts"] = max(prev["last_ts"], s["last_ts"])
            if s["last_prompts"]:
                prev["last_prompts"] = s["last_prompts"]

    deduped = list(merged_by_id.values())
    deduped.sort(key=lambda s: s["first_ts"])
    return deduped


def compute_t3_metrics(
    start: datetime,
    end: datetime,
    db_path: Path = DEFAULT_T3_DB,
    project_filter: str | None = None,
) -> dict:
    if not db_path.exists():
        return {"available": False, "error": f"T3 Code DB not found at {db_path}"}

    start_iso = start.isoformat().replace("+00:00", "Z")
    end_iso = end.isoformat().replace("+00:00", "Z")
    start_ts = start.timestamp()
    end_ts = end.timestamp()
    now_ts = min(end_ts, datetime.now(timezone.utc).timestamp())

    conn = open_ro_sqlite(db_path)
    try:
        projects: dict[str, str] = {}
        for row in conn.execute("SELECT project_id, title FROM projection_projects"):
            projects[row["project_id"]] = row["title"] or row["project_id"]

        threads: dict[str, dict] = {}
        for row in conn.execute(
            """
            SELECT
                thread_id,
                project_id,
                title,
                created_at,
                updated_at,
                archived_at,
                deleted_at,
                json_extract(payload_json, '$.lineage.relationshipToParent') AS rel,
                json_extract(payload_json, '$.lineage.rootThreadId') AS root_thread_id,
                json_extract(payload_json, '$.settledAt') AS settled_at,
                json_extract(payload_json, '$.settledOverride') AS settled_override,
                json_extract(payload_json, '$.branch') AS branch
            FROM orchestration_v2_projection_threads
            """
        ):
            proj_name = projects.get(row["project_id"], row["project_id"])
            if project_filter and project_filter.lower() not in proj_name.lower():
                continue
            threads[row["thread_id"]] = {
                "thread_id": row["thread_id"],
                "project_id": row["project_id"],
                "project": proj_name,
                "title": row["title"] or "(untitled)",
                "created_at": parse_iso(row["created_at"]),
                "updated_at": parse_iso(row["updated_at"]),
                "archived_at": parse_iso(row["archived_at"]),
                "deleted_at": parse_iso(row["deleted_at"]),
                "is_subagent": row["rel"] == "subagent",
                "root_thread_id": row["root_thread_id"] or row["thread_id"],
                "settled_at": parse_iso(row["settled_at"]),
                "settled_override": row["settled_override"],
                "branch": row["branch"],
            }

        run_rows = conn.execute(
            """
            SELECT
                run_id,
                thread_id,
                ordinal,
                provider,
                status,
                requested_at,
                completed_at,
                json_extract(payload_json, '$.startedAt') AS started_at,
                json_extract(payload_json, '$.modelSelection.model') AS model
            FROM orchestration_v2_projection_runs
            WHERE requested_at <= ?
              AND (completed_at IS NULL OR completed_at >= ?)
            """,
            (end_iso, start_iso),
        ).fetchall()

        runs_in_window: list[dict] = []
        run_intervals_all: list[tuple[float, float]] = []
        run_intervals_top: list[tuple[float, float]] = []
        run_intervals_sub: list[tuple[float, float]] = []
        sweep_events: list[tuple[float, int, bool]] = []
        status_counts: Counter[str] = Counter()
        model_stats: dict[str, dict] = {}
        proj_stats: dict[str, dict] = defaultdict(lambda: {
            "prompts": 0,
            "runs_top": 0,
            "runs_sub": 0,
            "agent_sec": 0.0,
            "threads_touched": set(),
            "threads_settled": 0,
        })
        root_thread_agent_sec: dict[str, float] = defaultdict(float)
        root_thread_runs: dict[str, int] = defaultdict(int)
        hourly: dict[str, dict] = defaultdict(lambda: {
            "prompts": 0,
            "prompts_desktop": 0,
            "prompts_mobile": 0,
            "runs_started": 0,
            "agent_sec": 0.0,
            "threads": set(),
        })
        tz = local_tz()
        top_completions_in_window: list[dict] = []

        for r in run_rows:
            th = threads.get(r["thread_id"])
            if th is None:
                continue
            req_dt = parse_iso(r["requested_at"])
            st_dt = parse_iso(r["started_at"]) or req_dt
            comp_dt = parse_iso(r["completed_at"])
            if st_dt is None:
                continue

            is_live = r["status"] in ("running", "starting", "preparing", "waiting")
            if comp_dt is None and not is_live:
                continue
            eff_end_ts = comp_dt.timestamp() if comp_dt is not None else now_ts
            cs = max(st_dt.timestamp(), start_ts)
            ce = min(eff_end_ts, end_ts)
            if ce <= cs and not (req_dt and start_ts <= req_dt.timestamp() <= end_ts):
                continue

            dur_in_win = max(0.0, ce - cs)
            is_sub = th["is_subagent"]
            root_id = th["root_thread_id"]
            model_key = f"{r['provider']}:{r['model'] or 'unknown'}"

            started_in_win = req_dt is not None and start_ts <= req_dt.timestamp() <= end_ts
            if started_in_win:
                status_counts[r["status"]] += 1
                root_thread_runs[root_id] += 1
                hkey = req_dt.astimezone(tz).strftime("%Y-%m-%d %H:00")
                hourly[hkey]["runs_started"] += 1
                if not is_sub:
                    hourly[hkey]["threads"].add(r["thread_id"])

            if dur_in_win > 0:
                root_thread_agent_sec[root_id] += dur_in_win
                run_intervals_all.append((cs, ce))
                if is_sub:
                    run_intervals_sub.append((cs, ce))
                else:
                    run_intervals_top.append((cs, ce))
                sweep_events.append((cs, 1, is_sub))
                sweep_events.append((ce, -1, is_sub))
                hkey_s = datetime.fromtimestamp(cs, tz=timezone.utc).astimezone(tz).strftime("%Y-%m-%d %H:00")
                hourly[hkey_s]["agent_sec"] += dur_in_win

            ms = model_stats.setdefault(model_key, {
                "provider": r["provider"],
                "model": r["model"] or "unknown",
                "runs": 0,
                "completed": 0,
                "failed": 0,
                "interrupted": 0,
                "cancelled": 0,
                "agent_sec": 0.0,
                "durations": [],
            })
            if started_in_win:
                ms["runs"] += 1
                if r["status"] in ("completed", "failed", "interrupted", "cancelled"):
                    ms[r["status"]] += 1
            ms["agent_sec"] += dur_in_win
            if comp_dt is not None and st_dt is not None and comp_dt >= st_dt:
                ms["durations"].append((comp_dt - st_dt).total_seconds())

            ps = proj_stats[th["project"]]
            if started_in_win:
                if is_sub:
                    ps["runs_sub"] += 1
                else:
                    ps["runs_top"] += 1
            ps["agent_sec"] += dur_in_win
            if not is_sub:
                ps["threads_touched"].add(r["thread_id"])

            if not is_sub and r["status"] == "completed" and comp_dt is not None and start_ts <= comp_dt.timestamp() <= end_ts:
                top_completions_in_window.append({
                    "thread_id": r["thread_id"],
                    "title": th["title"],
                    "project": th["project"],
                    "completed_ts": comp_dt.timestamp(),
                    "completed_at": comp_dt,
                })

            runs_in_window.append({
                "run_id": r["run_id"],
                "thread_id": r["thread_id"],
                "root_thread_id": root_id,
                "project": th["project"],
                "is_subagent": is_sub,
                "status": r["status"],
                "cs": cs,
                "ce": ce,
            })

        sweep_events.sort(key=lambda x: (x[0], x[1]))
        cur_total = cur_top = cur_sub = 0
        peak_total = peak_top = peak_sub = 0
        peak_ts: float | None = None
        conc_1_sec = conc_2_3_sec = conc_4p_sec = 0.0
        prev_t: float | None = None
        for t, delta, is_sub in sweep_events:
            if prev_t is not None and t > prev_t and cur_total > 0:
                dt_s = t - prev_t
                if cur_total == 1:
                    conc_1_sec += dt_s
                elif cur_total <= 3:
                    conc_2_3_sec += dt_s
                else:
                    conc_4p_sec += dt_s
            cur_total += delta
            if is_sub:
                cur_sub += delta
            else:
                cur_top += delta
            if cur_total > peak_total:
                peak_total = cur_total
                peak_ts = t
            if cur_top > peak_top:
                peak_top = cur_top
            if cur_sub > peak_sub:
                peak_sub = cur_sub
            prev_t = t

        total_agent_sec = sum(e - s for s, e in run_intervals_all)
        top_agent_sec = sum(e - s for s, e in run_intervals_top)
        sub_agent_sec = sum(e - s for s, e in run_intervals_sub)
        wall_agent_sec = sum(e - s for s, e in merge_intervals(run_intervals_all))
        concurrency_mult = (total_agent_sec / wall_agent_sec) if wall_agent_sec > 0 else 0.0

        # Human-authored user messages in window (including short snippet & creationSource for desktop vs mobile)
        msg_rows = conn.execute(
            """
            SELECT
                m.thread_id,
                m.created_at,
                COALESCE(json_extract(m.payload_json, '$.creationSource'), 'web') AS creation_source,
                substr(COALESCE(json_extract(m.payload_json, '$.text'), ''), 1, 260) AS text_head,
                length(COALESCE(json_extract(m.payload_json, '$.text'), '')) AS text_len
            FROM orchestration_v2_projection_messages m
            WHERE m.role = 'user'
              AND COALESCE(json_extract(m.payload_json, '$.createdBy'), 'user') = 'user'
              AND m.created_at >= ?
              AND m.created_at <= ?
            ORDER BY m.created_at ASC
            """,
            (start_iso, end_iso),
        ).fetchall()

        human_msgs: list[tuple[float, str, int, str]] = []
        thread_prompts: dict[str, list[tuple[float, str, int]]] = defaultdict(list)
        active_hours_set: set[str] = set()
        hourly_threads: dict[str, set[str]] = defaultdict(set)
        prompts_mobile = 0
        prompts_desktop = 0
        for m in msg_rows:
            th = threads.get(m["thread_id"])
            if th is None or th["is_subagent"]:
                continue
            dt = parse_iso(m["created_at"])
            if dt is None:
                continue
            ts = dt.timestamp()
            tlen = int(m["text_len"] or 0)
            csrc = str(m["creation_source"] or "web").lower()
            is_mobile = csrc == "mobile"
            if is_mobile:
                prompts_mobile += 1
            else:
                prompts_desktop += 1
            head = re.sub(r"\s+", " ", str(m["text_head"] or "")).strip()
            human_msgs.append((ts, m["thread_id"], tlen, csrc))
            thread_prompts[m["thread_id"]].append((ts, head, tlen))
            hkey = dt.astimezone(tz).strftime("%Y-%m-%d %H:00")
            active_hours_set.add(hkey)
            hourly_threads[hkey].add(m["thread_id"])
            hourly[hkey]["prompts"] += 1
            if is_mobile:
                hourly[hkey]["prompts_mobile"] += 1
            else:
                hourly[hkey]["prompts_desktop"] += 1
            hourly[hkey]["threads"].add(m["thread_id"])
            proj_stats[th["project"]]["prompts"] += 1
            proj_stats[th["project"]]["threads_touched"].add(m["thread_id"])

        thread_switches = 0
        for i in range(1, len(human_msgs)):
            if human_msgs[i][1] != human_msgs[i - 1][1]:
                thread_switches += 1

        max_threads_in_hour = max((len(s) for s in hourly_threads.values()), default=0)
        prompt_lens = [x[2] for x in human_msgs if x[2] > 0]
        threads_created = sum(
            1 for th in threads.values()
            if not th["is_subagent"] and th["created_at"] and start_ts <= th["created_at"].timestamp() <= end_ts
        )
        threads_settled = 0
        threads_archived = 0
        for th in threads.values():
            if th["is_subagent"]:
                continue
            if th["settled_at"] and start_ts <= th["settled_at"].timestamp() <= end_ts:
                threads_settled += 1
                proj_stats[th["project"]]["threads_settled"] += 1
            if th["archived_at"] and start_ts <= th["archived_at"].timestamp() <= end_ts:
                threads_archived += 1

        hitl_same_session: list[float] = []
        hitl_deferred: list[float] = []
        hitl_long_examples: list[dict] = []
        if top_completions_in_window:
            touched_ids = sorted({c["thread_id"] for c in top_completions_in_window})
            placeholders = ",".join("?" for _ in touched_ids)
            all_thread_msgs: dict[str, list[float]] = defaultdict(list)
            for row in conn.execute(
                f"""
                SELECT thread_id, created_at
                FROM orchestration_v2_projection_messages
                WHERE thread_id IN ({placeholders})
                  AND role = 'user'
                  AND COALESCE(json_extract(payload_json, '$.createdBy'), 'user') = 'user'
                  AND created_at >= ?
                ORDER BY created_at ASC
                """,
                (*touched_ids, start_iso),
            ):
                dt = parse_iso(row["created_at"])
                if dt is not None:
                    all_thread_msgs[row["thread_id"]].append(dt.timestamp())

            for c in top_completions_in_window:
                c_ts = c["completed_ts"]
                m_list = all_thread_msgs.get(c["thread_id"], [])
                next_ts = next((mt for mt in m_list if mt >= c_ts), None)
                if next_ts is None:
                    continue
                wait_sec = next_ts - c_ts
                if wait_sec <= 4 * 3600:
                    hitl_same_session.append(wait_sec)
                    if wait_sec >= 15 * 60:
                        hitl_long_examples.append({
                            "thread": c["title"][:70],
                            "project": c["project"],
                            "completed_at": fmt_local_time(c["completed_at"]),
                            "wait_min": round(wait_sec / 60.0, 1),
                        })
                else:
                    hitl_deferred.append(wait_sec)

        hitl_long_examples.sort(key=lambda x: x["wait_min"], reverse=True)

        waiting_inbox: list[dict] = []
        now_utc = datetime.now(timezone.utc)
        for row in conn.execute(
            """
            WITH active_top AS (
                SELECT thread_id, project_id, title
                FROM orchestration_v2_projection_threads
                WHERE deleted_at IS NULL
                  AND archived_at IS NULL
                  AND COALESCE(json_extract(payload_json, '$.lineage.relationshipToParent'), '') <> 'subagent'
                  AND json_extract(payload_json, '$.settledAt') IS NULL
                  AND COALESCE(json_extract(payload_json, '$.settledOverride'), '') <> 'settled'
            ),
            latest_run AS (
                SELECT r.thread_id, r.status, r.completed_at,
                       ROW_NUMBER() OVER (PARTITION BY r.thread_id ORDER BY r.ordinal DESC) AS rn
                FROM orchestration_v2_projection_runs r
                JOIN active_top a ON a.thread_id = r.thread_id
                WHERE r.status <> 'queued'
            ),
            latest_human AS (
                SELECT m.thread_id, MAX(m.created_at) AS last_human_at
                FROM orchestration_v2_projection_messages m
                JOIN active_top a ON a.thread_id = m.thread_id
                WHERE m.role = 'user'
                  AND COALESCE(json_extract(m.payload_json, '$.createdBy'), 'user') = 'user'
                GROUP BY m.thread_id
            )
            SELECT a.thread_id, a.project_id, a.title, lr.completed_at
            FROM active_top a
            JOIN latest_run lr ON lr.thread_id = a.thread_id AND lr.rn = 1
            LEFT JOIN latest_human lh ON lh.thread_id = a.thread_id
            WHERE lr.status = 'completed'
              AND lr.completed_at IS NOT NULL
              AND (lh.last_human_at IS NULL OR lh.last_human_at < lr.completed_at)
            ORDER BY lr.completed_at ASC
            """
        ):
            proj_name = projects.get(row["project_id"], row["project_id"])
            if project_filter and project_filter.lower() not in proj_name.lower():
                continue
            comp_dt = parse_iso(row["completed_at"])
            wait_min = round((now_utc - comp_dt).total_seconds() / 60.0, 1) if comp_dt else 0.0
            waiting_inbox.append({
                "thread_id": row["thread_id"],
                "project": proj_name,
                "title": (row["title"] or "(untitled)")[:80],
                "completed_at": fmt_local_dt(comp_dt),
                "waiting_minutes": wait_min,
            })

        live_running = 0
        for row in conn.execute(
            "SELECT COUNT(*) FROM orchestration_v2_projection_runs WHERE status IN ('running', 'starting', 'preparing')"
        ):
            live_running = int(row[0])

        prs: list[dict] = []
        for row in conn.execute(
            """
            SELECT thread_id, repository, number, url, linked_at, snapshot_json
            FROM projection_thread_pull_requests
            WHERE linked_at >= ? AND linked_at <= ?
            ORDER BY linked_at DESC
            """,
            (start_iso, end_iso),
        ):
            if row["thread_id"] not in threads:
                continue
            state = "unknown"
            if row["snapshot_json"]:
                try:
                    snap = json.loads(row["snapshot_json"])
                    state = str(snap.get("state") or "unknown").lower()
                except Exception:
                    pass
            prs.append({
                "repository": row["repository"],
                "number": row["number"],
                "url": row["url"],
                "state": state,
                "linked_at": fmt_local_dt(parse_iso(row["linked_at"])),
            })

        # Build per-top-level-thread records for v2 audit & triage.
        touched_top_ids = set(thread_prompts.keys()) | {
            r["root_thread_id"] for r in runs_in_window if r["root_thread_id"] in threads and not threads[r["root_thread_id"]]["is_subagent"]
        }
        thread_units: list[dict] = []
        for tid in sorted(touched_top_ids):
            th = threads.get(tid)
            if th is None or th["is_subagent"]:
                continue
            plist = thread_prompts.get(tid, [])
            est_comp = sum(min(180.0, max(12.0, tlen / 5.0)) for _, _, tlen in plist)
            est_read = len(plist) * 40.0
            thread_units.append({
                "unit_id": f"t3:{tid}",
                "thread_id": tid,
                "source": "t3code",
                "project": th["project"],
                "repo": th["project"],
                "title": th["title"],
                "prompt_count": len(plist),
                "first_prompts": [txt for _, txt, _ in plist[:2] if txt],
                "last_prompts": [txt for _, txt, _ in plist[-2:] if txt],
                "prompt_timestamps": [ts for ts, _, _ in plist],
                "agent_sec": round(root_thread_agent_sec.get(tid, 0.0), 1),
                "runs_count": root_thread_runs.get(tid, 0),
                "est_composing_sec": round(est_comp, 1),
                "est_reading_sec": round(est_read, 1),
            })

        projects_out = []
        for pname, ps in sorted(proj_stats.items(), key=lambda kv: kv[1]["agent_sec"], reverse=True):
            projects_out.append({
                "project": pname,
                "prompts": ps["prompts"],
                "runs_top_level": ps["runs_top"],
                "runs_subagent": ps["runs_sub"],
                "agent_minutes": round(ps["agent_sec"] / 60.0, 1),
                "threads_touched": len(ps["threads_touched"]),
                "threads_settled": ps["threads_settled"],
            })

        models_out = []
        for m in sorted(model_stats.values(), key=lambda x: x["agent_sec"], reverse=True):
            durs = m["durations"]
            models_out.append({
                "provider": m["provider"],
                "model": m["model"],
                "runs": m["runs"],
                "completed": m["completed"],
                "failed": m["failed"],
                "interrupted": m["interrupted"],
                "cancelled": m["cancelled"],
                "agent_minutes": round(m["agent_sec"] / 60.0, 1),
                "median_run_sec": round(statistics.median(durs), 1) if durs else None,
            })

        hourly_out = []
        for hkey in sorted(hourly.keys()):
            h = hourly[hkey]
            hourly_out.append({
                "hour": hkey,
                "prompts": h["prompts"],
                "prompts_desktop": h["prompts_desktop"],
                "prompts_mobile": h["prompts_mobile"],
                "runs_started": h["runs_started"],
                "agent_minutes": round(h["agent_sec"] / 60.0, 1),
                "distinct_threads": len(h["threads"]),
            })

        active_hours_count = len(active_hours_set)
        return {
            "available": True,
            "throughput": {
                "human_prompts": len(human_msgs),
                "prompts_desktop": prompts_desktop,
                "prompts_mobile": prompts_mobile,
                "active_hours": active_hours_count,
                "prompts_per_active_hour": round(len(human_msgs) / active_hours_count, 1) if active_hours_count else 0.0,
                "median_prompt_chars": int(round(statistics.median(prompt_lens))) if prompt_lens else 0,
                "top_level_threads_touched": len(touched_top_ids),
                "threads_created": threads_created,
                "threads_settled": threads_settled,
                "threads_archived": threads_archived,
            },
            "leverage": {
                "total_runs_started": sum(status_counts.values()),
                "status_breakdown": dict(status_counts),
                "total_agent_minutes": round(total_agent_sec / 60.0, 1),
                "top_level_agent_minutes": round(top_agent_sec / 60.0, 1),
                "subagent_minutes": round(sub_agent_sec / 60.0, 1),
                "wall_clock_agent_minutes": round(wall_agent_sec / 60.0, 1),
                "concurrency_multiplier": round(concurrency_mult, 2),
                "peak_concurrent_agents": peak_total,
                "peak_concurrent_top_level": peak_top,
                "peak_concurrent_subagents": peak_sub,
                "peak_at": fmt_local_dt(datetime.fromtimestamp(peak_ts, tz=timezone.utc)) if peak_ts else None,
                "minutes_at_1_agent": round(conc_1_sec / 60.0, 1),
                "minutes_at_2_to_3_agents": round(conc_2_3_sec / 60.0, 1),
                "minutes_at_4_plus_agents": round(conc_4p_sec / 60.0, 1),
            },
            "hitl_latency": {
                "same_session_replies": len(hitl_same_session),
                "median_wait_min": round(statistics.median(hitl_same_session) / 60.0, 1) if hitl_same_session else None,
                "p75_wait_min": round((percentile(hitl_same_session, 75) or 0.0) / 60.0, 1) if hitl_same_session else None,
                "p90_wait_min": round((percentile(hitl_same_session, 90) or 0.0) / 60.0, 1) if hitl_same_session else None,
                "waits_over_15m": sum(1 for x in hitl_same_session if x >= 15 * 60),
                "waits_over_60m": sum(1 for x in hitl_same_session if x >= 60 * 60),
                "deferred_over_4h": len(hitl_deferred),
                "longest_same_session_waits": hitl_long_examples[:5],
            },
            "focus_and_scatter": {
                "thread_switches": thread_switches,
                "switches_per_active_hour": round(thread_switches / active_hours_count, 1) if active_hours_count else 0.0,
                "max_distinct_threads_in_1h": max_threads_in_hour,
            },
            "live_state": {
                "running_now": live_running,
                "waiting_for_you_count": len(waiting_inbox),
                "waiting_for_you": waiting_inbox[:10],
            },
            "by_project": projects_out,
            "by_model": models_out,
            "prs_linked": prs,
            "hourly": hourly_out,
            "_internal": {
                "agent_intervals": merge_intervals(run_intervals_all),
                "top_completions": top_completions_in_window,
                "thread_units": thread_units,
                "human_msgs": human_msgs,
                "threads_by_id": {tid: {"title": th["title"], "project": th["project"]} for tid, th in threads.items() if not th["is_subagent"]},
            },
        }
    finally:
        conn.close()


def _find_buckets(buckets: dict, prefixes: tuple[str, ...]) -> list[str]:
    return sorted(bid for bid in buckets.keys() if any(bid.startswith(p) for p in prefixes))


def _state_at(intervals: list[tuple[float, float, dict]], t: float) -> dict | None:
    lo, hi = 0, len(intervals) - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        s, e, data = intervals[mid]
        if s <= t < e:
            return data
        if t < s:
            hi = mid - 1
        else:
            lo = mid + 1
    return None


_CHROMIUM_HINTS = ("chromium", "chrome", "vivaldi", "edge", "opera", "arc")
_FIREFOX_HINTS = ("firefox", "librewolf", "zen", "waterfox", "floorp")


def _browser_family(name: str) -> str:
    n = name.lower()
    if "brave" in n:
        return "brave"
    if any(h in n for h in _CHROMIUM_HINTS):
        return "chromium"
    if any(h in n for h in _FIREFOX_HINTS):
        return "firefox"
    if "qutebrowser" in n:
        return "qutebrowser"
    return ""


def _web_state_for_app(
    app_l: str,
    web_streams: list[tuple[str, str, list[tuple[float, float, dict]]]],
    web_merged: list[tuple[float, float, dict]],
    t: float,
) -> dict | None:
    """Resolve active web tab for a browser without cross-browser bucket clobbering."""
    if not web_streams:
        return None
    app_fam = _browser_family(app_l)
    if app_fam:
        same_fam = [(bid, fam, stream) for bid, fam, stream in web_streams if fam == app_fam]
        if same_fam:
            specific_hints = [h for h in BROWSER_APP_HINTS if h in app_l]
            ordered = sorted(
                same_fam,
                key=lambda item: (0 if any(h in item[0].lower() for h in specific_hints) else 1),
            )
            for _, _, stream in ordered:
                st = _state_at(stream, t)
                if st is not None:
                    return st
        # Fall back only to generic/unclassified web buckets (never an opposite browser family).
        for _, fam, stream in web_streams:
            if not fam:
                st = _state_at(stream, t)
                if st is not None:
                    return st
        return None
    return _state_at(web_merged, t)


def build_desktop_segments(
    aw: AWReader,
    start: datetime,
    end: datetime,
    cat_cfg: dict,
    keep_raw_urls: bool = False,
) -> dict:
    buckets = aw.buckets()
    if not buckets:
        return {"available": False, "error": "aw-server unreachable or has no buckets yet"}

    start_ts = start.timestamp()
    end_ts = end.timestamp()

    win_ids = _find_buckets(buckets, ("aw-watcher-window",))
    afk_ids = _find_buckets(buckets, ("aw-watcher-afk",))
    web_ids = _find_buckets(buckets, ("aw-watcher-web",))
    sess_ids = _find_buckets(buckets, ("aw-watcher-session",))
    media_ids = _find_buckets(buckets, ("aw-watcher-media",))
    pomo_ids = _find_buckets(buckets, ("aw-watcher-pomodoro",))
    marker_ids = _find_buckets(buckets, ("aw-watcher-markers",))
    input_ids = _find_buckets(buckets, ("aw-watcher-input",))
    term_ids = _find_buckets(buckets, ("aw-watcher-terminal",))
    t3_act_ids = _find_buckets(buckets, ("aw-watcher-t3-activity",))

    def load_intervals(ids: list[str]) -> list[tuple[float, float, dict]]:
        out: list[tuple[float, float, dict]] = []
        for bid in ids:
            for ev in aw.events(bid, start, end):
                iv = _ev_interval(ev, start_ts, end_ts)
                if iv is not None:
                    out.append((iv[0], iv[1], ev.get("data") or {}))
        out.sort(key=lambda x: x[0])
        return out

    win_ivs = load_intervals(win_ids)
    afk_ivs = load_intervals(afk_ids)
    web_ivs_by_bucket: list[tuple[str, str, list[tuple[float, float, dict]]]] = []
    web_ivs: list[tuple[float, float, dict]] = []
    for bid in web_ids:
        b_ivs = load_intervals([bid])
        b_meta = buckets.get(bid) if isinstance(buckets, dict) else None
        b_client = str(b_meta.get("client") or "") if isinstance(b_meta, dict) else ""
        # Strip `_<hostname>` before matching so hostnames like `archbox` never skew browser family.
        b_prefix = bid.split("_", 1)[0]
        web_ivs_by_bucket.append((bid, _browser_family(f"{b_prefix} {b_client}"), b_ivs))
        web_ivs.extend(b_ivs)
    web_ivs.sort(key=lambda x: x[0])
    sess_ivs = load_intervals(sess_ids)
    media_ivs = load_intervals(media_ids)
    pomo_ivs = load_intervals(pomo_ids)
    input_ivs = load_intervals(input_ids)
    term_ivs = load_intervals(term_ids)
    t3_act_ivs = load_intervals(t3_act_ids)

    markers: list[dict] = []
    for bid in marker_ids:
        for ev in aw.events(bid, start, end):
            dt = parse_iso(ev.get("timestamp"))
            if dt is None:
                continue
            d = ev.get("data") or {}
            markers.append({
                "timestamp": fmt_local_dt(dt),
                "ts": dt.timestamp(),
                "tag": str(d.get("tag") or ""),
                "note": str(d.get("note") or ""),
            })
    markers.sort(key=lambda x: x["ts"])

    cuts_set: set[float] = set()
    for group in (win_ivs, afk_ivs, web_ivs, sess_ivs, media_ivs, input_ivs, term_ivs):
        for s, e, _ in group:
            cuts_set.add(s)
            cuts_set.add(e)
    cuts = sorted(cuts_set)

    def normalize_stream(ivs: list[tuple[float, float, dict]]) -> list[tuple[float, float, dict]]:
        if not ivs:
            return []
        res: list[tuple[float, float, dict]] = []
        for s, e, d in sorted(ivs, key=lambda x: x[0]):
            if res and s < res[-1][1]:
                ps, pe, pd = res[-1]
                if s > ps:
                    res[-1] = (ps, s, pd)
                else:
                    res.pop()
            if e > s:
                res.append((s, e, d))
        return res

    win_n = normalize_stream(win_ivs)
    afk_n = normalize_stream(afk_ivs)
    web_n = normalize_stream(web_ivs)
    web_streams = [(bid, fam, normalize_stream(b_ivs)) for bid, fam, b_ivs in web_ivs_by_bucket]
    sess_n = normalize_stream(sess_ivs)
    media_n = normalize_stream(media_ivs)
    input_n = normalize_stream(input_ivs)
    term_n = normalize_stream(term_ivs)

    segments: list[dict] = []
    afk_sec = 0.0
    passive_idle_sec = 0.0
    locked_sleep_sec = 0.0
    call_sec = 0.0
    media_only_sec = 0.0

    for i in range(len(cuts) - 1):
        s, e = cuts[i], cuts[i + 1]
        dur = e - s
        if dur < 0.25:
            continue
        mid = (s + e) / 2.0

        sess = _state_at(sess_n, mid)
        if sess and sess.get("status") in ("sleeping", "locked"):
            locked_sleep_sec += dur
            continue

        afk = _state_at(afk_n, mid)
        is_afk = bool(afk and afk.get("status") == "afk")
        media = _state_at(media_n, mid)
        media_status = str(media.get("status") or "idle") if media else "idle"
        inp = _state_at(input_n, mid)
        cadence = str(inp.get("cadence_state") or "") if inp else ""

        win = _state_at(win_n, mid)
        web = _state_at(web_n, mid)
        term = _state_at(term_n, mid)

        if is_afk:
            if media_status == "call":
                call_sec += dur
                segments.append({
                    "s": s, "e": e, "dur": dur,
                    "app": str(media.get("mic_apps") or "call"),
                    "title": "Active voice/video call",
                    "domain": "", "url": "", "fg_cmd": "", "fg_cwd": "", "git_repo": "",
                    "category": "calls",
                    "state": "call",
                    "cadence": "call",
                })
            elif media_status == "media":
                media_only_sec += dur
                title = str(media.get("media_title") or media.get("audio_apps") or "Media playback")
                app = str(media.get("media_player") or media.get("audio_apps") or "media")
                media_web = _web_state_for_app(app.lower(), web_streams, web_n, mid)
                dom, clean_url = sanitize_url(media_web.get("url") if media_web else "", keep_raw_urls)
                cat = classify_event(app, title, dom, cat_cfg)
                if cat == "other":
                    cat = "media"
                segments.append({
                    "s": s, "e": e, "dur": dur,
                    "app": app, "title": title,
                    "domain": dom, "url": clean_url, "fg_cmd": "", "fg_cwd": "", "git_repo": "",
                    "category": cat,
                    "state": "media",
                    "cadence": "media",
                })
            else:
                afk_sec += dur
            continue

        # Fine-grained passive idle from evdev (>25s zero input, not in call/media).
        if cadence == "passive_idle" and media_status not in ("call", "media"):
            passive_idle_sec += dur
            continue

        if win is None and web is None:
            continue

        app = str((win or {}).get("app") or "unknown")
        title = str((win or {}).get("title") or "")
        dom = ""
        clean_url = ""
        fg_cmd = ""
        fg_cwd = ""
        git_repo = ""

        app_l = app.lower()
        is_browser = any(h in app_l for h in BROWSER_APP_HINTS)
        is_terminal = any(h in app_l for h in TERMINAL_APP_HINTS)

        if is_browser:
            web = _web_state_for_app(app_l, web_streams, web_n, mid)

        if web is not None and (is_browser or win is None):
            dom, clean_url = sanitize_url(str(web.get("url") or ""), keep_raw_urls)
            if web.get("title"):
                title = str(web.get("title"))

        if term is not None and is_terminal:
            fg_cmd = str(term.get("fg_cmd") or "")
            fg_cwd = str(term.get("fg_cwd") or "")
            git_repo = str(term.get("git_repo") or "")

        if media_status == "call":
            cat = "calls"
            call_sec += dur
        else:
            cat = classify_event(app, title, dom, cat_cfg, path_hint=f"{fg_cwd} {git_repo}")

        segments.append({
            "s": s, "e": e, "dur": dur,
            "app": app,
            "title": title[:160],
            "domain": dom,
            "url": clean_url[:220],
            "fg_cmd": fg_cmd,
            "fg_cwd": fg_cwd,
            "git_repo": git_repo,
            "category": cat,
            "state": "active",
            "cadence": cadence or "unknown",
        })

    merged: list[dict] = []
    for seg in segments:
        if merged:
            prev = merged[-1]
            if (
                seg["s"] - prev["e"] <= 1.5
                and prev["app"] == seg["app"]
                and prev["domain"] == seg["domain"]
                and prev["category"] == seg["category"]
                and prev["title"] == seg["title"]
                and prev["git_repo"] == seg["git_repo"]
                and prev["fg_cmd"] == seg["fg_cmd"]
                and prev["cadence"] == seg["cadence"]
            ):
                prev["e"] = seg["e"]
                prev["dur"] = prev["e"] - prev["s"]
                continue
        merged.append(seg)

    pomo_focus_ivs = [
        (s, e) for s, e, d in pomo_ivs
        if d.get("running") and d.get("phase") == "focus"
    ]

    return {
        "available": True,
        "buckets_found": {
            "window": win_ids,
            "afk": afk_ids,
            "web": web_ids,
            "session": sess_ids,
            "media": media_ids,
            "pomodoro": pomo_ids,
            "markers": marker_ids,
            "input": input_ids,
            "terminal": term_ids,
            "t3_activity": t3_act_ids,
        },
        "segments": merged,
        "t3_activity_events": t3_act_ivs,
        "input_events": input_ivs,
        "media_events": media_n,
        "afk_events": afk_n,
        "session_events": sess_n,
        "has_input_cadence": bool(input_ivs),
        "has_terminal_context": bool(term_ivs),
        "has_t3_activity_hook": bool(t3_act_ivs),
        "afk_sec": afk_sec,
        "passive_idle_sec": passive_idle_sec,
        "locked_sleep_sec": locked_sleep_sec,
        "call_sec": call_sec,
        "media_only_sec": media_only_sec,
        "markers": markers,
        "pomo_focus_ivs": merge_intervals(pomo_focus_ivs),
    }


def compute_desktop_metrics(
    desktop: dict,
    cat_cfg: dict,
    drift_min_minutes: float = 5.0,
    agent_intervals: list[tuple[float, float]] | None = None,
) -> dict:
    if not desktop.get("available"):
        return {"available": False, "error": desktop.get("error", "ActivityWatch unavailable")}

    segs: list[dict] = desktop["segments"]
    productive_cats = set(cat_cfg["productive_categories"])
    infra_cats = set(cat_cfg.get("infra_categories", ["infra-overhead"]))
    drift_cats = set(cat_cfg["drift_categories"])

    active_sec = sum(s["dur"] for s in segs)
    by_cat: dict[str, float] = defaultdict(float)
    by_app: dict[str, float] = defaultdict(float)
    by_domain: dict[str, float] = defaultdict(float)
    by_repo: dict[str, float] = defaultdict(float)
    hourly_prod: dict[str, float] = defaultdict(float)
    tz = local_tz()

    for s in segs:
        by_cat[s["category"]] += s["dur"]
        by_app[s["app"]] += s["dur"]
        if s["domain"]:
            by_domain[s["domain"]] += s["dur"]
        if s.get("git_repo"):
            by_repo[s["git_repo"]] += s["dur"]
        if s["category"] in productive_cats:
            hk = datetime.fromtimestamp(s["s"], tz=timezone.utc).astimezone(tz).strftime("%Y-%m-%d %H:00")
            hourly_prod[hk] += s["dur"]

    significant = [s for s in segs if s["dur"] >= 3.0]
    switch_times: list[float] = []
    for i in range(1, len(significant)):
        prev, cur = significant[i - 1], significant[i]
        if cur["s"] - prev["e"] > 60.0:
            continue
        key_p = (prev["app"].lower(), prev["domain"].lower(), prev.get("git_repo", "").lower())
        key_c = (cur["app"].lower(), cur["domain"].lower(), cur.get("git_repo", "").lower())
        if key_p != key_c:
            switch_times.append(cur["s"])

    switches_per_hr = (len(switch_times) / (active_sec / 3600.0)) if active_sec >= 60 else 0.0

    bursts: list[dict] = []
    i = 0
    while i < len(switch_times):
        j = i
        while j < len(switch_times) and switch_times[j] - switch_times[i] <= 600.0:
            j += 1
        count = j - i
        if count >= 12:
            bursts.append({
                "start": fmt_local_time(datetime.fromtimestamp(switch_times[i], tz=timezone.utc)),
                "end": fmt_local_time(datetime.fromtimestamp(switch_times[j - 1], tz=timezone.utc)),
                "switches_in_10m": count,
            })
            i = j
        else:
            i += 1

    prod_ivs = [(s["s"], s["e"]) for s in segs if s["category"] in productive_cats]
    focus_streaks = merge_intervals(prod_ivs, max_gap=25.0)
    streaks_15m = [iv for iv in focus_streaks if (iv[1] - iv[0]) >= 15 * 60]
    streaks_30m = [iv for iv in focus_streaks if (iv[1] - iv[0]) >= 30 * 60]
    longest_iv = max(focus_streaks, key=lambda iv: iv[1] - iv[0], default=None)
    longest_streak = None
    if longest_iv:
        longest_streak = {
            "start": fmt_local_time(datetime.fromtimestamp(longest_iv[0], tz=timezone.utc)),
            "end": fmt_local_time(datetime.fromtimestamp(longest_iv[1], tz=timezone.utc)),
            "minutes": round((longest_iv[1] - longest_iv[0]) / 60.0, 1),
        }

    startup_lag_min = None
    if segs:
        first_active = segs[0]["s"]
        first_focus = next((iv[0] for iv in focus_streaks if (iv[1] - iv[0]) >= 10 * 60), None)
        if first_focus is not None:
            startup_lag_min = round(max(0.0, first_focus - first_active) / 60.0, 1)

    drift_segs = [s for s in segs if s["category"] in drift_cats]
    drift_merged = merge_intervals([(s["s"], s["e"]) for s in drift_segs], max_gap=60.0)
    drift_episodes: list[dict] = []
    for ds, de in drift_merged:
        dur = de - ds
        if dur < drift_min_minutes * 60.0:
            continue
        dest_counts: Counter[str] = Counter()
        for s in drift_segs:
            if s["e"] > ds and s["s"] < de:
                label = s["domain"] or s.get("git_repo") or s["app"]
                dest_counts[label] += s["dur"]
        preceding = None
        for s in reversed(segs):
            if s["e"] <= ds + 1.0 and s["category"] not in drift_cats and s["dur"] >= 5.0:
                preceding = {
                    "app": s["app"],
                    "domain": s["domain"],
                    "git_repo": s.get("git_repo", ""),
                    "title": s["title"][:80],
                    "category": s["category"],
                }
                break
        t3_running = False
        if agent_intervals:
            t3_running = any(a_s <= ds <= a_e for a_s, a_e in agent_intervals)
        drift_episodes.append({
            "start": fmt_local_time(datetime.fromtimestamp(ds, tz=timezone.utc)),
            "end": fmt_local_time(datetime.fromtimestamp(de, tz=timezone.utc)),
            "minutes": round(dur / 60.0, 1),
            "top_destinations": [k for k, _ in dest_counts.most_common(3)],
            "preceded_by": preceding,
            "t3_agent_running_at_start": t3_running,
        })

    best_hours = [
        {"hour": h, "productive_minutes": round(sec / 60.0, 1)}
        for h, sec in sorted(hourly_prod.items(), key=lambda kv: kv[1], reverse=True)[:5]
    ]

    def fmt_breakdown(d: dict[str, float], limit: int = 12) -> list[dict]:
        items = [(k, v) for k, v in sorted(d.items(), key=lambda kv: kv[1], reverse=True) if v > 0][:limit]
        return [
            {
                "name": k,
                "minutes": round(v / 60.0, 1),
                "pct": round(100.0 * v / active_sec, 1) if active_sec > 0 else 0.0,
            }
            for k, v in items
        ]

    return {
        "available": True,
        "totals": {
            "active_minutes": round(active_sec / 60.0, 1),
            "productive_minutes": round(sum(by_cat.get(c, 0.0) for c in productive_cats) / 60.0, 1),
            "infra_overhead_minutes": round(sum(by_cat.get(c, 0.0) for c in infra_cats) / 60.0, 1),
            "drift_and_off_task_minutes": round(sum(by_cat.get(c, 0.0) for c in drift_cats) / 60.0, 1),
            "drift_minutes": round(sum(by_cat.get(c, 0.0) for c in drift_cats) / 60.0, 1),
            "call_minutes": round(desktop["call_sec"] / 60.0, 1),
            "passive_idle_minutes": round(desktop["passive_idle_sec"] / 60.0, 1),
            "afk_minutes": round(desktop["afk_sec"] / 60.0, 1),
            "locked_sleep_minutes": round(desktop["locked_sleep_sec"] / 60.0, 1),
        },
        "by_category": fmt_breakdown(by_cat, limit=15),
        "top_apps": fmt_breakdown(by_app, limit=10),
        "top_domains": fmt_breakdown(by_domain, limit=10),
        "top_terminal_repos": fmt_breakdown(by_repo, limit=10),
        "attention": {
            "context_switches": len(switch_times),
            "switches_per_active_hour": round(switches_per_hr, 1),
            "ping_pong_bursts": bursts[:10],
            "focus_streaks_15m_plus": len(streaks_15m),
            "focus_streaks_30m_plus": len(streaks_30m),
            "minutes_in_15m_plus_streaks": round(sum(e - s for s, e in streaks_15m) / 60.0, 1),
            "longest_focus_streak": longest_streak,
            "startup_lag_minutes": startup_lag_min,
            "best_focus_hours": best_hours,
        },
        "drift_episodes": drift_episodes,
        "markers": [
            {"timestamp": m["timestamp"], "tag": m["tag"], "note": m["note"]}
            for m in desktop["markers"]
        ],
    }


def compute_correlation(desktop: dict, t3: dict, cat_cfg: dict) -> dict:
    if not desktop.get("available") or not t3.get("available"):
        return {
            "available": False,
            "desktop_available": bool(desktop.get("available")),
            "t3_available": bool(t3.get("available")),
        }

    segs: list[dict] = desktop["segments"]
    agent_ivs: list[tuple[float, float]] = t3["_internal"]["agent_intervals"]
    top_comps: list[dict] = t3["_internal"]["top_completions"]
    pomo_ivs: list[tuple[float, float]] = desktop["pomo_focus_ivs"]
    productive_cats = set(cat_cfg["productive_categories"])
    drift_cats = set(cat_cfg["drift_categories"])

    while_agent_by_cat: dict[str, float] = defaultdict(float)
    for s in segs:
        ov = interval_overlap_total([(s["s"], s["e"])], agent_ivs)
        if ov > 0:
            while_agent_by_cat[s["category"]] += ov
    total_while_agent = sum(while_agent_by_cat.values())
    wall_agent = sum(e - s for s, e in agent_ivs)

    at_completion_cats: Counter[str] = Counter()
    at_completion_dests: Counter[str] = Counter()
    return_to_t3_sec: list[float] = []
    for c in top_comps:
        ct = c["completed_ts"]
        seg_at = next((s for s in segs if s["s"] <= ct <= s["e"]), None)
        if seg_at is None:
            at_completion_cats["afk_or_untracked"] += 1
            continue
        at_completion_cats[seg_at["category"]] += 1
        dest = seg_at["domain"] or seg_at.get("git_repo") or seg_at["app"]
        at_completion_dests[dest] += 1
        if "t3code" in seg_at["app"].lower():
            return_to_t3_sec.append(0.0)
        else:
            next_t3 = next((s["s"] for s in segs if s["s"] >= ct and "t3code" in s["app"].lower()), None)
            if next_t3 is not None and (next_t3 - ct) <= 2 * 3600:
                return_to_t3_sec.append(next_t3 - ct)

    pomo_total_sec = sum(e - s for s, e in pomo_ivs)
    pomo_prod_sec = 0.0
    pomo_drift_sec = 0.0
    if pomo_total_sec > 0:
        for s in segs:
            ov = interval_overlap_total([(s["s"], s["e"])], pomo_ivs)
            if ov <= 0:
                continue
            if s["category"] in productive_cats:
                pomo_prod_sec += ov
            elif s["category"] in drift_cats:
                pomo_drift_sec += ov

    return {
        "available": True,
        "while_t3_agents_running": {
            "wall_clock_agent_minutes": round(wall_agent / 60.0, 1),
            "active_screen_minutes": round(total_while_agent / 60.0, 1),
            "by_category": [
                {
                    "category": k,
                    "minutes": round(v / 60.0, 1),
                    "pct_of_active": round(100.0 * v / total_while_agent, 1) if total_while_agent > 0 else 0.0,
                }
                for k, v in sorted(while_agent_by_cat.items(), key=lambda kv: kv[1], reverse=True)
            ],
        },
        "at_t3_run_completion": {
            "completions_checked": len(top_comps),
            "where_you_were_by_category": dict(at_completion_cats),
            "top_apps_or_domains": [{"name": k, "count": v} for k, v in at_completion_dests.most_common(6)],
            "median_return_to_t3_min": round(statistics.median(return_to_t3_sec) / 60.0, 1) if return_to_t3_sec else None,
            "p90_return_to_t3_min": round((percentile(return_to_t3_sec, 90) or 0.0) / 60.0, 1) if return_to_t3_sec else None,
        },
        "pomodoro_alignment": {
            "focus_minutes_scheduled": round(pomo_total_sec / 60.0, 1),
            "productive_minutes": round(pomo_prod_sec / 60.0, 1),
            "drift_minutes": round(pomo_drift_sec / 60.0, 1),
            "alignment_pct": round(100.0 * pomo_prod_sec / pomo_total_sec, 1) if pomo_total_sec > 0 else None,
        },
    }


def _comms_hub_get(path: str, timeout: float = 3.5) -> dict | list | None:
    url_file = DEFAULT_COMMS_DIR / "url"
    tok_file = DEFAULT_COMMS_DIR / "ben.token"
    if not url_file.exists() or not tok_file.exists():
        return None
    try:
        base = url_file.read_text(encoding="utf-8").strip().rstrip("/")
        tok = tok_file.read_text(encoding="utf-8").strip()
        req = urllib.request.Request(
            f"{base}{path}",
            headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def fetch_comms_hub_scorecard(start: datetime, end: datetime) -> tuple[dict, str]:
    """Read-only pull of external outputs (outbound sent, replies, meetings) + today's P0 context."""
    start_ts = start.timestamp()
    end_ts = end.timestamp()
    out: dict = {
        "available": False,
        "outbound_drafts_sent": 0,
        "outbound_sent_by_channel": {},
        "direct_outbound_messages": 0,
        "inbound_replies_received": 0,
        "pending_approval_drafts": 0,
        "meetings_in_window": [],
    }
    ctx_lines: list[str] = []

    stats = _comms_hub_get("/api/v1/outbound/stats")
    if isinstance(stats, dict):
        out["available"] = True
        by_stage = stats.get("byStage") or {}
        out["pending_approval_drafts"] = int(by_stage.get("pending_approval") or 0)

    drafts = _comms_hub_get("/api/v1/outbound/drafts?status=sent&limit=100")
    if isinstance(drafts, dict):
        out["available"] = True
        by_chan: Counter[str] = Counter()
        for d in drafts.get("drafts") or []:
            dt = parse_iso(d.get("sentAt") or d.get("updatedAt") or d.get("createdAt"))
            if dt and start_ts <= dt.timestamp() <= end_ts:
                ch = str(d.get("channel") or "email").lower()
                by_chan[ch] += 1
        out["outbound_drafts_sent"] = sum(by_chan.values())
        out["outbound_sent_by_channel"] = dict(by_chan)

    raw_out = _comms_hub_get("/api/v1/raw?direction=outbound&limit=100")
    if isinstance(raw_out, dict):
        out["available"] = True
        cnt = 0
        for ev in raw_out.get("events") or []:
            dt = parse_iso(ev.get("receivedAt") or ev.get("occurredAt") or ev.get("timestamp") or ev.get("createdAt"))
            if dt and start_ts <= dt.timestamp() <= end_ts:
                cnt += 1
        out["direct_outbound_messages"] = cnt

    raw_in = _comms_hub_get("/api/v1/raw?direction=inbound&limit=100")
    if isinstance(raw_in, dict):
        cnt = 0
        for ev in raw_in.get("events") or []:
            dt = parse_iso(ev.get("receivedAt") or ev.get("occurredAt") or ev.get("timestamp") or ev.get("createdAt"))
            if dt and start_ts <= dt.timestamp() <= end_ts:
                cnt += 1
        out["inbound_replies_received"] = cnt

    cal = _comms_hub_get("/api/v1/agent/calendar?days=7")
    if isinstance(cal, dict):
        out["available"] = True
        for ev in cal.get("events") or []:
            st = parse_iso(ev.get("startAt"))
            if st and start_ts <= st.timestamp() <= end_ts:
                title = str(ev.get("title") or "")[:90]
                out["meetings_in_window"].append({"start": fmt_local_time(st), "title": title})
                ctx_lines.append(f"Meeting: {title} ({fmt_local_time(st)})")

    work = _comms_hub_get("/api/v1/agent/work?limit=8")
    if isinstance(work, dict):
        for item in (work.get("items") or [])[:5]:
            if item.get("status") != "dismissed" and item.get("lane") == "critical":
                ctx_lines.append(f"Critical card: {str(item.get('title') or '')[:90]}")

    return out, "\n".join(ctx_lines[:10])


def collect_local_git_commits(start: datetime, end: datetime) -> dict:
    """Fast local git commit count across Graphide, NixOS, and personal repos in window."""
    since_arg = start.isoformat()
    until_arg = end.isoformat()
    home = Path.home()

    candidates: list[tuple[str, Path, str]] = []
    # Graphide product repos
    gh_root = home / "Projects" / "graphide"
    if gh_root.is_dir():
        for child in sorted(gh_root.iterdir()):
            if child.is_dir() and (child / ".git").exists():
                cat = "infra_nix" if child.name in ("comms-hub-ben", "agent-hq") else "graphide_prod"
                candidates.append((child.name, child, cat))
    # NixOS repo
    if (home / "nixos" / ".git").exists():
        candidates.append(("nixos", home / "nixos", "infra_nix"))
    # Known personal repos
    for p_rel in ("Projects/mic", "Documents/SecuriCats"):
        pp = home / p_rel
        if (pp / ".git").exists():
            candidates.append((pp.name, pp, "personal"))

    by_group: dict[str, list[dict]] = {"graphide_prod": [], "infra_nix": [], "personal": []}
    for name, repo_path, group in candidates:
        try:
            res = subprocess.run(
                [
                    "git", "-C", str(repo_path), "log",
                    f"--since={since_arg}", f"--until={until_arg}",
                    "--no-merges", "--format=%h\t%ae\t%s", "-n", "40",
                ],
                capture_output=True,
                text=True,
                timeout=1.5,
            )
            if res.returncode != 0 or not res.stdout.strip():
                continue
            for line in res.stdout.splitlines():
                parts = line.split("\t", 2)
                if len(parts) != 3:
                    continue
                sha, email, subj = parts
                # Count commits authored by Ben (or local user).
                if not any(tok in email.lower() for tok in ("ben", "mcintyre", "greencheetah", "graphide")):
                    continue
                by_group[group].append({"repo": name, "sha": sha, "subject": subj[:90]})
        except Exception:
            continue

    return {
        "graphide_prod_commits": len(by_group["graphide_prod"]),
        "infra_nix_commits": len(by_group["infra_nix"]),
        "personal_commits": len(by_group["personal"]),
        "by_repo": dict(Counter(c["repo"] for g in by_group.values() for c in g).most_common(10)),
        "recent_prod_commits": by_group["graphide_prod"][:8],
    }


def _partition_cli_terminal_segments(
    cli_sessions: list[dict],
    term_segs_by_repo: dict[str, list[tuple[int, dict]]],
    buffer_sec: float = 180.0,
) -> tuple[dict[str, dict], dict[int, str]]:
    """Partition repo terminal segments across CLI sessions without double-counting."""
    sessions_by_repo: dict[str, list[dict]] = defaultdict(list)
    for cs in cli_sessions:
        sessions_by_repo[cs["repo"].lower()].append(cs)

    term_by_uid: dict[str, dict] = {}
    seg_uid_by_idx: dict[int, str] = {}

    def _session_span(cs: dict) -> tuple[float | None, float | None]:
        pts = cs.get("prompt_timestamps") or []
        s0 = cs.get("first_ts")
        if s0 is None and pts:
            s0 = min(pts)
        s1 = cs.get("last_ts")
        if s1 is None and pts:
            s1 = max(pts)
        return s0, s1

    def _fg_source(fg_cmd: str) -> str:
        fg_l = fg_cmd.lower()
        if "claude" in fg_l:
            return "claude-cli"
        if "codex" in fg_l:
            return "codex-cli"
        return ""

    def _narrow_by_fg(cands: list[dict], fg_cmd: str) -> list[dict]:
        src = _fg_source(fg_cmd)
        if len(cands) <= 1 or not src:
            return cands
        n = [s for s in cands if s.get("source") == src]
        return n if n else cands

    def _add_share(uid: str, seg: dict, weight: float) -> None:
        rec = term_by_uid.setdefault(uid, {"comp": 0.0, "read": 0.0, "visits": 0, "last_end": 0.0})
        share_dur = seg["dur"] * weight
        if seg.get("cadence") == "typing":
            rec["comp"] += share_dur
        else:
            rec["read"] += share_dur
        if rec["last_end"] == 0.0 or seg["s"] - rec["last_end"] > 20.0:
            rec["visits"] += 1
        rec["last_end"] = max(rec["last_end"], seg["e"])

    for rkey, repo_sessions in sessions_by_repo.items():
        repo_segs = term_segs_by_repo.get(rkey)
        if not repo_segs:
            continue
        if len(repo_sessions) == 1:
            uid = repo_sessions[0]["unit_id"]
            for seg_idx, seg in repo_segs:
                _add_share(uid, seg, 1.0)
                seg_uid_by_idx[seg_idx] = uid
            continue

        spans = [(cs, *_session_span(cs)) for cs in repo_sessions]
        for seg_idx, seg in repo_segs:
            seg_s, seg_e = seg["s"], seg["e"]
            seg_mid = (seg_s + seg_e) / 2.0
            fg_cmd = str(seg.get("fg_cmd") or "")

            fg_src = _fg_source(fg_cmd)
            exact = [
                cs for cs, s0, s1 in spans
                if s0 is not None and s1 is not None and seg_e >= s0 and seg_s <= s1
            ]
            exact = _narrow_by_fg(exact, fg_cmd)
            # If fg_cmd names a specific CLI (claude/codex) and no exact-overlap session matches it,
            # allow a buffered session of that CLI to win over an unrelated long-running session.
            if exact and (not fg_src or any(s.get("source") == fg_src for s in exact)):
                targets = exact
            else:
                buffered = [
                    (cs, s0, s1) for cs, s0, s1 in spans
                    if s0 is not None and s1 is not None and seg_e >= s0 - buffer_sec and seg_s <= s1 + buffer_sec
                ]
                if fg_src and exact:
                    buffered = [(c, s0, s1) for c, s0, s1 in buffered if c.get("source") == fg_src]
                if buffered:
                    narrowed_cs = _narrow_by_fg([c for c, _, _ in buffered], fg_cmd)
                    narrowed_ids = {c["unit_id"] for c in narrowed_cs}
                    buffered = [(c, s0, s1) for c, s0, s1 in buffered if c["unit_id"] in narrowed_ids]

                    def _dist(s0: float, s1: float) -> float:
                        if s0 <= seg_mid <= s1:
                            return 0.0
                        return min(abs(seg_mid - s0), abs(seg_mid - s1))

                    min_d = min(_dist(s0, s1) for _, s0, s1 in buffered)
                    targets = [c for c, s0, s1 in buffered if abs(_dist(s0, s1) - min_d) <= 1.0]
                elif exact:
                    targets = exact
                else:
                    targets = _narrow_by_fg(repo_sessions, fg_cmd)

            total_w = sum(max(1, int(cs.get("prompt_count") or 1)) for cs in targets)
            primary = max(targets, key=lambda cs: (int(cs.get("prompt_count") or 1), cs["unit_id"]))
            seg_uid_by_idx[seg_idx] = primary["unit_id"]
            for cs in targets:
                w = max(1, int(cs.get("prompt_count") or 1)) / total_w
                _add_share(cs["unit_id"], seg, w)

    return term_by_uid, seg_uid_by_idx


def compute_audit(
    start: datetime,
    end: datetime,
    window_label: str,
    aw: AWReader,
    cat_cfg: dict,
    use_llm: bool = True,
    keep_raw_urls: bool = False,
    t3: dict | None = None,
    desktop_raw: dict | None = None,
    cli_sessions: list[dict] | None = None,
    comms_scorecard: dict | None = None,
    comms_context: str | None = None,
    git_scorecard: dict | None = None,
) -> dict:
    if t3 is None:
        t3 = compute_t3_metrics(start, end)
    if desktop_raw is None:
        desktop_raw = build_desktop_segments(aw, start, end, cat_cfg, keep_raw_urls=keep_raw_urls)
    if cli_sessions is None:
        cli_sessions = load_cli_agent_sessions(start, end)
    if comms_scorecard is None or comms_context is None:
        cs_fetched, cc_fetched = fetch_comms_hub_scorecard(start, end)
        if comms_scorecard is None:
            comms_scorecard = cs_fetched
        if comms_context is None:
            comms_context = cc_fetched
    if git_scorecard is None:
        git_scorecard = collect_local_git_commits(start, end)

    has_t3_hook = bool(desktop_raw.get("has_t3_activity_hook"))
    has_input_cadence = bool(desktop_raw.get("has_input_cadence"))
    has_aw_window = bool(desktop_raw.get("available") and desktop_raw.get("segments"))

    # Extract today's explicit `p0` markers to inject into Tier-2 triage context.
    p0_markers = [
        str(m.get("note") or "").strip()
        for m in (desktop_raw.get("markers") or [])
        if str(m.get("tag") or "").strip().lower() == "p0" and str(m.get("note") or "").strip()
    ]

    t3_thread_units = t3.get("_internal", {}).get("thread_units", []) if t3.get("available") else []
    known_threads_by_id = t3.get("_internal", {}).get("threads_by_id", {}) if t3.get("available") else {}
    # Title lookup for legacy pre-fix T3 hook events where thread_id accidentally captured environmentId.
    title_to_tid: dict[str, str] = {}
    for tid_k, th_info in known_threads_by_id.items():
        tl = str(th_info.get("title") or "").strip().lower()
        if tl:
            title_to_tid[tl] = tid_k

    # Aggregate exact per-thread T3 hook telemetry when available.
    t3_hook_by_tid: dict[str, dict] = {}
    t3_hook_events_chrono: list[tuple[float, float, str, str]] = []
    if has_t3_hook:
        for s, e, d in desktop_raw["t3_activity_events"]:
            st = str(d.get("state") or "")
            if st not in ("composing", "reading", "reviewing", "waiting"):
                continue
            tid = str(d.get("thread_id") or "")
            ev_title = str(d.get("title") or "").strip()
            if tid and known_threads_by_id and tid not in known_threads_by_id and ev_title:
                matched_tid = title_to_tid.get(ev_title.lower())
                if matched_tid:
                    tid = matched_tid
                else:
                    # Avoid collapsing multiple distinct threads onto one environmentId.
                    tid = f"title:{ev_title.lower()[:60]}"
            dur = e - s
            if not tid:
                continue
            rec = t3_hook_by_tid.setdefault(tid, {
                "composing_sec": 0.0,
                "reading_sec": 0.0,
                "reviewing_sec": 0.0,
                "waiting_sec": 0.0,
                "keystrokes": 0,
                "pastes": 0,
                "visits": 0,
                "last_end": 0.0,
                "title": ev_title,
                "project": str(d.get("project") or ""),
            })
            rec[f"{st}_sec"] += dur
            rec["keystrokes"] += int(d.get("keystroke_count") or 0)
            rec["pastes"] += int(d.get("paste_count") or 0)
            if rec["last_end"] == 0.0 or s - rec["last_end"] > 15.0:
                rec["visits"] += 1
            rec["last_end"] = max(rec["last_end"], e)
            t3_hook_events_chrono.append((s, e, f"t3:{tid}", st))

    # Build unified work units list.
    units: list[dict] = []
    seen_t3_ids: set[str] = set()

    # Window fallback mapping for T3 threads if renderer hook wasn't active yet or missed a thread.
    t3_win_sec_by_title: dict[str, dict] = defaultdict(lambda: {"sec": 0.0, "comp": 0.0, "read": 0.0, "visits": 0, "last_end": 0.0})
    if has_aw_window:
        for seg in desktop_raw["segments"]:
            if "t3code" not in seg["app"].lower():
                continue
            tkey = seg["title"].strip().lower()
            rec = t3_win_sec_by_title[tkey]
            rec["sec"] += seg["dur"]
            if seg.get("cadence") == "typing":
                rec["comp"] += seg["dur"]
            else:
                rec["read"] += seg["dur"]
            if rec["last_end"] == 0.0 or seg["s"] - rec["last_end"] > 20.0:
                rec["visits"] += 1
            rec["last_end"] = seg["e"]

    for tu in t3_thread_units:
        tid = tu["thread_id"]
        seen_t3_ids.add(tid)
        hk = t3_hook_by_tid.get(tid)
        if hk is not None:
            comp_s = hk["composing_sec"]
            read_s = hk["reading_sec"]
            rev_s = hk["reviewing_sec"]
            wait_s = hk["waiting_sec"]
            visits = hk["visits"]
            measured = "exact_t3_hook"
        else:
            # Try matching aw-watcher-window title "<project> / <title>"
            matched_win = None
            title_l = tu["title"].lower()[:36]
            for wk, wrec in t3_win_sec_by_title.items():
                if title_l and title_l in wk:
                    matched_win = wrec
                    break
            if matched_win is not None and matched_win["sec"] > 0:
                comp_s = matched_win["comp"]
                read_s = matched_win["read"]
                rev_s = 0.0
                wait_s = 0.0
                visits = matched_win["visits"]
                measured = "aw_window_input" if has_input_cadence else "aw_window"
            else:
                comp_s = tu["est_composing_sec"]
                read_s = tu["est_reading_sec"]
                rev_s = 0.0
                wait_s = 0.0
                visits = max(1, len(tu["prompt_timestamps"])) if tu["prompt_timestamps"] else 1
                measured = "estimated_pre_v2"

        human_s = comp_s + read_s + rev_s + wait_s
        units.append({
            "unit_id": tu["unit_id"],
            "source": "t3code",
            "project": tu["project"],
            "repo": tu["project"],
            "cwd": "",
            "domain": "",
            "category": classify_event("t3code", f"{tu['project']} / {tu['title']}", "", cat_cfg),
            "title": tu["title"],
            "prompt_count": tu["prompt_count"],
            "first_prompts": tu["first_prompts"],
            "last_prompts": tu["last_prompts"],
            "composing_sec": round(comp_s, 1),
            "reading_sec": round(read_s, 1),
            "reviewing_sec": round(rev_s, 1),
            "waiting_sec": round(wait_s, 1),
            "human_sec": round(human_s, 1),
            "agent_sec": tu["agent_sec"],
            "visits": visits,
            "measured": measured,
            "timestamps": tu["prompt_timestamps"],
        })

    # Include any thread seen ONLY in the renderer hook (e.g., read/reviewed without prompting).
    for tid, hk in t3_hook_by_tid.items():
        if tid in seen_t3_ids:
            continue
        human_s = hk["composing_sec"] + hk["reading_sec"] + hk["reviewing_sec"] + hk["waiting_sec"]
        if human_s < 5.0:
            continue
        units.append({
            "unit_id": f"t3:{tid}",
            "source": "t3code",
            "project": hk["project"] or "t3code",
            "repo": hk["project"] or "t3code",
            "cwd": "",
            "domain": "",
            "category": classify_event("t3code", f"{hk['project']} / {hk['title']}", "", cat_cfg),
            "title": hk["title"] or tid[:12],
            "prompt_count": 0,
            "first_prompts": [],
            "last_prompts": [],
            "composing_sec": round(hk["composing_sec"], 1),
            "reading_sec": round(hk["reading_sec"], 1),
            "reviewing_sec": round(hk["reviewing_sec"], 1),
            "waiting_sec": round(hk["waiting_sec"], 1),
            "human_sec": round(human_s, 1),
            "agent_sec": 0.0,
            "visits": hk["visits"],
            "measured": "exact_t3_hook",
            "timestamps": [],
        })

    # Partition terminal segments across standalone CLI sessions per repo so multiple
    # sessions in the same repo never double-count terminal duration.
    cli_repos_active: set[str] = set()
    term_segs_by_repo: dict[str, list[tuple[int, dict]]] = defaultdict(list)
    if has_aw_window:
        for seg_idx, seg in enumerate(desktop_raw["segments"]):
            if any(h in seg["app"].lower() for h in TERMINAL_APP_HINTS) and seg.get("git_repo"):
                term_segs_by_repo[seg["git_repo"].lower()].append((seg_idx, seg))

    term_time_by_uid, cli_seg_uid_by_idx = _partition_cli_terminal_segments(cli_sessions, term_segs_by_repo)

    for cs in cli_sessions:
        rkey = cs["repo"].lower()
        trec = term_time_by_uid.get(cs["unit_id"])
        if trec is not None and (trec["comp"] + trec["read"]) > 0:
            comp_s = trec["comp"]
            read_s = trec["read"]
            visits = trec["visits"]
            measured = "aw_terminal_input" if has_input_cadence else "aw_terminal"
            cli_repos_active.add(rkey)
        else:
            comp_s = cs["est_composing_sec"]
            read_s = cs["est_reading_sec"]
            visits = max(1, len(cs["prompt_timestamps"]))
            measured = "estimated_pre_v2"

        units.append({
            "unit_id": cs["unit_id"],
            "source": cs["source"],
            "project": cs["project"],
            "repo": cs["repo"],
            "cwd": cs["cwd"],
            "domain": "",
            "category": classify_event(cs["source"], cs["title"], "", cat_cfg, path_hint=f"{cs['cwd']} {cs['repo']}"),
            "title": cs["title"],
            "prompt_count": cs["prompt_count"],
            "first_prompts": cs["first_prompts"],
            "last_prompts": cs["last_prompts"],
            "composing_sec": round(comp_s, 1),
            "reading_sec": round(read_s, 1),
            "reviewing_sec": 0.0,
            "waiting_sec": 0.0,
            "human_sec": round(comp_s + read_s, 1),
            "agent_sec": cs["agent_sec"],
            "visits": visits,
            "measured": measured,
            "timestamps": cs["prompt_timestamps"],
        })

    # Non-T3, non-CLI-deduped desktop/browser/terminal work blocks from ActivityWatch.
    desk_groups: dict[str, dict] = {}
    chrono_events: list[tuple[float, float, str, str]] = list(t3_hook_events_chrono)
    browser_chrome_ignored_sec = 0.0
    cli_repo_to_uid: dict[str, str] = {cs["repo"].lower(): cs["unit_id"] for cs in cli_sessions}
    if has_aw_window:
        for seg_idx, seg in enumerate(desktop_raw["segments"]):
            app_l = seg["app"].lower()
            if "t3code" in app_l:
                continue
            if _is_ignored_web_or_chrome(seg["app"], seg["domain"], seg.get("url", ""), seg["title"]):
                browser_chrome_ignored_sec += seg["dur"]
                continue
            if any(h in app_l for h in TERMINAL_APP_HINTS) and seg.get("git_repo"):
                rkey = seg["git_repo"].lower()
                if rkey in cli_repos_active:
                    # Attribute timeline visit to CLI session without double-counting duration.
                    cuid = cli_seg_uid_by_idx.get(seg_idx) or cli_repo_to_uid.get(rkey)
                    if cuid:
                        chrono_events.append((seg["s"], seg["e"], cuid, seg.get("cadence") or "active"))
                    continue
                uid = f"term:{seg['git_repo']}"
                label = f"{seg['git_repo']} ({seg.get('fg_cmd') or seg['app']})"
            elif seg["domain"]:
                uid = f"web:{seg['domain']}"
                label = f"{seg['domain']}: {seg['title'][:60]}" if seg["title"] else seg["domain"]
            else:
                uid = f"app:{app_l}"
                label = f"{seg['app']}: {seg['title'][:60]}" if seg["title"] else seg["app"]

            g = desk_groups.setdefault(uid, {
                "unit_id": uid,
                "source": "terminal" if uid.startswith("term:") else ("web" if uid.startswith("web:") else "desktop"),
                "project": seg.get("git_repo") or seg["domain"] or seg["app"],
                "repo": seg.get("git_repo") or "",
                "cwd": seg.get("fg_cwd") or "",
                "domain": seg["domain"],
                "category": seg["category"],
                "title": label,
                "prompt_count": 0,
                "first_prompts": [],
                "last_prompts": [],
                "composing_sec": 0.0,
                "reading_sec": 0.0,
                "reviewing_sec": 0.0,
                "waiting_sec": 0.0,
                "human_sec": 0.0,
                "agent_sec": 0.0,
                "visits": 0,
                "last_end": 0.0,
                "measured": "aw_input_cadence" if has_input_cadence else "aw_window",
                "timestamps": [],
                "_title_dwell": Counter(),
            })
            if seg["title"]:
                g["_title_dwell"][seg["title"][:120]] += seg["dur"]
            if seg.get("cadence") == "typing":
                g["composing_sec"] += seg["dur"]
            else:
                g["reading_sec"] += seg["dur"]
            g["human_sec"] += seg["dur"]
            if g["last_end"] == 0.0 or seg["s"] - g["last_end"] > 20.0:
                g["visits"] += 1
            g["last_end"] = seg["e"]
            chrono_events.append((seg["s"], seg["e"], uid, seg.get("cadence") or "active"))

        for g in desk_groups.values():
            td = g.pop("_title_dwell", Counter())
            top_titles = [t for t, _ in td.most_common(5)]
            g["titles_seen"] = top_titles
            if top_titles:
                if g["source"] == "web" and g["domain"]:
                    g["title"] = f"{g['domain']}: {top_titles[0][:60]}"
                elif g["source"] == "desktop":
                    g["title"] = f"{g['project']}: {top_titles[0][:60]}"
            if g["human_sec"] >= 30.0:
                g.pop("last_end", None)
                units.append(g)

    # Run 2-tier semantic triage (overrides -> Tier 1 rules -> Tier 2 cached LLM -> fallback).
    triage_map = triage_mod.triage_units(
        units,
        use_llm=use_llm,
        comms_context=comms_context,
        db_path=DEFAULT_TRIAGE_DB,
        goals_path=DEFAULT_GOALS,
        p0_markers=p0_markers,
    )

    unit_bucket: dict[str, str] = {}
    unit_title: dict[str, str] = {}
    for u in units:
        tr = triage_map.get(u["unit_id"], {"bucket": "tangential", "confidence": 0.5, "reason": "", "tier": "fallback", "model": ""})
        u["bucket"] = tr["bucket"]
        u["triage_confidence"] = tr["confidence"]
        u["triage_reason"] = tr["reason"]
        u["triage_tier"] = tr["tier"]
        unit_bucket[u["unit_id"]] = tr["bucket"]
        unit_title[u["unit_id"]] = f"{u['project']} / {u['title'][:45]}"

    # Compute interruptions to critical blocks & drift/detour triggers from chronological sequence.
    if not chrono_events:
        # Pre-v2 fallback: use human prompt timestamps across T3 & CLI units.
        for u in units:
            for ts in u.get("timestamps") or []:
                chrono_events.append((ts, ts + 30.0, u["unit_id"], "prompt"))
    chrono_events.sort(key=lambda x: x[0])

    interruptions_by_unit: Counter[str] = Counter()
    trigger_pairs: dict[tuple[str, str, str], dict] = {}
    for i in range(1, len(chrono_events)):
        ps, pe, puid, pstate = chrono_events[i - 1]
        cs, ce, cuid, _cstate = chrono_events[i]
        if puid == cuid or cs - pe > 180.0:
            continue
        pb = unit_bucket.get(puid, "tangential")
        cb = unit_bucket.get(cuid, "tangential")
        if pb == "critical" and cb in ("tangential", "off-task", "drift"):
            interruptions_by_unit[cuid] += 1
        if pb in ("critical", "enabling") and cb in ("off-task", "drift"):
            key = (unit_title.get(puid, puid), pstate, unit_title.get(cuid, cuid))
            rec = trigger_pairs.setdefault(key, {
                "from_unit": key[0],
                "trigger_state": key[1],
                "detour_to": key[2],
                "detour_bucket": cb,
                "count": 0,
                "lost_sec": 0.0,
            })
            rec["count"] += 1
            rec["lost_sec"] += max(0.0, ce - cs)

    # Aggregate true human time by strategic bucket.
    # Spinner-watching (`waiting_sec`) is counted under `drift` in the bucket summary so waiting on
    # spinners never inflates `critical` or `enabling` human time!
    bucket_totals: dict[str, dict] = {
        b: {"human_sec": 0.0, "composing_sec": 0.0, "reading_sec": 0.0, "reviewing_sec": 0.0, "waiting_sec": 0.0, "agent_sec": 0.0, "unit_count": 0}
        for b in STRATEGIC_BUCKETS
    }
    for u in units:
        b = u["bucket"]
        u["interruptions_to_critical"] = interruptions_by_unit.get(u["unit_id"], 0)
        active_human = u["composing_sec"] + u["reading_sec"] + u["reviewing_sec"]
        bucket_totals[b]["human_sec"] += active_human
        bucket_totals[b]["composing_sec"] += u["composing_sec"]
        bucket_totals[b]["reading_sec"] += u["reading_sec"]
        bucket_totals[b]["reviewing_sec"] += u["reviewing_sec"]
        bucket_totals[b]["agent_sec"] += u["agent_sec"]
        bucket_totals[b]["unit_count"] += 1
        if u["waiting_sec"] > 0:
            bucket_totals["drift"]["waiting_sec"] += u["waiting_sec"]
            bucket_totals["drift"]["human_sec"] += u["waiting_sec"]

    total_human_sec = sum(v["human_sec"] for v in bucket_totals.values())
    bucket_summary = {}
    for b in STRATEGIC_BUCKETS:
        v = bucket_totals[b]
        bucket_summary[b] = {
            "human_minutes": round(v["human_sec"] / 60.0, 1),
            "pct_of_human": round(100.0 * v["human_sec"] / total_human_sec, 1) if total_human_sec > 0 else 0.0,
            "composing_minutes": round(v["composing_sec"] / 60.0, 1),
            "reading_minutes": round(v["reading_sec"] / 60.0, 1),
            "reviewing_minutes": round(v["reviewing_sec"] / 60.0, 1),
            "waiting_minutes": round(v["waiting_sec"] / 60.0, 1),
            "agent_minutes": round(v["agent_sec"] / 60.0, 1),
            "units": v["unit_count"],
        }

    # Rank top work units by human cost + attention tax (interruptions weighted).
    ranked_units = sorted(
        units,
        key=lambda u: (u["human_sec"] + u["interruptions_to_critical"] * 180.0, u["agent_sec"]),
        reverse=True,
    )
    top_units_out = []
    for u in ranked_units[:20]:
        h_min = round(u["human_sec"] / 60.0, 1)
        a_min = round(u["agent_sec"] / 60.0, 1)
        lev = round(u["agent_sec"] / u["human_sec"], 2) if u["human_sec"] > 10 and u["agent_sec"] > 0 else 0.0
        top_units_out.append({
            "unit_id": u["unit_id"],
            "source": u["source"],
            "project": u["project"],
            "title": u["title"][:90],
            "bucket": u["bucket"],
            "triage_tier": u["triage_tier"],
            "triage_confidence": u["triage_confidence"],
            "why": u["triage_reason"],
            "human_minutes": h_min,
            "composing_minutes": round(u["composing_sec"] / 60.0, 1),
            "reading_minutes": round(u["reading_sec"] / 60.0, 1),
            "reviewing_minutes": round(u["reviewing_sec"] / 60.0, 1),
            "waiting_minutes": round(u["waiting_sec"] / 60.0, 1),
            "agent_minutes": a_min,
            "leverage": lev,
            "visits": u["visits"],
            "interruptions_to_critical": u["interruptions_to_critical"],
            "measured": u["measured"],
        })

    top_triggers = sorted(trigger_pairs.values(), key=lambda x: (x["count"], x["lost_sec"]), reverse=True)[:8]
    for tr in top_triggers:
        tr["lost_minutes"] = round(tr.pop("lost_sec") / 60.0, 1)

    if has_t3_hook and has_input_cadence:
        quality = "exact_v2_hooks"
    elif has_t3_hook or has_input_cadence or has_aw_window:
        quality = "mixed_v2_and_estimates"
    else:
        quality = "estimated_pre_v2"

    # Non-overlapping wall-clock reconciliation against actual desktop active time + waking span.
    wall_by_bucket: dict[str, float] = {b: 0.0 for b in STRATEGIC_BUCKETS}
    t3_title_bucket: list[tuple[str, str]] = []
    for u in units:
        if u["source"] == "t3code" and u.get("title"):
            t3_title_bucket.append((str(u["title"]).lower()[:36], u["bucket"]))
    desktop_active_sec = 0.0
    desktop_small_unattributed_sec = 0.0
    all_activity_times: list[float] = []
    for m_ts, _, _, _ in (t3.get("_internal", {}).get("human_msgs") or []):
        all_activity_times.append(m_ts)
    if has_aw_window:
        for seg_idx, seg in enumerate(desktop_raw["segments"]):
            all_activity_times.append(seg["s"])
            all_activity_times.append(seg["e"])
            if _is_ignored_web_or_chrome(seg["app"], seg["domain"], seg.get("url", ""), seg["title"]):
                continue
            desktop_active_sec += seg["dur"]
            app_l = seg["app"].lower()
            seg_bucket: str | None = None
            if "t3code" in app_l:
                tl = seg["title"].lower()
                for prefix, bkt in t3_title_bucket:
                    if prefix and prefix in tl:
                        seg_bucket = bkt
                        break
            elif any(h in app_l for h in TERMINAL_APP_HINTS) and seg.get("git_repo"):
                rkey = seg["git_repo"].lower()
                cuid = cli_seg_uid_by_idx.get(seg_idx) or cli_repo_to_uid.get(rkey)
                if cuid and cuid in unit_bucket:
                    seg_bucket = unit_bucket[cuid]
                else:
                    seg_bucket = unit_bucket.get(f"term:{seg['git_repo']}")
            elif seg["domain"]:
                seg_bucket = unit_bucket.get(f"web:{seg['domain']}")
            else:
                seg_bucket = unit_bucket.get(f"app:{app_l}")

            if seg_bucket in wall_by_bucket:
                wall_by_bucket[seg_bucket] += seg["dur"]
            else:
                desktop_small_unattributed_sec += seg["dur"]
                wall_by_bucket["tangential"] += seg["dur"]

    waking_start_ts = min(all_activity_times) if all_activity_times else start.timestamp()
    waking_end_ts = max(all_activity_times) if all_activity_times else end.timestamp()
    waking_span_sec = max(0.0, waking_end_ts - waking_start_ts) if len(all_activity_times) >= 2 else 0.0

    # Clip locked/sleep and AFK strictly to the waking span so pre-wake overnight sleep never masks waking gaps.
    waking_iv = [(waking_start_ts, waking_end_ts)] if waking_span_sec > 0 else []
    waking_locked_ivs = [(s, e) for s, e, d in (desktop_raw.get("session_events") or []) if d.get("status") in ("locked", "sleeping")]
    waking_afk_ivs = [(s, e) for s, e, d in (desktop_raw.get("afk_events") or []) if d.get("status") == "afk"]
    waking_locked_sec = interval_overlap_total(waking_iv, waking_locked_ivs)
    waking_afk_sec = max(0.0, interval_overlap_total(waking_iv, waking_afk_ivs) - waking_locked_sec)
    waking_passive_idle_sec = min(waking_span_sec, float(desktop_raw.get("passive_idle_sec") or 0.0))

    accounted_wall_sec = (
        desktop_active_sec
        + browser_chrome_ignored_sec
        + waking_passive_idle_sec
        + waking_afk_sec
        + waking_locked_sec
    )
    untracked_gap_sec = max(0.0, waking_span_sec - accounted_wall_sec)
    wall_clock_reconciliation = {
        "waking_span_minutes": round(waking_span_sec / 60.0, 1),
        "first_activity": fmt_local_time(datetime.fromtimestamp(waking_start_ts, tz=timezone.utc)) if all_activity_times else None,
        "last_activity": fmt_local_time(datetime.fromtimestamp(waking_end_ts, tz=timezone.utc)) if all_activity_times else None,
        "desktop_active_minutes": round(desktop_active_sec / 60.0, 1),
        "browser_chrome_ignored_minutes": round(browser_chrome_ignored_sec / 60.0, 1),
        "calls_minutes": round(float(desktop_raw.get("call_sec") or 0.0) / 60.0, 1),
        "passive_idle_minutes": round(waking_passive_idle_sec / 60.0, 1),
        "afk_minutes": round(waking_afk_sec / 60.0, 1),
        "locked_sleep_minutes": round(waking_locked_sec / 60.0, 1),
        "pre_wake_locked_sleep_minutes": round(max(0.0, float(desktop_raw.get("locked_sleep_sec") or 0.0) - waking_locked_sec) / 60.0, 1),
        "untracked_gap_minutes": round(untracked_gap_sec / 60.0, 1),
        "unit_sum_human_minutes": round(total_human_sec / 60.0, 1),
        "overlap_or_estimate_delta_minutes": round((total_human_sec - desktop_active_sec) / 60.0, 1),
        "non_overlapping_by_bucket": {
            b: {
                "minutes": round(wall_by_bucket[b] / 60.0, 1),
                "pct": round(100.0 * wall_by_bucket[b] / desktop_active_sec, 1) if desktop_active_sec > 0 else 0.0,
            }
            for b in STRATEGIC_BUCKETS
        },
        "small_blocks_under_30s_minutes": round(desktop_small_unattributed_sec / 60.0, 1),
    }

    return {
        "window": window_label,
        "start_utc": start.isoformat().replace("+00:00", "Z"),
        "end_utc": end.isoformat().replace("+00:00", "Z"),
        "measurement_quality": quality,
        "sensors_active": {
            "t3_renderer_hook": has_t3_hook,
            "evdev_input_cadence": has_input_cadence,
            "terminal_cwd_watcher": bool(desktop_raw.get("has_terminal_context")),
            "aw_window": has_aw_window,
            "cli_sessions_ingested": len(cli_sessions),
        },
        "p0_markers_applied": p0_markers,
        "total_human_minutes": round(total_human_sec / 60.0, 1),
        "wall_clock_reconciliation": wall_clock_reconciliation,
        "by_strategic_bucket": bucket_summary,
        "top_work_units": top_units_out,
        "scorecard": {
            "inputs_human_minutes": {b: bucket_summary[b]["human_minutes"] for b in STRATEGIC_BUCKETS},
            "external_outputs": {
                "comms_hub": comms_scorecard,
                "git_commits": git_scorecard,
                "t3_prs_linked": len(t3.get("prs_linked") or []) if t3.get("available") else 0,
            },
        },
        "top_drift_triggers": top_triggers,
    }


def strip_internal(obj: dict) -> dict:
    return {k: v for k, v in obj.items() if k != "_internal"}


def render_audit_markdown(audit: dict) -> str:
    lines = [
        f"# Strategic Productivity Audit ({audit['window']})",
        f"_Measurement quality: `{audit['measurement_quality']}` | Total true human time: **{audit['total_human_minutes']}m** | CLI sessions ingested: {audit['sensors_active']['cli_sessions_ingested']}_",
        "",
        "## 1. True Human Time by Strategic Bucket",
        "| Bucket | Human Time | % | Composing | Reading | Reviewing | Waiting | Agent Time | Units |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for b in STRATEGIC_BUCKETS:
        v = audit["by_strategic_bucket"][b]
        lines.append(
            f"| **{b}** | {v['human_minutes']}m | {v['pct_of_human']}% | {v['composing_minutes']}m | "
            f"{v['reading_minutes']}m | {v['reviewing_minutes']}m | {v['waiting_minutes']}m | {v['agent_minutes']}m | {v['units']} |"
        )

    wc = audit.get("wall_clock_reconciliation") or {}
    if wc:
        nb = wc.get("non_overlapping_by_bucket") or {}
        nb_str = " | ".join(f"{b} {nb[b]['minutes']}m ({nb[b]['pct']}%)" for b in STRATEGIC_BUCKETS if b in nb)
        lines += [
            "",
            "### Wall-Clock Reconciliation (Non-Overlapping)",
            f"- **Span:** {wc.get('first_activity') or '-'} to {wc.get('last_activity') or '-'} (**{wc.get('waking_span_minutes', 0)}m** total)",
            f"- **Split:** desktop active **{wc.get('desktop_active_minutes', 0)}m** | passive idle {wc.get('passive_idle_minutes', 0)}m | AFK {wc.get('afk_minutes', 0)}m | locked/sleep {wc.get('locked_sleep_minutes', 0)}m | untracked {wc.get('untracked_gap_minutes', 0)}m | chrome ignored {wc.get('browser_chrome_ignored_minutes', 0)}m",
            f"- **Non-overlapping buckets:** {nb_str}",
        ]
        if audit.get("p0_markers_applied"):
            lines.append(f"- **Today's P0 markers injected:** {'; '.join(audit['p0_markers_applied'])}")

    lines += ["", "## 2. Inputs vs. External Outputs Scorecard"]
    sc = audit["scorecard"]["external_outputs"]
    ch = sc["comms_hub"]
    gc = sc["git_commits"]
    if ch.get("available"):
        ch_split = ", ".join(f"{k}:{v}" for k, v in (ch.get("outbound_sent_by_channel") or {}).items()) or "none"
        lines.append(
            f"- **Comms Hub:** **{ch['outbound_drafts_sent']}** outbound drafts sent ({ch_split}), "
            f"**{ch['direct_outbound_messages']}** direct outbound msgs, **{ch['inbound_replies_received']}** inbound replies, "
            f"{len(ch['meetings_in_window'])} meetings, {ch['pending_approval_drafts']} drafts waiting approval"
        )
    else:
        lines.append("- **Comms Hub:** unreachable")
    lines.append(
        f"- **Git & PRs:** **{gc['graphide_prod_commits']}** Graphide prod commits, "
        f"{gc['infra_nix_commits']} infra/Nix commits, {gc['personal_commits']} personal commits, "
        f"**{sc['t3_prs_linked']}** PRs linked in T3"
    )

    lines += ["", "## 3. Top Work Units (Human Cost + Attention Tax)"]
    for u in audit["top_work_units"][:12]:
        split = f"c:{u['composing_minutes']}m r:{u['reading_minutes']}m"
        if u["reviewing_minutes"] > 0:
            split += f" rev:{u['reviewing_minutes']}m"
        if u["waiting_minutes"] > 0:
            split += f" wait:{u['waiting_minutes']}m"
        intr = f", **{u['interruptions_to_critical']} crit-interrupts**" if u["interruptions_to_critical"] else ""
        lev = f", {u['agent_minutes']}m agent ({u['leverage']}x)" if u["agent_minutes"] > 0 else ""
        lines.append(
            f"- `[{u['bucket']}]` **{u['project']}** / {u['title']} (`{u['unit_id']}`)\n"
            f"  Human: **{u['human_minutes']}m** ({split}, {u['visits']} visits{intr}){lev} | _{u['why']}_"
        )

    if audit["top_drift_triggers"]:
        lines += ["", "## 4. Top Drift & Detour Triggers"]
        for tr in audit["top_drift_triggers"][:6]:
            lines.append(
                f"- `{tr['from_unit']}` ({tr['trigger_state']}) -> `{tr['detour_to']}` [{tr['detour_bucket']}]: "
                f"{tr['count']}x ({tr['lost_minutes']}m)"
            )

    return "\n".join(lines)


def render_t3_markdown(t3: dict, window_label: str) -> str:
    if not t3.get("available"):
        return f"T3 Code metrics unavailable: {t3.get('error')}"
    tp = t3["throughput"]
    lv = t3["leverage"]
    hl = t3["hitl_latency"]
    fs = t3["focus_and_scatter"]
    ls = t3["live_state"]

    peak_suffix = f" at {lv['peak_at']}" if lv["peak_at"] else ""
    lines = [
        f"## T3 Code Productivity ({window_label})",
        "",
        "### Throughput & Leverage",
        f"- **Human prompts:** {tp['human_prompts']} across {tp['active_hours']} active hrs ({tp['prompts_per_active_hour']}/hr, median {tp['median_prompt_chars']} chars)",
        f"- **Threads:** {tp['top_level_threads_touched']} touched, {tp['threads_created']} created, {tp['threads_settled']} settled, {tp['threads_archived']} archived",
        f"- **Agent output:** {lv['total_runs_started']} runs started, **{lv['total_agent_minutes']}m** agent-time ({lv['top_level_agent_minutes']}m top-level + {lv['subagent_minutes']}m subagents) in {lv['wall_clock_agent_minutes']}m wall-clock",
        f"- **Concurrency:** **{lv['concurrency_multiplier']}x** average multiplier, peak **{lv['peak_concurrent_agents']}** agents ({lv['peak_concurrent_top_level']} top-level / {lv['peak_concurrent_subagents']} subagents){peak_suffix}",
        f"- **Parallelism split:** 1 agent: {lv['minutes_at_1_agent']}m | 2-3 agents: {lv['minutes_at_2_to_3_agents']}m | 4+ agents: {lv['minutes_at_4_plus_agents']}m",
        "",
        "### ADHD Inbox & Attention Signals",
        f"- **Thread switching:** {fs['thread_switches']} switches ({fs['switches_per_active_hour']}/active hr), max {fs['max_distinct_threads_in_1h']} distinct threads in 1 hour",
    ]
    if hl["same_session_replies"] > 0:
        lines.append(
            f"- **Human-in-the-loop response latency ({hl['same_session_replies']} same-session replies):** "
            f"median **{hl['median_wait_min']}m**, p75 {hl['p75_wait_min']}m, p90 {hl['p90_wait_min']}m "
            f"({hl['waits_over_15m']} waited >15m, {hl['waits_over_60m']} waited >60m, {hl['deferred_over_4h']} deferred >4h)"
        )
    else:
        lines.append("- **Human-in-the-loop response latency:** no same-session replies in window")
    lines.append(f"- **Live right now:** {ls['running_now']} running, **{ls['waiting_for_you_count']}** top-level threads waiting on you")

    if ls["waiting_for_you"]:
        lines.append("")
        lines.append("### Top Threads Waiting on You Right Now")
        for w in ls["waiting_for_you"][:6]:
            lines.append(f"- `{w['project']}` ({fmt_dur(w['waiting_minutes'] * 60)}): {w['title']}")

    if t3["by_project"]:
        lines.append("")
        lines.append("### By Project")
        for p in t3["by_project"][:8]:
            lines.append(
                f"- **{p['project']}**: {p['prompts']} prompts, {p['runs_top_level']}+{p['runs_subagent']}sub runs, "
                f"{p['agent_minutes']}m agent-time, {p['threads_touched']} threads ({p['threads_settled']} settled)"
            )

    if t3["by_model"]:
        lines.append("")
        lines.append("### By Model")
        for m in t3["by_model"][:8]:
            med = f", med {m['median_run_sec']}s" if m["median_run_sec"] is not None else ""
            lines.append(
                f"- `{m['provider']}/{m['model']}`: {m['runs']} runs ({m['completed']} ok, {m['failed']} fail, {m['interrupted']} int), {m['agent_minutes']}m{med}"
            )

    if t3["prs_linked"]:
        lines.append("")
        lines.append(f"### PRs Linked ({len(t3['prs_linked'])})")
        for pr in t3["prs_linked"][:8]:
            lines.append(f"- {pr['repository']}#{pr['number']} ({pr['state']}): {pr['url']}")

    return "\n".join(lines)


def render_summary_markdown(summary: dict) -> str:
    lines = [f"# Personal Telemetry Summary ({summary['window']})", ""]
    d = summary["desktop"]
    if d.get("available"):
        t = d["totals"]
        a = d["attention"]
        lines += [
            "## Desktop & Attention",
            f"- **Active:** {t['active_minutes']}m (Productive: **{t['productive_minutes']}m**, Infra: {t['infra_overhead_minutes']}m, Drift/Off-task: **{t['drift_and_off_task_minutes']}m**, Calls: {t['call_minutes']}m) | Passive idle: {t['passive_idle_minutes']}m | AFK: {t['afk_minutes']}m",
            f"- **Context switching:** {a['context_switches']} switches (**{a['switches_per_active_hour']}/hr**), {len(a['ping_pong_bursts'])} ping-pong bursts",
            f"- **Focus streaks:** {a['focus_streaks_15m_plus']} blocks >=15m ({a['minutes_in_15m_plus_streaks']}m total), {a['focus_streaks_30m_plus']} blocks >=30m"
            + (f", longest **{a['longest_focus_streak']['minutes']}m** ({a['longest_focus_streak']['start']}-{a['longest_focus_streak']['end']})" if a["longest_focus_streak"] else ""),
        ]
        if a["startup_lag_minutes"] is not None:
            lines.append(f"- **Startup lag:** {a['startup_lag_minutes']}m from first activity to first >=10m focus block")
        if d["by_category"]:
            cats = ", ".join(f"{c['name']} {c['minutes']}m ({c['pct']}%)" for c in d["by_category"][:7])
            lines.append(f"- **Categories:** {cats}")
        if d["top_domains"]:
            doms = ", ".join(f"{c['name']} {c['minutes']}m" for c in d["top_domains"][:6])
            lines.append(f"- **Top domains:** {doms}")
        if d.get("top_terminal_repos"):
            repos = ", ".join(f"{c['name']} {c['minutes']}m" for c in d["top_terminal_repos"][:6])
            lines.append(f"- **Top terminal repos:** {repos}")
        if d["drift_episodes"]:
            lines.append("")
            lines.append("### Drift & Off-Task Episodes")
            for ep in d["drift_episodes"][:6]:
                trig = ""
                if ep["preceded_by"]:
                    pb = ep["preceded_by"]
                    trig = f" | after `{pb['domain'] or pb.get('git_repo') or pb['app']}` ({pb['category']})"
                t3_tag = " [T3 agent running]" if ep["t3_agent_running_at_start"] else ""
                lines.append(f"- {ep['start']}-{ep['end']} (**{ep['minutes']}m**): {', '.join(ep['top_destinations'])}{trig}{t3_tag}")
        if d["markers"]:
            lines.append("")
            lines.append("### Markers")
            for m in d["markers"][-8:]:
                note = f" - {m['note']}" if m["note"] else ""
                lines.append(f"- {m['timestamp']}: `{m['tag']}`{note}")
        lines.append("")
    else:
        lines += ["## Desktop & Attention", f"- {d.get('error', 'No ActivityWatch data yet')}", ""]

    lines.append(render_t3_markdown(summary["t3code"], summary["window"]))

    corr = summary.get("correlation") or {}
    if corr.get("available"):
        wa = corr["while_t3_agents_running"]
        ac = corr["at_t3_run_completion"]
        if wa["active_screen_minutes"] > 0 or ac["completions_checked"] > 0:
            lines += ["", "## T3 x Desktop Correlation"]
            if wa["by_category"]:
                cats = ", ".join(f"{c['category']} {c['minutes']}m ({c['pct_of_active']}%)" for c in wa["by_category"][:5])
                lines.append(f"- **While T3 agents were running ({wa['wall_clock_agent_minutes']}m):** {cats}")
            if ac["completions_checked"] > 0 and ac["median_return_to_t3_min"] is not None:
                lines.append(
                    f"- **Return to T3 after run completion:** median **{ac['median_return_to_t3_min']}m** (p90 {ac['p90_return_to_t3_min']}m)"
                )
    return "\n".join(lines)


VENDOR_OPS_EMAIL_HINTS = (
    "noreply",
    "no-reply",
    "donotreply",
    "print",
    "shirt",
    "merch",
    "apparel",
    "customink",
    "rushordertees",
    "stickermule",
    "billing@",
    "receipt",
    "invoice",
    "support@",
    "helpdesk",
    "zendesk",
    "intercom",
    "docusign",
    "carta.com",
    "mercury.com",
    "brex.com",
    "gusto.com",
    "rippling.com",
    "stripe.com",
    "fedex.com",
    "ups.com",
    "usps.com",
    "amazon.com",
    "uber.com",
    "doordash.com",
    "airbnb.com",
    "typeform.com",
    "surveymonkey.com",
)


def _classify_email_recipient(addr: str, domain: str) -> str:
    a = (addr or "").lower()
    d = (domain or "").lower()
    if d == "graphide.com" or d.endswith(".graphide.com"):
        return "internal"
    if any(h in a or h in d for h in VENDOR_OPS_EMAIL_HINTS):
        return "vendor_ops"
    return "external_prospect_or_contact"


def compute_comms_detailed(start: datetime, end: datetime) -> dict:
    """Detailed Comms Hub breakdown: drafts by status + hourly curve, outbound by recipient domain, inbound, calendar."""
    start_ts = start.timestamp()
    end_ts = end.timestamp()
    tz = local_tz()

    out: dict = {
        "available": False,
        "stats": {"total_prospects": 0, "pending_approval_total": 0, "by_stage": {}},
        "drafts": {
            "created_in_window": 0,
            "sent_in_window": 0,
            "scheduled_in_window": 0,
            "rejected_in_window": 0,
            "pending_created_in_window": 0,
            "sent_by_channel": {},
            "sent_by_kind": {},
            "sent_samples": [],
        },
        "hourly_drafts": [],
        "outbound_raw": {
            "total": 0,
            "by_source": {},
            "by_category": {"external_prospect_or_contact": 0, "vendor_ops": 0, "internal": 0, "other_channel": 0},
            "by_recipient_domain": [],
        },
        "inbound_raw": {"total": 0, "by_source": {}},
        "calendar_events": [],
        "_internal": {
            "scorecard": {
                "available": False,
                "outbound_drafts_sent": 0,
                "outbound_sent_by_channel": {},
                "direct_outbound_messages": 0,
                "inbound_replies_received": 0,
                "pending_approval_drafts": 0,
                "meetings_in_window": [],
            },
            "comms_context": "",
            "chrono_events": [],
        },
    }

    hourly_map: dict[str, dict] = defaultdict(lambda: {
        "created": 0, "sent": 0, "scheduled": 0, "rejected": 0, "direct_outbound": 0,
    })
    chrono_events: list[tuple[float, str]] = []
    ctx_lines: list[str] = []

    endpoints = {
        "stats": "/api/v1/outbound/stats",
        "drafts_sent": "/api/v1/outbound/drafts?status=sent&limit=250",
        "drafts_scheduled": "/api/v1/outbound/drafts?status=scheduled&limit=250",
        "drafts_rejected": "/api/v1/outbound/drafts?status=rejected&limit=250",
        "drafts_pending_approval": "/api/v1/outbound/drafts?status=pending_approval&limit=250",
        "drafts_drafted": "/api/v1/outbound/drafts?status=drafted&limit=250",
        "raw_out": "/api/v1/raw?direction=outbound&limit=250",
        "raw_in": "/api/v1/raw?direction=inbound&limit=250",
        "cal": "/api/v1/agent/calendar?days=7",
        "work": "/api/v1/agent/work?limit=8",
    }
    fetched: dict[str, dict | list | None] = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = {k: pool.submit(_comms_hub_get, p, 5.0) for k, p in endpoints.items()}
        for k, fut in futs.items():
            try:
                fetched[k] = fut.result()
            except Exception:
                fetched[k] = None

    stats = fetched.get("stats")
    if isinstance(stats, dict):
        out["available"] = True
        by_stage = stats.get("byStage") or {}
        out["stats"] = {
            "total_prospects": int(stats.get("totalProspects") or 0),
            "pending_approval_total": int(by_stage.get("pending_approval") or 0),
            "by_stage": {str(k): int(v) for k, v in by_stage.items()},
        }
        out["_internal"]["scorecard"]["available"] = True
        out["_internal"]["scorecard"]["pending_approval_drafts"] = int(by_stage.get("pending_approval") or 0)

    seen_draft_ids: set[str] = set()
    sent_by_chan: Counter[str] = Counter()
    sent_by_kind: Counter[str] = Counter()
    sent_samples: list[dict] = []

    for st_name in ("sent", "scheduled", "rejected", "pending_approval", "drafted"):
        resp = fetched.get(f"drafts_{st_name}")
        if not isinstance(resp, dict):
            continue
        out["available"] = True
        out["_internal"]["scorecard"]["available"] = True
        for d in resp.get("drafts") or []:
            did = str(d.get("id") or "")
            if did and did in seen_draft_ids:
                continue
            if did:
                seen_draft_ids.add(did)

            created_dt = parse_iso(d.get("createdAt"))
            updated_dt = parse_iso(d.get("updatedAt"))
            sent_dt = parse_iso(d.get("sentAt"))
            ch = str(d.get("channel") or "email").lower()
            kind = str(d.get("kind") or d.get("framing") or "outbound").lower()
            subj = str(d.get("subject") or "")[:80]
            recip = d.get("recipient")
            recip_str = ""
            if isinstance(recip, dict):
                recip_str = str(recip.get("email") or recip.get("address") or recip.get("name") or "")[:60]
            elif isinstance(recip, str):
                recip_str = recip[:60]

            if created_dt and start_ts <= created_dt.timestamp() <= end_ts:
                out["drafts"]["created_in_window"] += 1
                hk = created_dt.astimezone(tz).strftime("%Y-%m-%d %H:00")
                hourly_map[hk]["created"] += 1
                if st_name == "pending_approval":
                    out["drafts"]["pending_created_in_window"] += 1
                chrono_events.append((
                    created_dt.timestamp(),
                    f"[Comms Hub draft created ({st_name}/{ch})] {recip_str} | {subj}",
                ))

            if st_name == "sent":
                eff_dt = sent_dt or updated_dt or created_dt
                if eff_dt and start_ts <= eff_dt.timestamp() <= end_ts:
                    out["drafts"]["sent_in_window"] += 1
                    sent_by_chan[ch] += 1
                    sent_by_kind[kind] += 1
                    hk = eff_dt.astimezone(tz).strftime("%Y-%m-%d %H:00")
                    hourly_map[hk]["sent"] += 1
                    sent_samples.append({
                        "time": fmt_local_time(eff_dt),
                        "channel": ch,
                        "recipient": recip_str,
                        "subject": subj,
                    })
                    chrono_events.append((
                        eff_dt.timestamp(),
                        f"[Comms Hub SENT ({ch})] {recip_str} | {subj}",
                    ))
            elif st_name == "scheduled":
                eff_dt = updated_dt or created_dt
                if eff_dt and start_ts <= eff_dt.timestamp() <= end_ts:
                    out["drafts"]["scheduled_in_window"] += 1
                    hk = eff_dt.astimezone(tz).strftime("%Y-%m-%d %H:00")
                    hourly_map[hk]["scheduled"] += 1
            elif st_name == "rejected":
                eff_dt = updated_dt or created_dt
                if eff_dt and start_ts <= eff_dt.timestamp() <= end_ts:
                    out["drafts"]["rejected_in_window"] += 1
                    hk = eff_dt.astimezone(tz).strftime("%Y-%m-%d %H:00")
                    hourly_map[hk]["rejected"] += 1
                    chrono_events.append((
                        eff_dt.timestamp(),
                        f"[Comms Hub REJECTED ({ch})] {recip_str} | {subj}",
                    ))

    out["drafts"]["sent_by_channel"] = dict(sent_by_chan)
    out["drafts"]["sent_by_kind"] = dict(sent_by_kind)
    out["drafts"]["sent_samples"] = sent_samples[:25]
    out["_internal"]["scorecard"]["outbound_drafts_sent"] = out["drafts"]["sent_in_window"]
    out["_internal"]["scorecard"]["outbound_sent_by_channel"] = dict(sent_by_chan)

    raw_out = fetched.get("raw_out")
    if isinstance(raw_out, dict):
        out["available"] = True
        out["_internal"]["scorecard"]["available"] = True
        src_counts: Counter[str] = Counter()
        dom_records: dict[str, dict] = {}
        cat_counts: Counter[str] = Counter()
        direct_cnt = 0
        for ev in raw_out.get("events") or []:
            dt = parse_iso(ev.get("receivedAt") or ev.get("occurredAt") or ev.get("timestamp") or ev.get("createdAt"))
            if not dt or not (start_ts <= dt.timestamp() <= end_ts):
                continue
            direct_cnt += 1
            src = str(ev.get("source") or "unknown").lower()
            src_counts[src] += 1
            hk = dt.astimezone(tz).strftime("%Y-%m-%d %H:00")
            hourly_map[hk]["direct_outbound"] += 1

            recips = ev.get("recipients") or []
            email_addrs: list[str] = []
            for r in recips:
                if isinstance(r, dict):
                    val = str(r.get("aliasValue") or r.get("email") or "").strip()
                    if "@" in val:
                        email_addrs.append(val)
            subj = ""
            raw_meta = ev.get("rawMeta")
            if isinstance(raw_meta, dict):
                subj = str(raw_meta.get("subject") or "")[:70]
            if not subj:
                subj = str(ev.get("subject") or "")[:70]

            if email_addrs:
                ev_cats: set[str] = set()
                for addr in email_addrs:
                    dom = addr.split("@", 1)[1].lower().strip("> ")
                    cat = _classify_email_recipient(addr, dom)
                    ev_cats.add(cat)
                    drec = dom_records.setdefault(dom, {
                        "domain": dom,
                        "category": cat,
                        "count": 0,
                        "sample_recipients": [],
                        "sample_subjects": [],
                    })
                    drec["count"] += 1
                    if addr not in drec["sample_recipients"] and len(drec["sample_recipients"]) < 3:
                        drec["sample_recipients"].append(addr)
                    if subj and subj not in drec["sample_subjects"] and len(drec["sample_subjects"]) < 3:
                        drec["sample_subjects"].append(subj)
                # Categorize the message itself (prefer external_prospect_or_contact > vendor_ops > internal).
                if "external_prospect_or_contact" in ev_cats:
                    cat_counts["external_prospect_or_contact"] += 1
                elif "vendor_ops" in ev_cats:
                    cat_counts["vendor_ops"] += 1
                else:
                    cat_counts["internal"] += 1
                chrono_events.append((
                    dt.timestamp(),
                    f"[Outbound {src}] to {', '.join(email_addrs[:2])}" + (f" | {subj}" if subj else ""),
                ))
            else:
                cat_counts["other_channel"] += 1
                ch_name = str(ev.get("channelName") or "")[:40]
                chrono_events.append((
                    dt.timestamp(),
                    f"[Outbound {src}] {ch_name}",
                ))

        out["outbound_raw"] = {
            "total": direct_cnt,
            "by_source": dict(src_counts),
            "by_category": {
                "external_prospect_or_contact": cat_counts.get("external_prospect_or_contact", 0),
                "vendor_ops": cat_counts.get("vendor_ops", 0),
                "internal": cat_counts.get("internal", 0),
                "other_channel": cat_counts.get("other_channel", 0),
            },
            "by_recipient_domain": sorted(dom_records.values(), key=lambda x: x["count"], reverse=True)[:30],
        }
        out["_internal"]["scorecard"]["direct_outbound_messages"] = direct_cnt

    raw_in = fetched.get("raw_in")
    if isinstance(raw_in, dict):
        in_src: Counter[str] = Counter()
        for ev in raw_in.get("events") or []:
            dt = parse_iso(ev.get("receivedAt") or ev.get("occurredAt") or ev.get("timestamp") or ev.get("createdAt"))
            if dt and start_ts <= dt.timestamp() <= end_ts:
                in_src[str(ev.get("source") or "unknown").lower()] += 1
        out["inbound_raw"] = {"total": sum(in_src.values()), "by_source": dict(in_src)}
        out["_internal"]["scorecard"]["inbound_replies_received"] = sum(in_src.values())

    cal = fetched.get("cal")
    if isinstance(cal, dict):
        out["available"] = True
        out["_internal"]["scorecard"]["available"] = True
        for ev in cal.get("events") or []:
            st = parse_iso(ev.get("startAt"))
            en = parse_iso(ev.get("endAt"))
            if not st:
                continue
            e_ts = en.timestamp() if en else st.timestamp() + 1800.0
            if e_ts >= start_ts and st.timestamp() <= end_ts:
                title = str(ev.get("title") or "")[:90]
                attendees_raw = ev.get("attendees") or []
                attendees = [
                    str(a.get("email") or a.get("name") or a)[:50] if isinstance(a, dict) else str(a)[:50]
                    for a in attendees_raw[:8]
                ]
                out["calendar_events"].append({
                    "title": title,
                    "start": fmt_local_time(st),
                    "end": fmt_local_time(en) if en else "-",
                    "start_ts": st.timestamp(),
                    "end_ts": e_ts,
                    "duration_minutes": round(max(0.0, e_ts - st.timestamp()) / 60.0, 1),
                    "status": str(ev.get("status") or ""),
                    "attendees_count": len(attendees_raw),
                    "attendees": attendees,
                })
                out["_internal"]["scorecard"]["meetings_in_window"].append({"start": fmt_local_time(st), "title": title})
                ctx_lines.append(f"Meeting: {title} ({fmt_local_time(st)})")
                chrono_events.append((st.timestamp(), f"[Calendar] {title} ({fmt_local_time(st)}-{fmt_local_time(en)})"))
        out["calendar_events"].sort(key=lambda x: x["start_ts"])

    work = fetched.get("work")
    if isinstance(work, dict):
        for item in (work.get("items") or [])[:5]:
            if item.get("status") != "dismissed" and item.get("lane") == "critical":
                ctx_lines.append(f"Critical card: {str(item.get('title') or '')[:90]}")

    out["hourly_drafts"] = [
        {"hour": hk, **hourly_map[hk]}
        for hk in sorted(hourly_map.keys())
    ]
    out["_internal"]["comms_context"] = "\n".join(ctx_lines[:10])
    out["_internal"]["chrono_events"] = sorted(chrono_events, key=lambda x: x[0])
    return out


def render_comms_markdown(comms: dict, window_label: str) -> str:
    if not comms.get("available"):
        return f"# Comms Hub Breakdown ({window_label})\n- Comms Hub unreachable."
    d = comms["drafts"]
    o = comms["outbound_raw"]
    i = comms["inbound_raw"]
    st = comms["stats"]
    ch_s = ", ".join(f"{k}:{v}" for k, v in d["sent_by_channel"].items()) or "none"
    cat = o["by_category"]
    lines = [
        f"# Comms Hub Breakdown ({window_label})",
        f"- **Outbound drafts:** {d['created_in_window']} created | **{d['sent_in_window']} sent** ({ch_s}) | {d['scheduled_in_window']} scheduled | {d['rejected_in_window']} rejected | {st['pending_approval_total']} total pending approval",
        f"- **Direct outbound raw_events:** {o['total']} total (external prospect/contact: **{cat['external_prospect_or_contact']}**, vendor/ops: {cat['vendor_ops']}, internal: {cat['internal']}, slack/other: {cat['other_channel']})",
        f"- **Inbound raw_events:** {i['total']} ({', '.join(f'{k}:{v}' for k, v in i['by_source'].items()) or 'none'})",
    ]
    if o["by_recipient_domain"]:
        lines += ["", "## Outbound Emails by Recipient Domain", "| Domain | Category | Count | Sample Recipients |", "|---|---|---:|---|"]
        for rec in o["by_recipient_domain"][:20]:
            lines.append(f"| `{rec['domain']}` | {rec['category']} | {rec['count']} | {', '.join(rec['sample_recipients'][:2])} |")
    if comms["hourly_drafts"]:
        lines += ["", "## Hourly Draft & Outbound Curve", "| Hour | Created | Sent | Scheduled | Rejected | Direct Outbound |", "|---|---:|---:|---:|---:|---:|"]
        for h in comms["hourly_drafts"]:
            lines.append(f"| {h['hour']} | {h['created']} | {h['sent']} | {h['scheduled']} | {h['rejected']} | {h['direct_outbound']} |")
    if comms["calendar_events"]:
        lines += ["", "## Calendar Events"]
        for ev in comms["calendar_events"]:
            lines.append(f"- {ev['start']}-{ev['end']} ({ev['duration_minutes']}m): {ev['title']} ({ev['attendees_count']} attendees)")
    return "\n".join(lines)


def _split_interval_by_hour(s: float, e: float, tz) -> list[tuple[str, float]]:
    if e <= s:
        return []
    out: list[tuple[str, float]] = []
    cur = s
    while cur < e:
        dt = datetime.fromtimestamp(cur, tz=timezone.utc).astimezone(tz)
        next_hr = (dt.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)).timestamp()
        nxt = min(e, next_hr)
        out.append((dt.strftime("%Y-%m-%d %H:00"), nxt - cur))
        cur = nxt
    return out


def compute_hourly(
    start: datetime,
    end: datetime,
    window_label: str,
    desktop_raw: dict,
    t3: dict,
    comms: dict,
) -> dict:
    """Unified hourly table: desktop active min, evdev keystrokes/kpm/clicks, T3 prompts (desktop vs mobile), Comms Hub."""
    tz = local_tz()
    hours: dict[str, dict] = defaultdict(lambda: {
        "desktop_active_sec": 0.0,
        "calls_sec": 0.0,
        "afk_or_locked_sec": 0.0,
        "keystrokes": 0,
        "clicks": 0,
        "scrolls": 0,
        "typing_sec": 0.0,
        "t3_prompts_desktop": 0,
        "t3_prompts_mobile": 0,
        "t3_agent_min": 0.0,
        "t3_distinct_threads": 0,
        "drafts_created": 0,
        "drafts_sent": 0,
        "drafts_scheduled": 0,
        "drafts_rejected": 0,
        "direct_outbound": 0,
    })

    if desktop_raw.get("available"):
        for seg in desktop_raw.get("segments") or []:
            if _is_ignored_web_or_chrome(seg["app"], seg["domain"], seg.get("url", ""), seg["title"]):
                continue
            for hk, dsec in _split_interval_by_hour(seg["s"], seg["e"], tz):
                hours[hk]["desktop_active_sec"] += dsec
                if seg.get("category") == "calls":
                    hours[hk]["calls_sec"] += dsec
        for s, e, d in desktop_raw.get("afk_events") or []:
            if d.get("status") == "afk":
                for hk, dsec in _split_interval_by_hour(s, e, tz):
                    hours[hk]["afk_or_locked_sec"] += dsec
        for s, e, d in desktop_raw.get("session_events") or []:
            if d.get("status") in ("locked", "sleeping"):
                for hk, dsec in _split_interval_by_hour(s, e, tz):
                    hours[hk]["afk_or_locked_sec"] += dsec
        for s, e, d in desktop_raw.get("input_events") or []:
            hk = datetime.fromtimestamp(s, tz=timezone.utc).astimezone(tz).strftime("%Y-%m-%d %H:00")
            hours[hk]["keystrokes"] += int(d.get("key_events") or 0)
            hours[hk]["clicks"] += int(d.get("click_events") or 0)
            hours[hk]["scrolls"] += int(d.get("scroll_events") or 0)
            if d.get("cadence_state") == "typing":
                hours[hk]["typing_sec"] += max(0.0, e - s)

    if t3.get("available"):
        for h in t3.get("hourly") or []:
            hk = h["hour"]
            hours[hk]["t3_prompts_desktop"] += int(h.get("prompts_desktop") or 0)
            hours[hk]["t3_prompts_mobile"] += int(h.get("prompts_mobile") or 0)
            hours[hk]["t3_agent_min"] = round(hours[hk]["t3_agent_min"] + float(h.get("agent_minutes") or 0.0), 1)
            hours[hk]["t3_distinct_threads"] = max(hours[hk]["t3_distinct_threads"], int(h.get("distinct_threads") or 0))

    if comms.get("available"):
        for h in comms.get("hourly_drafts") or []:
            hk = h["hour"]
            hours[hk]["drafts_created"] += int(h.get("created") or 0)
            hours[hk]["drafts_sent"] += int(h.get("sent") or 0)
            hours[hk]["drafts_scheduled"] += int(h.get("scheduled") or 0)
            hours[hk]["drafts_rejected"] += int(h.get("rejected") or 0)
            hours[hk]["direct_outbound"] += int(h.get("direct_outbound") or 0)

    rows = []
    for hk in sorted(hours.keys()):
        r = hours[hk]
        act_min = r["desktop_active_sec"] / 60.0
        typ_min = r["typing_sec"] / 60.0
        # Skip completely empty AFK-only hours outside active work unless prompts/comms happened
        has_signal = (
            act_min >= 0.5
            or r["keystrokes"] > 0
            or r["t3_prompts_desktop"] > 0
            or r["t3_prompts_mobile"] > 0
            or r["drafts_created"] > 0
            or r["drafts_sent"] > 0
            or r["direct_outbound"] > 0
        )
        if not has_signal:
            continue
        rows.append({
            "hour": hk,
            "desktop_active_min": round(act_min, 1),
            "calls_min": round(r["calls_sec"] / 60.0, 1),
            "keystrokes": r["keystrokes"],
            "clicks": r["clicks"],
            "scrolls": r["scrolls"],
            "active_kpm": round(r["keystrokes"] / act_min, 1) if act_min >= 1.0 else 0.0,
            "typing_kpm": round(r["keystrokes"] / typ_min, 1) if typ_min >= 0.5 else 0.0,
            "t3_prompts_desktop": r["t3_prompts_desktop"],
            "t3_prompts_mobile": r["t3_prompts_mobile"],
            "t3_prompts_total": r["t3_prompts_desktop"] + r["t3_prompts_mobile"],
            "t3_agent_min": r["t3_agent_min"],
            "drafts_created": r["drafts_created"],
            "drafts_sent": r["drafts_sent"],
            "drafts_scheduled": r["drafts_scheduled"],
            "drafts_rejected": r["drafts_rejected"],
            "direct_outbound": r["direct_outbound"],
        })

    return {
        "window": window_label,
        "start_utc": start.isoformat().replace("+00:00", "Z"),
        "end_utc": end.isoformat().replace("+00:00", "Z"),
        "hours": rows,
        "totals": {
            "desktop_active_min": round(sum(r["desktop_active_min"] for r in rows), 1),
            "keystrokes": sum(r["keystrokes"] for r in rows),
            "clicks": sum(r["clicks"] for r in rows),
            "t3_prompts_desktop": sum(r["t3_prompts_desktop"] for r in rows),
            "t3_prompts_mobile": sum(r["t3_prompts_mobile"] for r in rows),
            "drafts_created": sum(r["drafts_created"] for r in rows),
            "drafts_sent": sum(r["drafts_sent"] for r in rows),
            "drafts_rejected": sum(r["drafts_rejected"] for r in rows),
            "direct_outbound": sum(r["direct_outbound"] for r in rows),
        },
    }


def render_hourly_markdown(hourly: dict) -> str:
    lines = [
        f"# Hourly Activity & Output Profile ({hourly['window']})",
        "| Hour | Active | Keys | KPM | Clicks | T3 (Desk/Mob) | Agent | Drafts (Cr/Sent/Rej) | Direct Out |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in hourly["hours"]:
        t3_str = f"{r['t3_prompts_desktop']}/{r['t3_prompts_mobile']}"
        dr_str = f"{r['drafts_created']}/{r['drafts_sent']}/{r['drafts_rejected']}"
        lines.append(
            f"| {r['hour'][11:]} | {r['desktop_active_min']}m | {r['keystrokes']} | {r['active_kpm']} | "
            f"{r['clicks']} | {t3_str} | {r['t3_agent_min']}m | {dr_str} | {r['direct_outbound']} |"
        )
    tot = hourly["totals"]
    lines.append(
        f"| **Total** | **{tot['desktop_active_min']}m** | **{tot['keystrokes']}** | - | **{tot['clicks']}** | "
        f"**{tot['t3_prompts_desktop']}/{tot['t3_prompts_mobile']}** | - | "
        f"**{tot['drafts_created']}/{tot['drafts_sent']}/{tot['drafts_rejected']}** | **{tot['direct_outbound']}** |"
    )
    return "\n".join(lines)


def compute_gaps(
    start: datetime,
    end: datetime,
    window_label: str,
    desktop_raw: dict,
    t3: dict,
    comms: dict,
    min_minutes: float = 15.0,
) -> dict:
    """Detect >15m AFK/locked/missing-sensor blocks, calendar mic-check, mobile T3 prompts in gaps, and markers."""
    now_ts = min(end.timestamp(), datetime.now(timezone.utc).timestamp())
    segs = desktop_raw.get("segments") or []
    active_ivs = merge_intervals([(s["s"], s["e"]) for s in segs], max_gap=120.0)
    human_msgs = t3.get("_internal", {}).get("human_msgs", []) if t3.get("available") else []
    threads_by_id = t3.get("_internal", {}).get("threads_by_id", {}) if t3.get("available") else {}
    markers = desktop_raw.get("markers") or []

    mobile_msgs = [
        {
            "ts": ts,
            "time": fmt_local_time(datetime.fromtimestamp(ts, tz=timezone.utc)),
            "thread_id": tid,
            "title": (threads_by_id.get(tid) or {}).get("title", tid[:12]),
            "project": (threads_by_id.get(tid) or {}).get("project", ""),
        }
        for ts, tid, _tlen, csrc in human_msgs
        if csrc == "mobile"
    ]

    locked_ivs = merge_intervals([
        (s, e) for s, e, d in (desktop_raw.get("session_events") or [])
        if d.get("status") in ("locked", "sleeping")
    ])
    afk_ivs = merge_intervals([
        (s, e) for s, e, d in (desktop_raw.get("afk_events") or [])
        if d.get("status") == "afk"
    ])
    mic_ivs = merge_intervals([
        (s, e) for s, e, d in (desktop_raw.get("media_events") or [])
        if d.get("mic_active") is True or d.get("status") == "call"
    ])

    all_ts = [iv[0] for iv in active_ivs] + [iv[1] for iv in active_ivs] + [m["ts"] for m in mobile_msgs]
    first_ts = min(all_ts) if all_ts else start.timestamp()
    span_end = max(max(all_ts), now_ts) if all_ts else now_ts

    # Find complement of active_ivs within [first_ts, span_end].
    raw_gaps: list[tuple[float, float]] = []
    cur = first_ts
    for s, e in active_ivs:
        if s > cur:
            raw_gaps.append((cur, s))
        cur = max(cur, e)
    if span_end > cur:
        raw_gaps.append((cur, span_end))

    loc_segs: list[dict] = []
    mob_events: list[dict] = []
    try:
        import mobile_sync
        import mobile_analytics
        loc_segs = mobile_sync.load_location_segments(start.timestamp(), end.timestamp())
        mob_events = mobile_sync.load_mobile_app_events(start.timestamp(), end.timestamp())
    except Exception:
        mobile_analytics = None

    gaps_out: list[dict] = []
    for gs, ge in raw_gaps:
        dur_s = ge - gs
        if dur_s < min_minutes * 60.0:
            continue
        lk_s = interval_overlap_total([(gs, ge)], locked_ivs)
        af_s = interval_overlap_total([(gs, ge)], afk_ivs)
        sg_s = max(0.0, dur_s - max(lk_s, af_s))
        if lk_s >= dur_s * 0.4:
            kind = "locked_sleep"
        elif af_s >= dur_s * 0.4:
            kind = "afk"
        else:
            kind = "sensor_gap"

        mob_in = [m for m in mobile_msgs if (gs - 60.0) <= m["ts"] <= (ge + 60.0)]
        mk_in = [m for m in markers if (gs - 600.0) <= m["ts"] <= (ge + 600.0)]
        mob_loc = (
            mobile_analytics.annotate_gap(gs, ge, loc_segs, mob_events)
            if mobile_analytics is not None and (loc_segs or mob_events)
            else {"location_context": [], "has_commute": False, "mobile_work_minutes": 0.0, "mobile_personal_minutes": 0.0, "mobile_top_apps": []}
        )
        explained = bool(mk_in) or bool(mob_loc["has_commute"])
        gaps_out.append({
            "start": fmt_local_time(datetime.fromtimestamp(gs, tz=timezone.utc)),
            "end": fmt_local_time(datetime.fromtimestamp(ge, tz=timezone.utc)),
            "duration_minutes": round(dur_s / 60.0, 1),
            "kind": kind,
            "locked_sleep_min": round(lk_s / 60.0, 1),
            "afk_min": round(af_s / 60.0, 1),
            "sensor_gap_min": round(sg_s / 60.0, 1),
            "mobile_t3_prompts": [
                {"time": m["time"], "project": m["project"], "title": m["title"][:60]}
                for m in mob_in
            ],
            "location_context": mob_loc["location_context"],
            "mobile_work_minutes": mob_loc["mobile_work_minutes"],
            "mobile_personal_minutes": mob_loc["mobile_personal_minutes"],
            "mobile_top_apps": mob_loc["mobile_top_apps"],
            "markers_in_gap": [{"timestamp": m["timestamp"], "tag": m["tag"], "note": m["note"]} for m in mk_in],
            "needs_explanation": (dur_s >= 20 * 60.0) and not explained,
        })

    # Calendar cross-check against aw-watcher-media mic_active and meeting-attendance markers.
    focus_block_titles = {
        "block", "focus", "busy", "hold", "lunch", "gym", "workout",
        "cold emails", "investor referrals", "yc alum intros", "ads / social", "kpi sprint",
    }
    attendance_markers = [
        m for m in markers if str(m.get("tag") or "").strip().lower() == "meeting-attendance"
    ]
    cal_check: list[dict] = []
    for ev in comms.get("calendar_events") or []:
        mic_min = round(interval_overlap_total([(ev["start_ts"], ev["end_ts"])], mic_ivs) / 60.0, 1)
        title_l = ev["title"].strip().lower()
        is_focus = title_l in focus_block_titles or title_l.startswith("kpi:") or title_l.startswith("[kpi]")
        ev_id = str(ev.get("id") or "").strip()
        attendance_note = None
        for am in attendance_markers:
            note_s = str(am.get("note") or "")
            note_l = note_s.lower()
            if (ev_id and ev_id in note_s) or (title_l and title_l in note_l):
                attendance_note = note_s
                break
        ended = ev["end_ts"] <= now_ts + 300.0
        no_mic = (not is_focus) and (attendance_note is None) and ended and (mic_min < 1.0)
        cal_check.append({
            "start": ev["start"],
            "end": ev["end"],
            "duration_minutes": ev["duration_minutes"],
            "title": ev["title"],
            "attendees_count": ev["attendees_count"],
            "mic_active_minutes": mic_min,
            "no_mic_detected": no_mic,
            "attendance_marker": attendance_note,
            "status": (
                "focus_block" if is_focus
                else (f"marked:{attendance_note}" if attendance_note
                      else ("pending_or_live" if not ended else ("mic_detected" if not no_mic else "no_mic_detected")))
            ),
        })

    marker_tags = {str(m.get("tag") or "").strip().lower() for m in markers}
    missing_recommended = [t for t in ("meds", "wake", "p0") if t not in marker_tags]

    # Build compact suggested batched questionnaire items.
    suggested_questions: list[dict] = []
    unexplained_gaps = [g for g in gaps_out if g["needs_explanation"]]
    if unexplained_gaps:
        gap_desc = "; ".join(
            f"{g['start']}-{g['end']} ({g['duration_minutes']}m, {g['kind']}"
            + (f", {len(g['mobile_t3_prompts'])} mobile prompts" if g["mobile_t3_prompts"] else "")
            + ")"
            for g in unexplained_gaps[:6]
        )
        suggested_questions.append({
            "topic": "afk_gaps",
            "question": f"What happened during these >20m away/AFK blocks? {gap_desc}",
        })
    no_mic_calls = [c for c in cal_check if c["no_mic_detected"]]
    if no_mic_calls:
        call_desc = "; ".join(f"{c['title']} ({c['start']}-{c['end']})" for c in no_mic_calls[:5])
        suggested_questions.append({
            "topic": "calendar_no_mic",
            "question": f"Did you take these meetings (no laptop mic detected)? {call_desc}",
        })
    if "meds" in missing_recommended or "wake" in missing_recommended:
        suggested_questions.append({
            "topic": "meds_sleep",
            "question": "What time did you wake up, and when/what dose did you take meds today?",
        })
    if "p0" in missing_recommended:
        suggested_questions.append({
            "topic": "daily_p0",
            "question": "Any temporary hard-deadline P0s today outside normal outbound/customer work?",
        })
    if "outreach-manual" not in marker_tags:
        suggested_questions.append({
            "topic": "manual_outreach",
            "question": "Any manual outreach sends outside Comms Hub today (Bookface, YC Messages, X DMs, SMS)?",
        })

    return {
        "window": window_label,
        "first_activity": fmt_local_time(datetime.fromtimestamp(first_ts, tz=timezone.utc)) if all_ts else None,
        "gaps": gaps_out,
        "calendar_mic_check": cal_check,
        "markers": [{"timestamp": m["timestamp"], "tag": m["tag"], "note": m["note"]} for m in markers],
        "missing_recommended_markers": missing_recommended,
        "suggested_questions": suggested_questions,
    }


def render_gaps_markdown(gaps: dict) -> str:
    lines = [
        f"# Gaps, Calendar Mic-Check & Markers ({gaps['window']})",
        f"_First activity: {gaps.get('first_activity') or '-'} | Missing markers: {', '.join(gaps['missing_recommended_markers']) or 'none'}_",
        "",
        "## 1. Away / AFK / Sensor Gaps (>=15m)",
    ]
    if not gaps["gaps"]:
        lines.append("- None.")
    for g in gaps["gaps"]:
        mob = f" | **{len(g['mobile_t3_prompts'])} mobile T3 prompts**" if g["mobile_t3_prompts"] else ""
        loc = f" | loc: {'; '.join(g['location_context'])}" if g.get("location_context") else ""
        mscr = ""
        if g.get("mobile_work_minutes") or g.get("mobile_personal_minutes"):
            apps = f" ({', '.join(g['mobile_top_apps'])})" if g.get("mobile_top_apps") else ""
            mscr = f" | phone: W {g.get('mobile_work_minutes', 0)}m / P {g.get('mobile_personal_minutes', 0)}m{apps}"
        mk = f" | markers: {', '.join(m['tag'] for m in g['markers_in_gap'])}" if g["markers_in_gap"] else ""
        lines.append(f"- {g['start']}-{g['end']} (**{g['duration_minutes']}m**, `{g['kind']}`){loc}{mscr}{mob}{mk}")

    lines += ["", "## 2. Calendar vs. Laptop Mic"]
    if not gaps["calendar_mic_check"]:
        lines.append("- No calendar events in window.")
    for c in gaps["calendar_mic_check"]:
        flag = " **[NO_MIC_DETECTED]**" if c["no_mic_detected"] else ""
        lines.append(f"- {c['start']}-{c['end']} ({c['duration_minutes']}m): {c['title']} | mic: {c['mic_active_minutes']}m{flag}")

    lines += ["", "## 3. Logged Markers"]
    if not gaps["markers"]:
        lines.append("- None logged.")
    for m in gaps["markers"]:
        note = f": {m['note']}" if m["note"] else ""
        lines.append(f"- {m['timestamp']} `{m['tag']}`{note}")

    if gaps["suggested_questions"]:
        lines += ["", "## 4. Batched Gap Questions for User"]
        for q in gaps["suggested_questions"]:
            lines.append(f"- `[{q['topic']}]` {q['question']}")
    return "\n".join(lines)


def export_slices(
    start: datetime,
    end: datetime,
    window_label: str,
    out_dir: Path,
    n_slices: int,
    desktop_raw: dict,
    comms: dict,
    max_chars: int = 1200,
    db_path: Path = DEFAULT_T3_DB,
) -> dict:
    """Export N chronological Markdown slices interleaving T3 transcripts, 5-min AW+cadence blocks, and Comms Hub events."""
    n_slices = max(1, min(12, int(n_slices)))
    out_dir.mkdir(parents=True, exist_ok=True)
    start_iso = start.isoformat().replace("+00:00", "Z")
    end_iso = end.isoformat().replace("+00:00", "Z")
    tz = local_tz()

    # Chronological items: (ts, kind, markdown_block)
    items: list[tuple[float, str, str]] = []

    # 1. T3 top-level user + assistant transcript excerpts
    if db_path.exists():
        conn = open_ro_sqlite(db_path)
        try:
            projects = {r["project_id"]: (r["title"] or r["project_id"]) for r in conn.execute("SELECT project_id, title FROM projection_projects")}
            threads = {}
            for r in conn.execute(
                """
                SELECT thread_id, project_id, title,
                       COALESCE(json_extract(payload_json, '$.lineage.relationshipToParent'), '') AS rel
                FROM orchestration_v2_projection_threads
                """
            ):
                if r["rel"] == "subagent":
                    continue
                threads[r["thread_id"]] = (projects.get(r["project_id"], r["project_id"]), r["title"] or "(untitled)")

            rows = conn.execute(
                """
                SELECT
                    thread_id,
                    role,
                    created_at,
                    COALESCE(json_extract(payload_json, '$.createdBy'), role) AS created_by,
                    COALESCE(json_extract(payload_json, '$.creationSource'), 'web') AS csrc,
                    COALESCE(json_extract(payload_json, '$.text'), '') AS text
                FROM orchestration_v2_projection_messages
                WHERE role IN ('user', 'assistant')
                  AND created_at >= ? AND created_at <= ?
                ORDER BY created_at ASC
                """,
                (start_iso, end_iso),
            ).fetchall()

            for r in rows:
                th = threads.get(r["thread_id"])
                if th is None:
                    continue
                if r["role"] == "user" and r["created_by"] != "user":
                    continue
                dt = parse_iso(r["created_at"])
                if dt is None:
                    continue
                txt = str(r["text"] or "").strip()
                if not txt:
                    continue
                if len(txt) > max_chars:
                    txt = txt[:max_chars] + f"\n...[truncated, {len(r['text'])} chars total]"
                proj, title = th
                role_tag = f"USER [{r['csrc']}]" if r["role"] == "user" else "ASSISTANT"
                block = (
                    f"### {fmt_local_time(dt)} | T3 {role_tag} | {proj} / {title}\n"
                    f"{txt}\n"
                )
                items.append((dt.timestamp(), "t3_msg", block))
        finally:
            conn.close()

    # 2. 5-minute ActivityWatch + evdev input cadence summaries
    if desktop_raw.get("available"):
        bucket_5m: dict[int, dict] = defaultdict(lambda: {
            "active_sec": 0.0,
            "where": Counter(),
            "keys": 0,
            "clicks": 0,
            "calls_sec": 0.0,
        })
        for seg in desktop_raw.get("segments") or []:
            if _is_ignored_web_or_chrome(seg["app"], seg["domain"], seg.get("url", ""), seg["title"]):
                continue
            b_idx = int(seg["s"] // 300)
            b = bucket_5m[b_idx]
            b["active_sec"] += seg["dur"]
            if seg.get("category") == "calls":
                b["calls_sec"] += seg["dur"]
            where = seg["domain"] or seg.get("git_repo") or seg["app"]
            t_short = seg["title"][:45] if seg["title"] else ""
            lbl = f"{where} ({t_short})" if t_short and t_short.lower() != where.lower() else where
            b["where"][lbl] += seg["dur"]
        for s, _e, d in desktop_raw.get("input_events") or []:
            b_idx = int(s // 300)
            bucket_5m[b_idx]["keys"] += int(d.get("key_events") or 0)
            bucket_5m[b_idx]["clicks"] += int(d.get("click_events") or 0)

        for b_idx in sorted(bucket_5m.keys()):
            b = bucket_5m[b_idx]
            if b["active_sec"] < 15.0 and b["keys"] < 5:
                continue
            bs = b_idx * 300.0
            be = bs + 300.0
            act_m = round(b["active_sec"] / 60.0, 1)
            kpm = round(b["keys"] / max(b["active_sec"] / 60.0, 0.5), 1)
            top_w = ", ".join(f"{k} {round(v/60.0, 1)}m" for k, v in b["where"].most_common(3))
            call_note = f" | CALL {round(b['calls_sec']/60.0, 1)}m" if b["calls_sec"] >= 15.0 else ""
            s_lbl = fmt_local_time(datetime.fromtimestamp(bs, tz=timezone.utc))
            e_lbl = fmt_local_time(datetime.fromtimestamp(be, tz=timezone.utc))
            block = f"- **{s_lbl}-{e_lbl}** [AW 5m] active {act_m}m | keys {b['keys']} ({kpm} kpm), clicks {b['clicks']}{call_note} | {top_w}\n"
            items.append((bs, "aw_5m", block))

        # 3. Markers
        for m in desktop_raw.get("markers") or []:
            note = f": {m['note']}" if m["note"] else ""
            items.append((m["ts"], "marker", f"- **{m['timestamp']}** [MARKER] `{m['tag']}`{note}\n"))

    # 4. Comms Hub chronological events
    for ts, line in (comms.get("_internal", {}).get("chrono_events") or []):
        t_lbl = fmt_local_time(datetime.fromtimestamp(ts, tz=timezone.utc))
        items.append((ts, "comms", f"- **{t_lbl}** {line}\n"))

    items.sort(key=lambda x: x[0])

    # Partition chronologically into N roughly equal character-weight slices.
    slices_meta: list[dict] = []
    if not items:
        for idx in range(1, n_slices + 1):
            p = out_dir / f"slice_{idx}.md"
            p.write_text(f"# Telemetry Slice {idx}/{n_slices} ({window_label})\n\n(No events in window.)\n", encoding="utf-8")
            slices_meta.append({
                "index": idx, "path": str(p), "start": "-", "end": "-",
                "items": 0, "t3_messages": 0, "aw_blocks": 0, "comms_events": 0, "bytes": p.stat().st_size,
            })
        return {"window": window_label, "out_dir": str(out_dir), "total_items": 0, "slices": slices_meta}

    total_chars = sum(len(x[2]) for x in items)
    target_per_slice = max(1, total_chars / n_slices)
    partitions: list[list[tuple[float, str, str]]] = []
    cur_part: list[tuple[float, str, str]] = []
    cur_chars = 0
    for idx_i, item in enumerate(items):
        cur_part.append(item)
        cur_chars += len(item[2])
        remaining_items = len(items) - idx_i - 1
        remaining_slices = n_slices - len(partitions) - 1
        if remaining_slices > 0 and cur_chars >= target_per_slice and remaining_items >= remaining_slices:
            partitions.append(cur_part)
            cur_part = []
            cur_chars = 0
    if cur_part:
        partitions.append(cur_part)
    while len(partitions) < n_slices:
        partitions.append([])

    for idx, part in enumerate(partitions, start=1):
        p = out_dir / f"slice_{idx}.md"
        if part:
            s_lbl = fmt_local_time(datetime.fromtimestamp(part[0][0], tz=timezone.utc))
            e_lbl = fmt_local_time(datetime.fromtimestamp(part[-1][0], tz=timezone.utc))
        else:
            s_lbl, e_lbl = "-", "-"
        t3_cnt = sum(1 for _, k, _ in part if k == "t3_msg")
        aw_cnt = sum(1 for _, k, _ in part if k == "aw_5m")
        cm_cnt = sum(1 for _, k, _ in part if k == "comms")
        header = (
            f"# Telemetry Slice {idx}/{n_slices} ({window_label})\n"
            f"_Time range: {s_lbl} to {e_lbl} | Items: {len(part)} (T3 msgs: {t3_cnt}, AW 5m blocks: {aw_cnt}, Comms: {cm_cnt})_\n\n"
        )
        body = "\n".join(x[2] for x in part) if part else "(No events in this slice.)\n"
        p.write_text(header + body, encoding="utf-8")
        slices_meta.append({
            "index": idx,
            "path": str(p),
            "start": s_lbl,
            "end": e_lbl,
            "items": len(part),
            "t3_messages": t3_cnt,
            "aw_blocks": aw_cnt,
            "comms_events": cm_cnt,
            "bytes": p.stat().st_size,
        })

    return {
        "window": window_label,
        "out_dir": str(out_dir),
        "total_items": len(items),
        "slices": slices_meta,
    }


def compute_packet(
    start: datetime,
    end: datetime,
    window_label: str,
    aw: AWReader,
    cat_cfg: dict,
    use_llm: bool = True,
    keep_raw_urls: bool = False,
    min_gap_minutes: float = 15.0,
) -> dict:
    """Single-call comprehensive telemetry packet combining audit, hourly, gaps, comms, markers, and T3 summary."""
    t3 = compute_t3_metrics(start, end)
    desktop_raw = build_desktop_segments(aw, start, end, cat_cfg, keep_raw_urls=keep_raw_urls)
    cli_sessions = load_cli_agent_sessions(start, end)
    comms = compute_comms_detailed(start, end)
    git_scorecard = collect_local_git_commits(start, end)

    audit = compute_audit(
        start,
        end,
        window_label,
        aw,
        cat_cfg,
        use_llm=use_llm,
        keep_raw_urls=keep_raw_urls,
        t3=t3,
        desktop_raw=desktop_raw,
        cli_sessions=cli_sessions,
        comms_scorecard=comms["_internal"]["scorecard"],
        comms_context=comms["_internal"]["comms_context"],
        git_scorecard=git_scorecard,
    )
    hourly = compute_hourly(start, end, window_label, desktop_raw, t3, comms)
    gaps = compute_gaps(start, end, window_label, desktop_raw, t3, comms, min_minutes=min_gap_minutes)
    t3_compact = {
        "available": t3.get("available", False),
        "throughput": t3.get("throughput"),
        "leverage": t3.get("leverage"),
        "hitl_latency": t3.get("hitl_latency"),
        "live_state": t3.get("live_state"),
        "by_project": (t3.get("by_project") or [])[:8],
    }

    mobile_summary = None
    venue_summary = None
    try:
        import mobile_analytics
        mobile_summary = mobile_analytics.compute_mobile_summary(start, end, window_label, cat_cfg)
        venue_summary = mobile_analytics.compute_venue_analytics(start, end, window_label, desktop_raw, t3, cat_cfg)
    except Exception:
        pass

    return {
        "window": window_label,
        "start_utc": start.isoformat().replace("+00:00", "Z"),
        "end_utc": end.isoformat().replace("+00:00", "Z"),
        "audit": audit,
        "hourly": hourly,
        "gaps": gaps,
        "comms": strip_internal(comms),
        "markers": gaps["markers"],
        "t3_summary": t3_compact,
        "mobile": mobile_summary,
        "venues": venue_summary,
    }


def render_packet_markdown(packet: dict) -> str:
    sections = [
        render_audit_markdown(packet["audit"]),
        "",
        "---",
        "",
        render_hourly_markdown(packet["hourly"]),
        "",
        "---",
        "",
        render_gaps_markdown(packet["gaps"]),
        "",
        "---",
        "",
        render_comms_markdown(packet["comms"], packet["window"]),
    ]
    try:
        import mobile_analytics
        if (packet.get("venues") or {}).get("available"):
            sections += ["", "---", "", mobile_analytics.render_venues_markdown(packet["venues"])]
        if (packet.get("mobile") or {}).get("available"):
            sections += ["", "---", "", mobile_analytics.render_mobile_markdown(packet["mobile"])]
    except Exception:
        pass
    return "\n".join(sections)


def _window_from_args(args) -> tuple[datetime, datetime, str]:
    return resolve_window(
        today=args.today,
        yesterday=args.yesterday,
        days=args.days,
        hours=args.hours,
        since=args.since,
        until=args.until,
        day_start_hour=args.day_start_hour,
        midnight=args.midnight,
    )


def cmd_status(args) -> int:
    aw = AWReader(args.host, args.port)
    info = aw.info()
    buckets = aw.buckets() if info else {}
    t3_ok = DEFAULT_T3_DB.exists()
    t3_runs = None
    t3_latest = None
    if t3_ok:
        try:
            conn = open_ro_sqlite(DEFAULT_T3_DB)
            row = conn.execute("SELECT count(*), max(requested_at) FROM orchestration_v2_projection_runs").fetchone()
            t3_runs = int(row[0])
            t3_latest = fmt_local_dt(parse_iso(row[1]))
            conn.close()
        except Exception as exc:
            t3_ok = False
            t3_latest = str(exc)

    # Collector health check directly from local AW SQLite DB (fast, read-only).
    bucket_health: dict[str, dict] = {}
    health_warnings: list[str] = []
    now_ns = int(datetime.now(timezone.utc).timestamp() * 1e9)
    if DEFAULT_AW_DB.exists():
        try:
            aconn = open_ro_sqlite(DEFAULT_AW_DB)
            for bid, bname in aconn.execute("SELECT id, name FROM buckets ORDER BY name"):
                cnt, mx = aconn.execute("SELECT count(*), max(endtime) FROM events WHERE bucketrow = ?", (bid,)).fetchone()
                age_min = round((now_ns - int(mx)) / 60e9, 1) if mx else None
                latest_s = fmt_local_dt(datetime.fromtimestamp(int(mx) / 1e9, tz=timezone.utc)) if mx else None
                bucket_health[bname] = {"rows": int(cnt or 0), "latest": latest_s, "age_minutes": age_min}
            aconn.close()
        except Exception:
            pass

    if info is None:
        health_warnings.append("CRITICAL: aw-server is unreachable on loopback.")
    else:
        required_prefixes = [
            ("aw-watcher-window", "Window watcher (awatcher)"),
            ("aw-watcher-afk", "AFK watcher (awatcher)"),
            ("aw-watcher-input", "Evdev input cadence watcher"),
            ("aw-watcher-media", "Media/call mic watcher (telemetry-enricher)"),
            ("aw-watcher-terminal", "Terminal CWD watcher (telemetry-enricher)"),
            ("aw-watcher-t3-activity", "T3 Code renderer activity hook"),
        ]
        for pref, desc in required_prefixes:
            matched = [b for b in buckets.keys() if b.startswith(pref)]
            if not matched:
                health_warnings.append(f"MISSING BUCKET: {pref}* ({desc}) has not reported yet.")
                continue
            rows_sum = sum((bucket_health.get(b) or {}).get("rows", 0) for b in matched)
            ages = [
                (bucket_health.get(b) or {}).get("age_minutes")
                for b in matched
                if (bucket_health.get(b) or {}).get("age_minutes") is not None
            ]
            if rows_sum == 0:
                health_warnings.append(f"ZERO EVENTS: {matched[0]} ({desc}) exists but has 0 events.")
            elif ages and min(ages) > 24 * 60:
                health_warnings.append(f"STALE (>24h): {matched[0]} ({desc}) last event {round(min(ages)/60.0, 1)}h ago.")

    overrides_count = len(triage_mod.list_overrides(DEFAULT_TRIAGE_DB, limit=1000))
    mobile_hub_info: dict = {"configured": False}
    try:
        import mobile_sync
        hub = mobile_sync.HubClient()
        cache = mobile_sync.get_cache_status()
        hub_health = None
        if hub.configured():
            try:
                hub_health = hub.health(timeout=3.0)
            except Exception as exc:
                hub_health = {"ok": False, "error": str(exc)}
        mobile_hub_info = {
            "configured": hub.configured(),
            "url": hub.base_url,
            "hub_health": hub_health,
            "local_cache": cache,
        }
    except Exception:
        pass

    payload = {
        "healthy": len(health_warnings) == 0,
        "health_warnings": health_warnings,
        "aw_server": {"reachable": info is not None, "url": f"http://{args.host}:{args.port}", "info": info},
        "aw_buckets": sorted(buckets.keys()),
        "bucket_health": bucket_health,
        "t3code_db": {"path": str(DEFAULT_T3_DB), "available": t3_ok, "total_runs": t3_runs, "latest_run": t3_latest},
        "triage_db": {"path": str(DEFAULT_TRIAGE_DB), "exists": DEFAULT_TRIAGE_DB.exists(), "overrides": overrides_count},
        "mobile_hub": mobile_hub_info,
        "categories_file": {"path": str(DEFAULT_CATEGORIES), "exists": DEFAULT_CATEGORIES.exists()},
        "goals_file": {"path": str(DEFAULT_GOALS), "exists": DEFAULT_GOALS.exists()},
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"aw-server ({payload['aw_server']['url']}): {'OK' if info else 'UNREACHABLE'}")
        if health_warnings:
            print("HEALTH WARNINGS:")
            for w in health_warnings:
                print(f"  [!] {w}")
        else:
            print("collector health: ALL OK")
        print(f"aw buckets ({len(payload['aw_buckets'])}): {', '.join(payload['aw_buckets']) or '(none yet)'}")
        for bname in sorted(bucket_health.keys()):
            bh = bucket_health[bname]
            print(f"  - {bname}: {bh['rows']} rows (latest: {bh['latest'] or 'none'})")
        print(f"t3code DB ({DEFAULT_T3_DB}): {'OK' if t3_ok else 'MISSING'} ({t3_runs} runs, latest {t3_latest})")
        print(f"triage DB ({DEFAULT_TRIAGE_DB}): {'OK' if DEFAULT_TRIAGE_DB.exists() else 'will initialize on first audit'} ({overrides_count} manual overrides)")
        hh = mobile_hub_info.get("hub_health") or {}
        lc = mobile_hub_info.get("local_cache") or {}
        cur_seg = (hh.get("current_segment") or lc.get("current_segment") or {})
        cur_label = f", current={cur_seg.get('place_name')}" if cur_seg.get("place_name") else ""
        print(
            f"mobile hub ({mobile_hub_info.get('url', '-')}): "
            f"{'OK' if hh.get('ok') else ('UNCONFIGURED' if not mobile_hub_info.get('configured') else 'UNREACHABLE')}"
            f" (places={hh.get('places_count', lc.get('places_count', 0))}{cur_label})"
        )
        print(f"categories ({DEFAULT_CATEGORIES}): {'OK' if DEFAULT_CATEGORIES.exists() else 'default fallback'}")
        print(f"goals ({DEFAULT_GOALS}): {'OK' if DEFAULT_GOALS.exists() else 'default fallback'}")
    return 0


def cmd_audit(args) -> int:
    start, end, label = _window_from_args(args)
    cat_cfg = load_categories()
    aw = AWReader(args.host, args.port)
    audit = compute_audit(
        start,
        end,
        label,
        aw,
        cat_cfg,
        use_llm=not args.no_llm,
        keep_raw_urls=args.raw_urls,
    )
    if args.json:
        print(json.dumps(audit, indent=2))
    else:
        print(render_audit_markdown(audit))
    return 0


def cmd_tag(args) -> int:
    if args.list:
        ov = triage_mod.list_overrides(DEFAULT_TRIAGE_DB)
        if args.json:
            print(json.dumps({"overrides": ov}, indent=2))
        else:
            if not ov:
                print("No manual triage overrides saved yet.")
            for item in ov:
                note = f" ({item['note']})" if item["note"] else ""
                print(f"- {item['unit_id']} => {item['bucket']}{note}")
        return 0
    if not args.unit_id or not args.bucket:
        print("usage: telem tag <unit_id> <critical|enabling|tangential|off-task|drift> [note]", file=sys.stderr)
        return 2
    note = " ".join(args.note).strip()
    res = triage_mod.set_override(args.unit_id, args.bucket, note, db_path=DEFAULT_TRIAGE_DB)
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(f"Saved override: `{res['unit_id']}` => **{res['bucket']}**" + (f" ({res['note']})" if res["note"] else ""))
    return 0


def cmd_summary(args) -> int:
    start, end, label = _window_from_args(args)
    cat_cfg = load_categories()
    aw = AWReader(args.host, args.port)
    t3 = compute_t3_metrics(start, end, project_filter=args.project)
    desktop_raw = build_desktop_segments(aw, start, end, cat_cfg, keep_raw_urls=args.raw_urls)
    agent_ivs = t3.get("_internal", {}).get("agent_intervals", []) if t3.get("available") else []
    desktop = compute_desktop_metrics(desktop_raw, cat_cfg, agent_intervals=agent_ivs)
    corr = compute_correlation(desktop_raw, t3, cat_cfg)
    out = {
        "window": label,
        "start_utc": start.isoformat().replace("+00:00", "Z"),
        "end_utc": end.isoformat().replace("+00:00", "Z"),
        "desktop": desktop,
        "t3code": strip_internal(t3),
        "correlation": corr,
    }
    if args.json:
        print(json.dumps(out, indent=2))
    else:
        print(render_summary_markdown(out))
    return 0


def cmd_t3(args) -> int:
    start, end, label = _window_from_args(args)
    t3 = strip_internal(compute_t3_metrics(start, end, project_filter=args.project))
    t3["window"] = label
    if args.json:
        print(json.dumps(t3, indent=2))
    else:
        print(render_t3_markdown(t3, label))
    return 0


def cmd_correlate(args) -> int:
    start, end, label = _window_from_args(args)
    cat_cfg = load_categories()
    aw = AWReader(args.host, args.port)
    t3 = compute_t3_metrics(start, end, project_filter=args.project)
    desktop_raw = build_desktop_segments(aw, start, end, cat_cfg, keep_raw_urls=args.raw_urls)
    corr = compute_correlation(desktop_raw, t3, cat_cfg)
    corr["window"] = label
    print(json.dumps(corr, indent=2))
    return 0


def cmd_timeline(args) -> int:
    start, end, label = _window_from_args(args)
    cat_cfg = load_categories()
    aw = AWReader(args.host, args.port)
    desktop_raw = build_desktop_segments(aw, start, end, cat_cfg, keep_raw_urls=args.raw_urls)
    if not desktop_raw.get("available"):
        out = {"window": label, "available": False, "error": desktop_raw.get("error")}
        print(json.dumps(out, indent=2) if args.json else out["error"])
        return 0
    rows = []
    for s in desktop_raw["segments"]:
        if s["dur"] < args.min_seconds:
            continue
        rows.append({
            "start": fmt_local_time(datetime.fromtimestamp(s["s"], tz=timezone.utc)),
            "end": fmt_local_time(datetime.fromtimestamp(s["e"], tz=timezone.utc)),
            "minutes": round(s["dur"] / 60.0, 1),
            "category": s["category"],
            "app": s["app"],
            "domain": s["domain"],
            "git_repo": s.get("git_repo", ""),
            "fg_cmd": s.get("fg_cmd", ""),
            "cadence": s.get("cadence", ""),
            "title": s["title"][:90],
        })
    if args.json:
        print(json.dumps({"window": label, "blocks": rows, "markers": desktop_raw["markers"]}, indent=2))
    else:
        print(f"## Timeline ({label})")
        for r in rows:
            extra = r["domain"] or (f"{r['git_repo']}:{r['fg_cmd']}" if r["git_repo"] else r["fg_cmd"])
            where = f"{r['app']} ({extra})" if extra else r["app"]
            print(f"- {r['start']}-{r['end']} ({r['minutes']}m) [{r['category']}] {where}: {r['title']}")
    return 0


def cmd_drift(args) -> int:
    start, end, label = _window_from_args(args)
    cat_cfg = load_categories()
    aw = AWReader(args.host, args.port)
    t3 = compute_t3_metrics(start, end)
    desktop_raw = build_desktop_segments(aw, start, end, cat_cfg, keep_raw_urls=args.raw_urls)
    agent_ivs = t3.get("_internal", {}).get("agent_intervals", []) if t3.get("available") else []
    desktop = compute_desktop_metrics(desktop_raw, cat_cfg, drift_min_minutes=args.min_minutes, agent_intervals=agent_ivs)
    out = {
        "window": label,
        "available": desktop.get("available", False),
        "drift_episodes": desktop.get("drift_episodes", []),
        "ping_pong_bursts": desktop.get("attention", {}).get("ping_pong_bursts", []),
        "switches_per_active_hour": desktop.get("attention", {}).get("switches_per_active_hour"),
    }
    if args.json:
        print(json.dumps(out, indent=2))
    else:
        print(f"## Drift & Fragmentation ({label})")
        if not out["available"]:
            print(desktop.get("error", "Unavailable"))
            return 0
        print(f"- Context switches/active hr: {out['switches_per_active_hour']}")
        print(f"- Ping-pong bursts (>=12 switches/10m): {len(out['ping_pong_bursts'])}")
        for ep in out["drift_episodes"]:
            pb = ep["preceded_by"]
            trig = f" (after {pb['domain'] or pb.get('git_repo') or pb['app']} [{pb['category']}])" if pb else ""
            t3_tag = " [T3 agent running]" if ep["t3_agent_running_at_start"] else ""
            print(f"- {ep['start']}-{ep['end']} ({ep['minutes']}m): {', '.join(ep['top_destinations'])}{trig}{t3_tag}")
    return 0


def cmd_hourly(args) -> int:
    start, end, label = _window_from_args(args)
    cat_cfg = load_categories()
    aw = AWReader(args.host, args.port)
    t3 = compute_t3_metrics(start, end)
    desktop_raw = build_desktop_segments(aw, start, end, cat_cfg, keep_raw_urls=args.raw_urls)
    comms = compute_comms_detailed(start, end)
    hourly = compute_hourly(start, end, label, desktop_raw, t3, comms)
    if args.json:
        print(json.dumps(hourly, indent=2))
    else:
        print(render_hourly_markdown(hourly))
    return 0


def cmd_gaps(args) -> int:
    start, end, label = _window_from_args(args)
    cat_cfg = load_categories()
    aw = AWReader(args.host, args.port)
    t3 = compute_t3_metrics(start, end)
    desktop_raw = build_desktop_segments(aw, start, end, cat_cfg, keep_raw_urls=args.raw_urls)
    comms = compute_comms_detailed(start, end)
    gaps = compute_gaps(start, end, label, desktop_raw, t3, comms, min_minutes=args.min_minutes)
    if args.json:
        print(json.dumps(gaps, indent=2))
    else:
        print(render_gaps_markdown(gaps))
    return 0


def cmd_comms(args) -> int:
    start, end, label = _window_from_args(args)
    comms = strip_internal(compute_comms_detailed(start, end))
    comms["window"] = label
    if args.json:
        print(json.dumps(comms, indent=2))
    else:
        print(render_comms_markdown(comms, label))
    return 0


def cmd_slices(args) -> int:
    start, end, label = _window_from_args(args)
    cat_cfg = load_categories()
    aw = AWReader(args.host, args.port)
    desktop_raw = build_desktop_segments(aw, start, end, cat_cfg, keep_raw_urls=args.raw_urls)
    comms = compute_comms_detailed(start, end)
    manifest = export_slices(
        start,
        end,
        label,
        Path(args.out),
        args.n,
        desktop_raw,
        comms,
        max_chars=args.max_chars,
    )
    if args.json:
        print(json.dumps(manifest, indent=2))
    else:
        print(f"Exported {len(manifest['slices'])} slices ({manifest['total_items']} items) to {manifest['out_dir']}:")
        for s in manifest["slices"]:
            print(f"- Slice {s['index']} ({s['start']}-{s['end']}): {s['path']} ({s['items']} items, {s['bytes']} bytes)")
    return 0


def cmd_packet(args) -> int:
    start, end, label = _window_from_args(args)
    cat_cfg = load_categories()
    aw = AWReader(args.host, args.port)
    packet = compute_packet(
        start,
        end,
        label,
        aw,
        cat_cfg,
        use_llm=not args.no_llm,
        keep_raw_urls=args.raw_urls,
        min_gap_minutes=args.min_gap_minutes,
    )
    if args.json:
        print(json.dumps(packet, indent=2))
    else:
        print(render_packet_markdown(packet))
    return 0


MARK_PRESETS = {
    "meds-20": ("meds", "20mg"),
    "meds-10": ("meds", "10mg"),
    "meds20": ("meds", "20mg"),
    "meds10": ("meds", "10mg"),
}


def cmd_mark(args) -> int:
    import meds_pk

    aw = AWReader(args.host, args.port)
    if args.list:
        days = getattr(args, "days", None)
        if days:
            start, end, label = resolve_window(days=days)
        else:
            start, end, label = resolve_window(today=True)
        buckets = aw.buckets()
        marker_ids = _find_buckets(buckets, ("aw-watcher-markers",))
        markers = []
        for bid in marker_ids:
            for ev in aw.events(bid, start, end):
                dt = parse_iso(ev.get("timestamp"))
                if dt is None:
                    continue
                d = ev.get("data") or {}
                markers.append({
                    "timestamp": fmt_local_dt(dt),
                    "tag": str(d.get("tag") or ""),
                    "note": str(d.get("note") or ""),
                })
        if args.json:
            print(json.dumps({"window": label, "markers": markers}, indent=2))
        else:
            print(f"## Markers ({label})")
            if not markers:
                print("- None logged in window.")
            for m in markers:
                note = f": {m['note']}" if m["note"] else ""
                print(f"- {m['timestamp']} `{m['tag']}`{note}")
        return 0
    if not args.tag:
        print("usage: telem mark <tag> [note] [--at '9:30am']  (or telem mark --list)", file=sys.stderr)
        return 2
    raw_tag = args.tag.strip().lower()
    note = " ".join(args.note).strip()
    if raw_tag in MARK_PRESETS:
        tag, default_note = MARK_PRESETS[raw_tag]
        note = f"{default_note} {note}".strip() if note else default_note
    else:
        tag = raw_tag
    at_dt = None
    if getattr(args, "at", None):
        try:
            at_dt = meds_pk.parse_at_timestamp(args.at)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    res = aw.add_marker(tag, note, at=at_dt)
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(f"Logged marker `{res['tag']}` at {res['timestamp']}" + (f": {res['note']}" if res["note"] else ""))
    return 0


def cmd_meds(args) -> int:
    import meds_pk

    if not any([args.today, args.yesterday, args.days, args.hours, args.since, args.until]):
        args.days = 14
    start, end, label = resolve_window(
        today=args.today,
        yesterday=args.yesterday,
        days=args.days,
        hours=args.hours,
        since=args.since,
        until=args.until,
        day_start_hour=0 if args.midnight else args.day_start_hour,
    )
    aw_db = Path(os.environ.get("TELEM_AW_DB", str(Path.home() / ".local/share/activitywatch/aw-server-rust/sqlite.db")))
    mins, doses, day_ctx = meds_pk.load_telemetry_window(aw_db, start, end)
    rep = meds_pk.compute_meds_report(
        mins,
        doses,
        day_ctx,
        drug_filter=args.drug,
        sigma_minutes=args.sigma,
        n_perm=args.permutations,
    )
    rep["window"] = label
    if args.html:
        out_path = Path(args.html)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(meds_pk.render_meds_html(rep), encoding="utf-8")
        rep["html_path"] = str(out_path)
    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        print(meds_pk.render_meds_markdown(rep))
        if args.html:
            print(f"\nHTML report written to: {args.html}")
    return 0


def cmd_sql(args) -> int:
    q = args.query.strip()
    if not re.match(r"^(select|with|pragma|explain)\b", q, re.IGNORECASE):
        print("Refused: read-only queries only (SELECT / WITH / PRAGMA / EXPLAIN).", file=sys.stderr)
        return 2
    if args.db == "t3":
        db_path = DEFAULT_T3_DB
    elif args.db == "aw":
        db_path = DEFAULT_AW_DB
    elif args.db == "mobile":
        import mobile_sync
        db_path = mobile_sync.DEFAULT_MOBILE_DB
    else:
        db_path = DEFAULT_TRIAGE_DB
    conn = open_ro_sqlite(db_path)
    try:
        cur = conn.execute(q)
        cols = [d[0] for d in (cur.description or [])]
        rows = cur.fetchmany(args.limit)
        data = [dict(zip(cols, r)) for r in rows]
        print(json.dumps({"db": str(db_path), "row_count": len(data), "rows": data}, indent=2, default=str))
    finally:
        conn.close()
    return 0


def add_window_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--today", action="store_true", help="Today's waking workday (default 5:00 AM local to now)")
    p.add_argument("--yesterday", action="store_true", help="Yesterday's full waking workday")
    p.add_argument("--days", type=int, default=None, help="Last N waking days including today")
    p.add_argument("--hours", type=float, default=None, help="Last H hours")
    p.add_argument("--since", default=None, help="Start date (YYYY-MM-DD) or ISO timestamp")
    p.add_argument("--until", default=None, help="End date (YYYY-MM-DD) or ISO timestamp")
    p.add_argument("--day-start-hour", type=int, default=5, help="Local waking-day start hour 0-23 (default 5)")
    p.add_argument("--midnight", action="store_true", help="Use midnight (00:00) day boundary instead of 5:00 AM")
    p.add_argument("--raw-urls", action="store_true", help="Keep URL query strings locally")
    p.add_argument("--json", action="store_true", help="Output JSON")


def cmd_kpi(args: argparse.Namespace) -> int:
    import kpi_gate

    action = (args.action or "status").lower()
    if action in ("unlock", "pause", "off", "disable"):
        rest = list(args.rest or [])
        duration = getattr(args, "duration", None)
        reason_tokens = rest
        if duration is None and rest:
            # Try longest leading prefix (3 -> 2 -> 1 tokens) as a duration spec.
            for k in (3, 2, 1):
                if len(rest) >= k:
                    cand = " ".join(rest[:k])
                    try:
                        kpi_gate.parse_override_duration(cand)
                        duration = cand
                        reason_tokens = rest[k:]
                        break
                    except ValueError:
                        pass
        reason = " ".join(reason_tokens).strip()
        try:
            res = kpi_gate.set_manual_unlock(
                reason=reason,
                duration=duration,
                db_path=DEFAULT_TRIAGE_DB,
            )
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            if res.get("expires_at_pt"):
                print(
                    f"After KPI disabled ({res['label']}, until {res['expires_at_pt']}): {res['reason']}\n"
                    f"Re-enable early with: telem kpi on"
                )
            else:
                print(
                    f"After KPI disabled ({res['label']}): {res['reason']}\n"
                    f"Re-enable with: telem kpi on"
                )
        return 0

    if action in ("lock", "resume", "on", "enable"):
        removed = kpi_gate.clear_manual_unlock(db_path=DEFAULT_TRIAGE_DB)
        if args.json:
            print(json.dumps({"cleared": removed}))
        else:
            print("After KPI override cleared (gate re-enabled)." if removed else "No After KPI override was active.")
        return 0

    if action in ("allow", "fire", "defer", "clear"):
        rest = list(args.rest or [])
        if not rest:
            print(f"Usage: telem kpi {action} <thread_id> [note]", file=sys.stderr)
            return 2
        tid = rest[0]
        note = " ".join(rest[1:]).strip()
        verdict = {
            "allow": "allow_kpi",
            "fire": "allow_urgent_fire",
            "defer": "gate_defer",
            "clear": "clear",
        }[action]
        res = kpi_gate.set_kpi_override(tid, verdict, note=note, db_path=DEFAULT_TRIAGE_DB)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            print(f"{tid} -> {res.get('verdict', 'cleared')}" + (f" ({note})" if note else ""))
        return 0

    if action == "calibrate":
        limit = max(1, min(60, int(args.limit or 25)))
        threads = kpi_gate.read_t3_threads_from_db(DEFAULT_T3_DB, limit=limit, include_settled=bool(args.all))
        snap = kpi_gate.fetch_checkin_today()
        ctx = kpi_gate.build_prompt_context(snap, db_path=DEFAULT_TRIAGE_DB, goals_path=DEFAULT_GOALS)
        rows = []
        for th in threads:
            tid = th["thread_id"]
            t1 = kpi_gate.tier1_gate_classify(th["project"], th["title"], th["prompts"])
            if t1 is not None:
                res = t1
            elif args.no_llm:
                res = {"verdict": "gate_defer", "reason": "No Tier-1 match (--no-llm)", "source": "dry-run", "model": ""}
            else:
                res = kpi_gate.classify_with_codex(
                    thread_id=tid,
                    project=th["project"],
                    title=th["title"],
                    prompts=th["prompts"],
                    prompt_context_text=ctx["text"],
                ) or {"verdict": "gate_defer", "reason": "codex fallback unavailable", "source": "fallback", "model": ""}
            if args.save and res.get("verdict"):
                kpi_gate.record_verdict(
                    tid,
                    res["verdict"],
                    reason=res.get("reason", ""),
                    source=res.get("source", "calibrate"),
                    model=res.get("model", ""),
                    project=th["project"],
                    title=th["title"],
                    prompt_count=th["prompt_count"],
                    kpi_date=ctx["kpiDate"],
                    goals_hash=ctx["goalsHash"],
                    db_path=DEFAULT_TRIAGE_DB,
                )
            rows.append({
                "thread_id": tid,
                "project": th["project"],
                "title": th["title"],
                "prompts": th["prompt_count"],
                **res,
            })
        if args.json:
            print(json.dumps(rows, indent=2, ensure_ascii=False))
        else:
            for r in rows:
                tag = "DEFER" if r["verdict"] == "gate_defer" else ("FIRE " if r["verdict"] == "allow_urgent_fire" else "KPI  ")
                print(f"[{tag}] {r['thread_id'][:8]} | {r['project'][:18]:<18} | {r['title'][:42]:<42} | {r['source']:<14} | {r['reason']}")
        return 0

    # Default: status / refresh
    svc = kpi_gate.KpiGateService(t3_db=DEFAULT_T3_DB, triage_db=DEFAULT_TRIAGE_DB, goals_path=DEFAULT_GOALS)
    svc.refresh_kpi()
    state = svc.get_state()
    if args.json:
        print(json.dumps(state, indent=2, ensure_ascii=False))
        return 0

    kpi = state["kpi"]
    status_label = "UNLOCKED" if kpi.get("unlocked") else "GATED"
    reasons = []
    if kpi.get("free_for_day"):
        reasons.append("free_for_day")
    if kpi.get("free_for_week"):
        reasons.append("free_for_week")
    if kpi.get("manual_unlock"):
        mu = kpi["manual_unlock"]
        if mu.get("expires_at_pt"):
            rem = mu.get("remaining_label") or ""
            rem_part = f", {rem} left" if rem else ""
            reasons.append(f"override: {mu.get('label') or 'timed'}{rem_part}, until {mu['expires_at_pt']}")
        else:
            reasons.append(f"override: {mu.get('label') or 'until re-enabled'}")
    suffix = f" ({', '.join(reasons)})" if reasons else ""
    print(f"KPI Gate [{kpi.get('date')}]: {status_label}{suffix}")
    for it in kpi.get("items") or []:
        val = "?" if it.get("value") is None else str(it.get("value"))
        wk = "?" if it.get("week_total") is None else str(it.get("week_total"))
        mark = "DONE" if it.get("done") else "open"
        print(f"  - {it['short']:<20} {val}/{it['daily_target']} {it['unit']} (week {wk}/{it['weekly_target']}) [{mark}]")

    eff = state.get("effective") or {}
    threads = kpi_gate.read_t3_threads_from_db(DEFAULT_T3_DB, limit=25, include_settled=False)
    if threads:
        print("\nActive T3 threads:")
        for th in threads:
            e = eff.get(th["thread_id"])
            if e:
                tag = "DEFER" if e["gated"] else ("FIRE " if e["verdict"] == "allow_urgent_fire" else "KPI  ")
                note = f"{e['source']}: {e['reason']}"
            else:
                tag = "UNCLS"
                note = "not classified yet"
            print(f"  [{tag}] {th['thread_id'][:8]} | {th['project'][:16]:<16} | {th['title'][:40]:<40} | {note}")
    return 0


def cmd_venues(args) -> int:
    import mobile_analytics
    import mobile_sync

    if getattr(args, "sync", False):
        mobile_sync.sync_from_hub()
    start, end, label = _window_from_args(args)
    cat_cfg = load_categories()
    aw = AWReader(args.host, args.port)
    desktop_raw = build_desktop_segments(aw, start, end, cat_cfg, keep_raw_urls=args.raw_urls)
    t3 = compute_t3_metrics(start, end)
    data = mobile_analytics.compute_venue_analytics(start, end, label, desktop_raw, t3, cat_cfg)
    if args.json:
        print(json.dumps(data, indent=2))
    else:
        print(mobile_analytics.render_venues_markdown(data))
    return 0


def cmd_mobile(args) -> int:
    import mobile_analytics
    import mobile_sync

    if getattr(args, "sync", False):
        mobile_sync.sync_from_hub()
    start, end, label = _window_from_args(args)
    cat_cfg = load_categories()
    data = mobile_analytics.compute_mobile_summary(start, end, label, cat_cfg, profile_filter=args.profile)
    if args.json:
        print(json.dumps(data, indent=2))
    else:
        print(mobile_analytics.render_mobile_markdown(data))
    return 0


def cmd_place(args) -> int:
    import mobile_sync

    hub = mobile_sync.HubClient()
    action = (args.action or "list").lower()

    if action == "sync":
        res = mobile_sync.sync_from_hub()
        print(json.dumps(res, indent=2) if args.json else f"Sync: {res}")
        return 0 if res.get("ok") else 1

    if action == "recompute":
        if not hub.configured():
            print("Hub token not configured (~/.config/telemetry/hub-token).", file=sys.stderr)
            return 1
        res = hub.recompute(days=args.days or 30.0, allow_osm=not args.no_osm)
        sync_res = mobile_sync.sync_from_hub()
        out = {"recompute": res, "sync": sync_res}
        print(json.dumps(out, indent=2) if args.json else f"Recomputed {res.get('segments')} segments; synced {sync_res.get('segments_synced')}.")
        return 0

    if action == "list":
        places = hub.list_places() if hub.configured() else mobile_sync.load_cached_places()
        if args.json:
            print(json.dumps({"places": places}, indent=2))
        else:
            if not places:
                print("No saved places yet. Use `telem place add \"Sightglass Coffee\" --type cafe --here`.")
            for pl in places:
                loc = f"({pl['lat']:.5f}, {pl['lon']:.5f}, r={int(pl['radius_m'])}m)" if pl.get("lat") is not None else "(wifi-only)"
                wifi = f" bssids={pl.get('wifi_bssids') or []}" if pl.get("wifi_bssids") else ""
                print(f"  [{pl['id']}] {pl['name']} [{pl['venue_type']}] {loc}{wifi}")
        return 0

    if action == "add":
        if not hub.configured():
            print("Hub token not configured (~/.config/telemetry/hub-token).", file=sys.stderr)
            return 1
        name = " ".join(args.name or []).strip()
        if not name:
            print("Usage: telem place add \"Place Name\" [--type cafe|home|office|coworking|gym|restaurant|other] [--here]", file=sys.stderr)
            return 2
        lat = args.lat
        lon = args.lon
        bssids = list(args.bssid or [])
        ssids = list(args.ssid or [])

        if args.here:
            wifi = mobile_sync.read_wifi_state()
            if wifi.get("bssid"):
                bssids.append(wifi["bssid"])
            if wifi.get("ssid"):
                ssids.append(wifi["ssid"])
            if lat is None or lon is None:
                mobile_sync.sync_from_hub()
                st = mobile_sync.get_cache_status()
                lp = st.get("latest_ping") or {}
                if lp.get("lat") is not None and lp.get("lon") is not None:
                    lat = float(lp["lat"])
                    lon = float(lp["lon"])
                    if lp.get("wifi_bssid"):
                        bssids.append(str(lp["wifi_bssid"]))
                    if lp.get("wifi_ssid"):
                        ssids.append(str(lp["wifi_ssid"]))

        body = {
            "name": name,
            "venue_type": args.venue_type,
            "lat": lat,
            "lon": lon,
            "radius_m": args.radius,
            "wifi_bssids": bssids,
            "wifi_ssids": ssids,
        }
        res = hub.upsert_place(body)
        mobile_sync.sync_from_hub()
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            pl = res.get("place") or {}
            print(f"Saved place [{pl.get('id')}]: {pl.get('name')} ({pl.get('venue_type')}) bssids={pl.get('wifi_bssids')}")
        return 0

    if action == "delete":
        if not hub.configured() or not args.name:
            print("Usage: telem place delete <id>", file=sys.stderr)
            return 2
        pid = int(args.name[0])
        res = hub.delete_place(pid)
        mobile_sync.sync_from_hub()
        print(json.dumps(res, indent=2) if args.json else f"Deleted place {pid}: {res}")
        return 0

    return 2


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="telem", description="Personal ADHD telemetry, T3 Code metrics & strategic audit CLI (v2)")
    p.add_argument("--host", default=DEFAULT_AW_HOST)
    p.add_argument("--port", type=int, default=DEFAULT_AW_PORT)
    sub = p.add_subparsers(dest="cmd", required=True)

    s_status = sub.add_parser("status", help="Check aw-server, buckets, triage DB, and T3 Code DB health")
    s_status.add_argument("--json", action="store_true")
    s_status.set_defaults(func=cmd_status)

    s_audit = sub.add_parser("audit", help="Goal-aware strategic productivity audit (true human time + outputs scorecard)")
    add_window_flags(s_audit)
    s_audit.add_argument("--no-llm", action="store_true", help="Use only overrides, Tier 1 rules, cache, and deterministic fallback")
    s_audit.set_defaults(func=cmd_audit)

    s_tag = sub.add_parser("tag", help="Persist a manual triage override for a work unit ID")
    s_tag.add_argument("unit_id", nargs="?", default=None)
    s_tag.add_argument("bucket", nargs="?", default=None, choices=STRATEGIC_BUCKETS)
    s_tag.add_argument("note", nargs="*")
    s_tag.add_argument("--list", action="store_true", help="List saved overrides")
    s_tag.add_argument("--json", action="store_true")
    s_tag.set_defaults(func=cmd_tag)

    s_sum = sub.add_parser("summary", help="Unified Desktop + Browser + Terminal + T3 Code ADHD summary")
    add_window_flags(s_sum)
    s_sum.add_argument("--project", default=None, help="Filter T3 metrics by project substring")
    s_sum.set_defaults(func=cmd_summary)

    s_t3 = sub.add_parser("t3", help="Deep T3 Code productivity, parallelism, and HITL latency metrics")
    add_window_flags(s_t3)
    s_t3.add_argument("--project", default=None, help="Filter by project substring")
    s_t3.set_defaults(func=cmd_t3)

    s_corr = sub.add_parser("correlate", help="Cross-correlate T3 Code runs with desktop/browser/Pomodoro activity")
    add_window_flags(s_corr)
    s_corr.add_argument("--project", default=None)
    s_corr.set_defaults(func=cmd_correlate)

    s_tl = sub.add_parser("timeline", help="Noise-filtered chronological activity timeline")
    add_window_flags(s_tl)
    s_tl.add_argument("--min-seconds", type=float, default=30.0)
    s_tl.set_defaults(func=cmd_timeline)

    s_dr = sub.add_parser("drift", help="Drift and off-task episodes, preceding triggers, and switch bursts")
    add_window_flags(s_dr)
    s_dr.add_argument("--min-minutes", type=float, default=5.0)
    s_dr.set_defaults(func=cmd_drift)

    s_hr = sub.add_parser("hourly", help="Hourly table of active min, evdev keystrokes/kpm/clicks, T3 desktop vs mobile prompts, and Comms Hub")
    add_window_flags(s_hr)
    s_hr.set_defaults(func=cmd_hourly)

    s_gp = sub.add_parser("gaps", help="Detect >15m AFK/locked/sensor gaps, calendar mic-check, mobile T3 prompts in gaps, and markers")
    add_window_flags(s_gp)
    s_gp.add_argument("--min-minutes", type=float, default=15.0)
    s_gp.set_defaults(func=cmd_gaps)

    s_cm = sub.add_parser("comms", help="Detailed Comms Hub drafts by status/hour + outbound raw_events grouped by recipient domain")
    add_window_flags(s_cm)
    s_cm.set_defaults(func=cmd_comms)

    s_sl = sub.add_parser("slices", help="Export N chronological Markdown slices (T3 transcripts + 5m AW/cadence + Comms) for parallel workers")
    add_window_flags(s_sl)
    s_sl.add_argument("--out", default="/tmp/telem-slices", help="Output directory for slice_1.md..slice_N.md")
    s_sl.add_argument("--n", type=int, default=4, help="Number of chronological slices (default 4)")
    s_sl.add_argument("--max-chars", type=int, default=1200, help="Max chars per T3 message excerpt")
    s_sl.set_defaults(func=cmd_slices)

    s_pk = sub.add_parser("packet", help="Single-call bundle combining audit, hourly, gaps, comms, markers, and T3 summary")
    add_window_flags(s_pk)
    s_pk.add_argument("--no-llm", action="store_true", help="Skip Tier-2 LLM triage inside audit")
    s_pk.add_argument("--min-gap-minutes", type=float, default=15.0)
    s_pk.set_defaults(func=cmd_packet)

    s_mk = sub.add_parser("mark", help="Log a quick personal marker (meds, wake, sleep, caffeine, meal, side-effect, p0)")
    s_mk.add_argument("tag", nargs="?", default=None)
    s_mk.add_argument("note", nargs="*")
    s_mk.add_argument("--at", default=None, help="Backdate marker time in PT (e.g. '9:30am', '13:40', '20m ago', 'YYYY-MM-DD HH:MM')")
    s_mk.add_argument("--list", action="store_true", help="List logged markers")
    s_mk.add_argument("--days", type=int, default=None, help="Days to include with --list")
    s_mk.add_argument("--json", action="store_true")
    s_mk.set_defaults(func=cmd_mark)

    s_md = sub.add_parser("meds", help="Dose-aligned Gaussian PK curves, noise/confound validation, and longitudinal tolerance report")
    add_window_flags(s_md)
    s_md.add_argument("--drug", default=None, help="Filter to a single drug/formulation substring (e.g. adderall-ir, vyvanse)")
    s_md.add_argument("--sigma", type=float, default=15.0, help="Gaussian kernel bandwidth in minutes (default 15)")
    s_md.add_argument("--permutations", type=int, default=1500, help="Circular-shift permutations for p-values (default 1500)")
    s_md.add_argument("--html", default=None, help="Write printable clinical HTML report to this path")
    s_md.set_defaults(func=cmd_meds)

    s_sql = sub.add_parser("sql", help="Run a read-only SQLite query against T3 Code, ActivityWatch, triage, or mobile cache DB")
    s_sql.add_argument("query")
    s_sql.add_argument("--db", choices=["t3", "aw", "triage", "mobile"], default="t3")
    s_sql.add_argument("--limit", type=int, default=200)
    s_sql.set_defaults(func=cmd_sql)

    s_ven = sub.add_parser("venues", help="Compare productivity, drift, T3 prompts, mobile time, and commute overhead across venues")
    add_window_flags(s_ven)
    s_ven.add_argument("--sync", action="store_true", help="Pull latest data from telem-hub before computing")
    s_ven.set_defaults(func=cmd_venues)

    s_mob = sub.add_parser("mobile", help="Mobile screen time and app breakdown across Work and Personal profiles")
    add_window_flags(s_mob)
    s_mob.add_argument("--profile", choices=["all", "personal", "work"], default="all")
    s_mob.add_argument("--sync", action="store_true", help="Pull latest data from telem-hub before computing")
    s_mob.set_defaults(func=cmd_mobile)

    s_pl = sub.add_parser("place", help="List, add/label, delete, or sync named venues (geofences + Wi-Fi BSSIDs)")
    s_pl.add_argument("action", nargs="?", default="list", choices=["list", "add", "delete", "sync", "recompute"])
    s_pl.add_argument("name", nargs="*", help="Place name (for add) or place ID (for delete)")
    s_pl.add_argument("--type", dest="venue_type", default="cafe", choices=["home", "office", "cafe", "coworking", "gym", "restaurant", "transit", "errand", "other"])
    s_pl.add_argument("--here", action="store_true", help="Attach current laptop Wi-Fi BSSID/SSID and latest phone GPS coordinates")
    s_pl.add_argument("--lat", type=float, default=None)
    s_pl.add_argument("--lon", type=float, default=None)
    s_pl.add_argument("--radius", type=float, default=65.0)
    s_pl.add_argument("--bssid", action="append", default=[])
    s_pl.add_argument("--ssid", action="append", default=[])
    s_pl.add_argument("--days", type=float, default=30.0, help="Days to recompute (for recompute)")
    s_pl.add_argument("--no-osm", action="store_true", help="Skip external OSM lookup during recompute")
    s_pl.add_argument("--json", action="store_true")
    s_pl.set_defaults(func=cmd_place)

    s_kpi = sub.add_parser("kpi", help="Inspect or manage T3 Code KPI gate (status, off/pause/unlock, on/resume/lock, allow, fire, defer, clear, calibrate)")
    s_kpi.add_argument(
        "action",
        nargs="?",
        default="status",
        choices=["status", "allow", "fire", "defer", "clear", "unlock", "pause", "off", "disable", "lock", "resume", "on", "enable", "refresh", "calibrate"],
    )
    s_kpi.add_argument("rest", nargs="*", help="[duration] [reason] for off/pause/unlock (e.g. '1h', 'today', '1d', 'until 5pm', 'forever'), or thread_id [note]")
    s_kpi.add_argument("--for", dest="duration", default=None, help="Explicit override duration (e.g. 30m, 1h, 2h, 4h, today, 1d, 3d, 1w, until 5pm, forever)")
    s_kpi.add_argument("--limit", type=int, default=25, help="Max threads for calibrate")
    s_kpi.add_argument("--all", action="store_true", help="Include settled threads in calibrate")
    s_kpi.add_argument("--no-llm", action="store_true", help="Tier-1 only dry-run in calibrate")
    s_kpi.add_argument("--save", action="store_true", help="Persist calibrate verdicts into triage.sqlite")
    s_kpi.add_argument("--json", action="store_true")
    s_kpi.set_defaults(func=cmd_kpi)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
