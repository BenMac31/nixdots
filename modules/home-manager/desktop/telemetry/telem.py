#!/usr/bin/env python3
"""Personal ADHD telemetry + T3 Code productivity analytics CLI (`telem`)."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import statistics
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request


DEFAULT_AW_HOST = os.environ.get("TELEM_AW_HOST", "127.0.0.1")
DEFAULT_AW_PORT = int(os.environ.get("TELEM_AW_PORT", "5600"))
DEFAULT_AW_DB = Path(os.environ.get("TELEM_AW_DB", str(Path.home() / ".local/share/activitywatch/aw-server-rust/sqlite.db")))
DEFAULT_T3_DB = Path(os.environ.get("TELEM_T3_DB", str(Path.home() / ".t3/userdata/statev2.sqlite")))
DEFAULT_CATEGORIES = Path(os.environ.get("TELEM_CATEGORIES", str(Path.home() / ".config/telemetry/categories.toml")))

BROWSER_APP_HINTS = ("brave", "librewolf", "firefox", "chromium", "chrome", "qutebrowser", "zen")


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
) -> tuple[datetime, datetime, str]:
    tz = local_tz()
    now_local = datetime.now(tz)
    midnight = now_local.replace(hour=0, minute=0, second=0, microsecond=0)

    if since or until:
        if since:
            s_dt = parse_iso(since) if "T" in since else datetime.fromisoformat(since).replace(tzinfo=tz)
        else:
            s_dt = midnight
        if until:
            u_dt = parse_iso(until) if "T" in until else (datetime.fromisoformat(until).replace(tzinfo=tz) + timedelta(days=1))
        else:
            u_dt = now_local
        assert s_dt is not None and u_dt is not None
        label = f"{fmt_local_dt(s_dt)} to {fmt_local_dt(u_dt)}"
        return s_dt.astimezone(timezone.utc), u_dt.astimezone(timezone.utc), label

    if hours is not None:
        s_dt = now_local - timedelta(hours=hours)
        return s_dt.astimezone(timezone.utc), now_local.astimezone(timezone.utc), f"last {hours:g}h"

    if yesterday:
        s_dt = midnight - timedelta(days=1)
        u_dt = midnight
        return s_dt.astimezone(timezone.utc), u_dt.astimezone(timezone.utc), f"yesterday ({s_dt.strftime('%Y-%m-%d')})"

    if today or (days is None and default_days == 1):
        return midnight.astimezone(timezone.utc), now_local.astimezone(timezone.utc), f"today ({midnight.strftime('%Y-%m-%d')})"

    n = max(1, int(days if days is not None else default_days))
    s_dt = midnight - timedelta(days=n - 1)
    return s_dt.astimezone(timezone.utc), now_local.astimezone(timezone.utc), f"last {n}d ({s_dt.strftime('%Y-%m-%d')} to {midnight.strftime('%Y-%m-%d')})"


def sanitize_url(url: str | None, keep_raw: bool = False) -> tuple[str, str]:
    if not url:
        return "", ""
    try:
        parsed = urllib.parse.urlsplit(url)
    except Exception:
        return "", ""
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if keep_raw:
        return host, url
    clean = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
    return host, clean


def load_categories(path: Path = DEFAULT_CATEGORIES) -> dict:
    fallback = {
        "productive_categories": ["agent-orchestration", "deep-work", "research", "system-nix", "writing"],
        "drift_categories": ["drift", "gaming"],
        "rules": [],
    }
    if not path.exists():
        return fallback
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        return {
            "productive_categories": list(data.get("productive_categories", fallback["productive_categories"])),
            "drift_categories": list(data.get("drift_categories", fallback["drift_categories"])),
            "rules": list(data.get("rules", [])),
        }
    except Exception:
        return fallback


def classify_event(app: str, title: str, domain: str, cat_cfg: dict) -> str:
    app_l = (app or "").lower()
    title_l = (title or "").lower()
    dom_l = (domain or "").lower()
    blob = f"{app_l} {dom_l} {title_l}"

    for rule in cat_cfg.get("rules", []):
        cat = str(rule.get("category") or "other")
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

    def _post(self, path: str, body: dict, timeout: float = 4.0):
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

    def add_marker(self, tag: str, note: str = "") -> dict:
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
        now = datetime.now(timezone.utc)
        ev = {
            "timestamp": now.isoformat().replace("+00:00", "Z"),
            "duration": 0,
            "data": {"tag": tag.strip(), "note": note.strip()},
        }
        self._post(f"/buckets/{urllib.parse.quote(bucket_id, safe='')}/events", ev)
        return {"bucket": bucket_id, "timestamp": fmt_local_dt(now), "tag": tag.strip(), "note": note.strip()}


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
                "settled_at": parse_iso(row["settled_at"]),
                "settled_override": row["settled_override"],
                "branch": row["branch"],
            }

        # Runs overlapping [start, end]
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
        hourly: dict[str, dict] = defaultdict(lambda: {
            "prompts": 0,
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

            # Ignore stale uncompleted non-running rows from before window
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
            model_key = f"{r['provider']}:{r['model'] or 'unknown'}"

            started_in_win = req_dt is not None and start_ts <= req_dt.timestamp() <= end_ts
            if started_in_win:
                status_counts[r["status"]] += 1
                hkey = req_dt.astimezone(tz).strftime("%Y-%m-%d %H:00")
                hourly[hkey]["runs_started"] += 1
                if not is_sub:
                    hourly[hkey]["threads"].add(r["thread_id"])

            if dur_in_win > 0:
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
                "project": th["project"],
                "is_subagent": is_sub,
                "status": r["status"],
                "cs": cs,
                "ce": ce,
            })

        # Exact sweep-line concurrency calculation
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

        # Human-authored user messages in window (excluding subagent threads)
        msg_rows = conn.execute(
            """
            SELECT
                m.thread_id,
                m.created_at,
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

        human_msgs: list[tuple[float, str, int]] = []
        active_hours_set: set[str] = set()
        hourly_threads: dict[str, set[str]] = defaultdict(set)
        for m in msg_rows:
            th = threads.get(m["thread_id"])
            if th is None or th["is_subagent"]:
                continue
            dt = parse_iso(m["created_at"])
            if dt is None:
                continue
            ts = dt.timestamp()
            human_msgs.append((ts, m["thread_id"], int(m["text_len"] or 0)))
            hkey = dt.astimezone(tz).strftime("%Y-%m-%d %H:00")
            active_hours_set.add(hkey)
            hourly_threads[hkey].add(m["thread_id"])
            hourly[hkey]["prompts"] += 1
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

        # Human-in-the-loop (HITL) response latency:
        # For each top-level completion in window, find the next human message on that thread.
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

        # Live waiting inbox (currently waiting on Ben)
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

        # Currently running live runs
        live_running = 0
        for row in conn.execute(
            "SELECT COUNT(*) FROM orchestration_v2_projection_runs WHERE status IN ('running', 'starting', 'preparing')"
        ):
            live_running = int(row[0])

        # Linked PRs in window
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

        # Format projects and models cleanly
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
                "runs_started": h["runs_started"],
                "agent_minutes": round(h["agent_sec"] / 60.0, 1),
                "distinct_threads": len(h["threads"]),
            })

        active_hours_count = len(active_hours_set)
        return {
            "available": True,
            "throughput": {
                "human_prompts": len(human_msgs),
                "active_hours": active_hours_count,
                "prompts_per_active_hour": round(len(human_msgs) / active_hours_count, 1) if active_hours_count else 0.0,
                "median_prompt_chars": int(round(statistics.median(prompt_lens))) if prompt_lens else 0,
                "top_level_threads_touched": len({x[1] for x in human_msgs} | {r["thread_id"] for r in runs_in_window if not r["is_subagent"]}),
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
            },
        }
    finally:
        conn.close()


def _find_buckets(buckets: dict, prefixes: tuple[str, ...]) -> list[str]:
    return sorted(bid for bid in buckets.keys() if any(bid.startswith(p) for p in prefixes))


def _state_at(intervals: list[tuple[float, float, dict]], t: float) -> dict | None:
    # Intervals are small enough for binary search; sort first before calling.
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
    web_ivs = load_intervals(web_ids)
    sess_ivs = load_intervals(sess_ids)
    media_ivs = load_intervals(media_ids)
    pomo_ivs = load_intervals(pomo_ids)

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

    # Build atomic timeline by sweeping all change boundaries across window/afk/web/session/media.
    cuts_set: set[float] = set()
    for group in (win_ivs, afk_ivs, web_ivs, sess_ivs, media_ivs):
        for s, e, _ in group:
            cuts_set.add(s)
            cuts_set.add(e)
    cuts = sorted(cuts_set)

    # Deduplicate overlapping intervals per stream (keep latest started) so binary search is exact.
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
    sess_n = normalize_stream(sess_ivs)
    media_n = normalize_stream(media_ivs)

    segments: list[dict] = []
    afk_sec = 0.0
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

        win = _state_at(win_n, mid)
        web = _state_at(web_n, mid)

        if is_afk:
            if media_status == "call":
                call_sec += dur
                segments.append({
                    "s": s, "e": e, "dur": dur,
                    "app": str(media.get("mic_apps") or "call"),
                    "title": "Active voice/video call",
                    "domain": "", "url": "",
                    "category": "calls",
                    "state": "call",
                })
            elif media_status == "media":
                media_only_sec += dur
                title = str(media.get("media_title") or media.get("audio_apps") or "Media playback")
                app = str(media.get("media_player") or media.get("audio_apps") or "media")
                dom, clean_url = sanitize_url(web.get("url") if web else "", keep_raw_urls)
                cat = classify_event(app, title, dom, cat_cfg)
                if cat == "other":
                    cat = "media"
                segments.append({
                    "s": s, "e": e, "dur": dur,
                    "app": app, "title": title,
                    "domain": dom, "url": clean_url,
                    "category": cat,
                    "state": "media",
                })
            else:
                afk_sec += dur
            continue

        if win is None and web is None:
            continue

        app = str((win or {}).get("app") or "unknown")
        title = str((win or {}).get("title") or "")
        dom = ""
        clean_url = ""
        is_browser = any(h in app.lower() for h in BROWSER_APP_HINTS)
        if web is not None and (is_browser or win is None):
            dom, clean_url = sanitize_url(str(web.get("url") or ""), keep_raw_urls)
            if web.get("title"):
                title = str(web.get("title"))

        if media_status == "call":
            cat = "calls"
            call_sec += dur
        else:
            cat = classify_event(app, title, dom, cat_cfg)

        segments.append({
            "s": s, "e": e, "dur": dur,
            "app": app,
            "title": title[:160],
            "domain": dom,
            "url": clean_url[:220],
            "category": cat,
            "state": "active",
        })

    # Merge adjacent identical segments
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
        },
        "segments": merged,
        "afk_sec": afk_sec,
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
    drift_cats = set(cat_cfg["drift_categories"])

    active_sec = sum(s["dur"] for s in segs)
    by_cat: dict[str, float] = defaultdict(float)
    by_app: dict[str, float] = defaultdict(float)
    by_domain: dict[str, float] = defaultdict(float)
    hourly_prod: dict[str, float] = defaultdict(float)
    tz = local_tz()

    for s in segs:
        by_cat[s["category"]] += s["dur"]
        by_app[s["app"]] += s["dur"]
        if s["domain"]:
            by_domain[s["domain"]] += s["dur"]
        if s["category"] in productive_cats:
            hk = datetime.fromtimestamp(s["s"], tz=timezone.utc).astimezone(tz).strftime("%Y-%m-%d %H:00")
            hourly_prod[hk] += s["dur"]

    # Context switches (ignore <3s alt-tab blips)
    significant = [s for s in segs if s["dur"] >= 3.0]
    switch_times: list[float] = []
    for i in range(1, len(significant)):
        prev, cur = significant[i - 1], significant[i]
        if cur["s"] - prev["e"] > 60.0:
            continue
        key_p = (prev["app"].lower(), prev["domain"].lower())
        key_c = (cur["app"].lower(), cur["domain"].lower())
        if key_p != key_c:
            switch_times.append(cur["s"])

    switches_per_hr = (len(switch_times) / (active_sec / 3600.0)) if active_sec >= 60 else 0.0

    # Ping-pong bursts: >=12 switches in any 10-minute rolling window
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

    # Focus streaks (productive intervals merged across <=25s brief glances)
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

    # Startup lag: first active segment to first >=10m productive block
    startup_lag_min = None
    if segs:
        first_active = segs[0]["s"]
        first_focus = next((iv[0] for iv in focus_streaks if (iv[1] - iv[0]) >= 10 * 60), None)
        if first_focus is not None:
            startup_lag_min = round(max(0.0, first_focus - first_active) / 60.0, 1)

    # Drift episodes (contiguous drift/gaming intervals >= threshold, merging <=60s gaps)
    drift_segs = [s for s in segs if s["category"] in drift_cats]
    drift_merged = merge_intervals([(s["s"], s["e"]) for s in drift_segs], max_gap=60.0)
    drift_episodes: list[dict] = []
    for ds, de in drift_merged:
        dur = de - ds
        if dur < drift_min_minutes * 60.0:
            continue
        # Top destination inside episode
        dest_counts: Counter[str] = Counter()
        for s in drift_segs:
            if s["e"] > ds and s["s"] < de:
                label = s["domain"] or s["app"]
                dest_counts[label] += s["dur"]
        # What immediately preceded this drift episode?
        preceding = None
        for s in reversed(segs):
            if s["e"] <= ds + 1.0 and s["category"] not in drift_cats and s["dur"] >= 5.0:
                preceding = {
                    "app": s["app"],
                    "domain": s["domain"],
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
            "drift_minutes": round(sum(by_cat.get(c, 0.0) for c in drift_cats) / 60.0, 1),
            "call_minutes": round(desktop["call_sec"] / 60.0, 1),
            "afk_minutes": round(desktop["afk_sec"] / 60.0, 1),
            "locked_sleep_minutes": round(desktop["locked_sleep_sec"] / 60.0, 1),
        },
        "by_category": fmt_breakdown(by_cat, limit=15),
        "top_apps": fmt_breakdown(by_app, limit=10),
        "top_domains": fmt_breakdown(by_domain, limit=10),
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

    # 1. Screen time by category while >=1 T3 agent was running
    while_agent_by_cat: dict[str, float] = defaultdict(float)
    for s in segs:
        ov = interval_overlap_total([(s["s"], s["e"])], agent_ivs)
        if ov > 0:
            while_agent_by_cat[s["category"]] += ov
    total_while_agent = sum(while_agent_by_cat.values())
    wall_agent = sum(e - s for s, e in agent_ivs)

    # 2. Where were you when top-level T3 runs completed, and how long to return to T3?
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
        dest = seg_at["domain"] or seg_at["app"]
        at_completion_dests[dest] += 1
        if "t3code" in seg_at["app"].lower():
            return_to_t3_sec.append(0.0)
        else:
            next_t3 = next((s["s"] for s in segs if s["s"] >= ct and "t3code" in s["app"].lower()), None)
            if next_t3 is not None and (next_t3 - ct) <= 2 * 3600:
                return_to_t3_sec.append(next_t3 - ct)

    # 3. Pomodoro alignment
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


def strip_internal(obj: dict) -> dict:
    return {k: v for k, v in obj.items() if k != "_internal"}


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
            f"- **Active:** {t['active_minutes']}m (Productive: **{t['productive_minutes']}m**, Drift: **{t['drift_minutes']}m**, Calls: {t['call_minutes']}m) | AFK: {t['afk_minutes']}m | Locked/Sleep: {t['locked_sleep_minutes']}m",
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
        if d["drift_episodes"]:
            lines.append("")
            lines.append("### Drift Episodes")
            for ep in d["drift_episodes"][:6]:
                trig = ""
                if ep["preceded_by"]:
                    pb = ep["preceded_by"]
                    trig = f" | after `{pb['domain'] or pb['app']}` ({pb['category']})"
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
        lines += [f"## Desktop & Attention", f"- {d.get('error', 'No ActivityWatch data yet')}", ""]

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

    payload = {
        "aw_server": {"reachable": info is not None, "url": f"http://{args.host}:{args.port}", "info": info},
        "aw_buckets": sorted(buckets.keys()),
        "t3code_db": {"path": str(DEFAULT_T3_DB), "available": t3_ok, "total_runs": t3_runs, "latest_run": t3_latest},
        "categories_file": {"path": str(DEFAULT_CATEGORIES), "exists": DEFAULT_CATEGORIES.exists()},
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"aw-server ({payload['aw_server']['url']}): {'OK' if info else 'UNREACHABLE'}")
        print(f"aw buckets ({len(payload['aw_buckets'])}): {', '.join(payload['aw_buckets']) or '(none yet)'}")
        print(f"t3code DB ({DEFAULT_T3_DB}): {'OK' if t3_ok else 'MISSING'} ({t3_runs} runs, latest {t3_latest})")
        print(f"categories ({DEFAULT_CATEGORIES}): {'OK' if DEFAULT_CATEGORIES.exists() else 'default fallback'}")
    return 0


def cmd_summary(args) -> int:
    start, end, label = resolve_window(args.today, args.yesterday, args.days, args.hours, args.since, args.until)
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
    start, end, label = resolve_window(args.today, args.yesterday, args.days, args.hours, args.since, args.until)
    t3 = strip_internal(compute_t3_metrics(start, end, project_filter=args.project))
    t3["window"] = label
    if args.json:
        print(json.dumps(t3, indent=2))
    else:
        print(render_t3_markdown(t3, label))
    return 0


def cmd_correlate(args) -> int:
    start, end, label = resolve_window(args.today, args.yesterday, args.days, args.hours, args.since, args.until)
    cat_cfg = load_categories()
    aw = AWReader(args.host, args.port)
    t3 = compute_t3_metrics(start, end, project_filter=args.project)
    desktop_raw = build_desktop_segments(aw, start, end, cat_cfg, keep_raw_urls=args.raw_urls)
    corr = compute_correlation(desktop_raw, t3, cat_cfg)
    corr["window"] = label
    print(json.dumps(corr, indent=2))
    return 0


def cmd_timeline(args) -> int:
    start, end, label = resolve_window(args.today, args.yesterday, args.days, args.hours, args.since, args.until)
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
            "title": s["title"][:90],
        })
    if args.json:
        print(json.dumps({"window": label, "blocks": rows, "markers": desktop_raw["markers"]}, indent=2))
    else:
        print(f"## Timeline ({label})")
        for r in rows:
            where = f"{r['app']} ({r['domain']})" if r["domain"] else r["app"]
            print(f"- {r['start']}-{r['end']} ({r['minutes']}m) [{r['category']}] {where}: {r['title']}")
    return 0


def cmd_drift(args) -> int:
    start, end, label = resolve_window(args.today, args.yesterday, args.days, args.hours, args.since, args.until)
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
            trig = f" (after {pb['domain'] or pb['app']} [{pb['category']}])" if pb else ""
            t3_tag = " [T3 agent running]" if ep["t3_agent_running_at_start"] else ""
            print(f"- {ep['start']}-{ep['end']} ({ep['minutes']}m): {', '.join(ep['top_destinations'])}{trig}{t3_tag}")
    return 0


def cmd_mark(args) -> int:
    aw = AWReader(args.host, args.port)
    note = " ".join(args.note).strip()
    res = aw.add_marker(args.tag, note)
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(f"Logged marker `{res['tag']}` at {res['timestamp']}" + (f": {res['note']}" if res["note"] else ""))
    return 0


def cmd_sql(args) -> int:
    q = args.query.strip()
    if not re.match(r"^(select|with|pragma|explain)\b", q, re.IGNORECASE):
        print("Refused: read-only queries only (SELECT / WITH / PRAGMA / EXPLAIN).", file=sys.stderr)
        return 2
    db_path = DEFAULT_T3_DB if args.db == "t3" else DEFAULT_AW_DB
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
    p.add_argument("--today", action="store_true", help="Today (local midnight to now)")
    p.add_argument("--yesterday", action="store_true", help="Yesterday (full local day)")
    p.add_argument("--days", type=int, default=None, help="Last N calendar days including today")
    p.add_argument("--hours", type=float, default=None, help="Last H hours")
    p.add_argument("--since", default=None, help="Start date/ISO timestamp")
    p.add_argument("--until", default=None, help="End date/ISO timestamp")
    p.add_argument("--raw-urls", action="store_true", help="Keep URL query strings locally")
    p.add_argument("--json", action="store_true", help="Output JSON")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="telem", description="Personal ADHD telemetry & T3 Code productivity CLI")
    p.add_argument("--host", default=DEFAULT_AW_HOST)
    p.add_argument("--port", type=int, default=DEFAULT_AW_PORT)
    sub = p.add_subparsers(dest="cmd", required=True)

    s_status = sub.add_parser("status", help="Check aw-server, buckets, and T3 Code DB health")
    s_status.add_argument("--json", action="store_true")
    s_status.set_defaults(func=cmd_status)

    s_sum = sub.add_parser("summary", help="Unified Desktop + Browser + T3 Code ADHD summary")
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

    s_dr = sub.add_parser("drift", help="Drift episodes, preceding triggers, and switch bursts")
    add_window_flags(s_dr)
    s_dr.add_argument("--min-minutes", type=float, default=5.0)
    s_dr.set_defaults(func=cmd_drift)

    s_mk = sub.add_parser("mark", help="Log a quick personal marker (e.g. meds, stuck, walk)")
    s_mk.add_argument("tag")
    s_mk.add_argument("note", nargs="*")
    s_mk.add_argument("--json", action="store_true")
    s_mk.set_defaults(func=cmd_mark)

    s_sql = sub.add_parser("sql", help="Run a read-only SQLite query against T3 Code or ActivityWatch DB")
    s_sql.add_argument("query")
    s_sql.add_argument("--db", choices=["t3", "aw"], default="t3")
    s_sql.add_argument("--limit", type=int, default=200)
    s_sql.set_defaults(func=cmd_sql)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
