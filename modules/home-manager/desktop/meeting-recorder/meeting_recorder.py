#!/usr/bin/env python3
"""Bot-free PipeWire meeting recorder, Deepgram Nova-3 transcriber, and Comms Hub sync.

Records dual-channel stereo audio via PipeWire/PulseAudio:
  - Channel 0 (left): local microphone (Ben)
  - Channel 1 (right): default sink monitor (remote meeting participants)

Auto-triggers when a meeting app (Zoom, Google Meet, Teams, Slack Huddle, etc.)
or active calendar call is detected alongside microphone capture, matches
calendar attendees from Ben's Comms Hub, transcribes via Deepgram Nova-3
multichannel + diarization, generates Granola-style Markdown notes, and syncs
summaries and action items to Comms Hub.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo


PT_TZ = ZoneInfo("America/Los_Angeles")
STATE_DIR = Path(os.environ.get("MEETING_REC_STATE_DIR", str(Path.home() / ".local/state/meeting-recorder")))
CONFIG_DIR = Path(os.environ.get("MEETING_REC_CONFIG_DIR", str(Path.home() / ".config/meeting-recorder")))
MEETINGS_DIR = Path(os.environ.get("MEETING_REC_DIR", str(Path.home() / "Meetings")))
COMMS_HUB_DIR = Path(os.environ.get("MEETING_REC_COMMS_DIR", str(Path.home() / ".config/comms-hub")))
AW_HOST = os.environ.get("TELEM_AW_HOST", "127.0.0.1")
AW_PORT = int(os.environ.get("TELEM_AW_PORT", "5600"))
BOARD_PORT = int(os.environ.get("MEETING_REC_BOARD_PORT", "5609"))
BOARD_HTML_PATH = Path(os.environ.get("MEETING_REC_BOARD_HTML", str(Path(__file__).with_name("board.html"))))

STATE_FILE = STATE_DIR / "state.json"
CONTROL_FILE = STATE_DIR / "control.json"
DEEPGRAM_KEY_FILE = CONFIG_DIR / "deepgram.key"

OWN_EMAILS = {
    "ben@graphide.com",
    "ben@graphide.dev",
    "benmac@graphide.com",
}

IGNORE_CAPTURE_APPS = {
    "meeting-recorder",
    "cava",
    "easyeffects",
    "pavucontrol",
    "pw-top",
    "pipewire",
}

# Patterns matching meeting windows in Hyprland clients or browser tabs.
MEETING_WINDOW_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("zoom", re.compile(r"\b(zoom meeting|zoom workplace|zoom cloud meetings)\b", re.I)),
    ("google_meet", re.compile(r"(^meet\s*[-–—]\s*[a-z]{3}-[a-z]{4}-[a-z]{3}|meet\.google\.com)", re.I)),
    ("teams", re.compile(r"\b(microsoft teams|teams\.microsoft\.com)\b", re.I)),
    ("slack_huddle", re.compile(r"\bhuddle\b.*\bslack\b|\bslack\b.*\bhuddle\b", re.I)),
    ("whereby", re.compile(r"\bwhereby\b", re.I)),
    ("cal_video", re.compile(r"\bcal\.com/video\b|\bcal video\b", re.I)),
    ("gather", re.compile(r"\bgather\.town\b", re.I)),
]

MEETING_URL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("google_meet", re.compile(r"https?://meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3}", re.I)),
    ("zoom", re.compile(r"https?://([a-z0-9-]+\.)?zoom\.us/(j|wc|s)/", re.I)),
    ("teams", re.compile(r"https?://teams\.(microsoft|live)\.com/", re.I)),
    ("cal_video", re.compile(r"https?://app\.cal\.com/video/", re.I)),
    ("whereby", re.compile(r"https?://([a-z0-9-]+\.)?whereby\.com/", re.I)),
]

MEETING_AUDIO_APPS: list[tuple[str, re.Pattern[str]]] = [
    ("zoom", re.compile(r"zoom", re.I)),
    ("slack_huddle", re.compile(r"slack", re.I)),
    ("discord", re.compile(r"discord|vesktop|webcord", re.I)),
    ("signal", re.compile(r"signal|ringrtc", re.I)),
]

BASE_KEYTERMS = ["Graphide", "XiaServer", "NixOS", "Hyprland", "PipeWire", "Comms Hub"]

NOTES_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "title": {"type": "string"},
        "call_type": {"type": "string", "enum": ["sales", "customer", "investor", "internal", "other"]},
        "company_name": {"type": "string"},
        "summary": {"type": "string"},
        "key_points": {"type": "array", "items": {"type": "string"}},
        "decisions": {"type": "array", "items": {"type": "string"}},
        "speaker_map": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "label": {"type": "string"},
                    "name": {"type": "string"},
                },
                "required": ["label", "name"],
            },
        },
        "action_items": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "owner": {"type": "string"},
                    "task": {"type": "string"},
                    "due": {"type": "string"},
                    "priority": {"type": "string", "enum": ["p1", "p2", "p3"]},
                },
                "required": ["owner", "task", "due", "priority"],
            },
        },
        "follow_ups": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "title",
        "call_type",
        "company_name",
        "summary",
        "key_points",
        "decisions",
        "speaker_map",
        "action_items",
        "follow_ups",
    ],
}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def pt_now() -> datetime:
    return datetime.now(PT_TZ)


def iso_utc(dt: datetime | None = None) -> str:
    return (dt or utc_now()).isoformat().replace("+00:00", "Z")


def fmt_pt(dt: datetime | None = None) -> str:
    d = (dt or utc_now()).astimezone(PT_TZ)
    return d.strftime("%Y-%m-%d %I:%M %p PT").replace(" 0", " ")


def fmt_mmss(seconds: float) -> str:
    total = max(0, int(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h:d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def slugify(text: str, max_len: int = 48) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", text.strip().lower()).strip("-")
    return (s[:max_len].strip("-")) or "meeting"


def notify(title: str, body: str, urgency: str = "normal") -> None:
    bin_path = os.environ.get("MEETING_REC_NOTIFY_SEND") or shutil.which("notify-send")
    if not bin_path:
        return
    try:
        subprocess.run(
            [bin_path, "-a", "meeting-recorder", "-u", urgency, title, body],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
        )
    except Exception:
        pass


def write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def get_deepgram_key() -> str | None:
    env_key = (os.environ.get("DEEPGRAM_API_KEY") or "").strip()
    if env_key:
        return env_key
    if DEEPGRAM_KEY_FILE.exists():
        val = DEEPGRAM_KEY_FILE.read_text(encoding="utf-8").strip()
        if val:
            return val
    return None


def comms_hub_creds() -> tuple[str, str] | None:
    url_file = COMMS_HUB_DIR / "url"
    tok_file = COMMS_HUB_DIR / "ben.token"
    if not url_file.exists() or not tok_file.exists():
        return None
    url = url_file.read_text(encoding="utf-8").strip().rstrip("/")
    tok = tok_file.read_text(encoding="utf-8").strip()
    if not url or not tok:
        return None
    return url, tok


def comms_hub_request(
    method: str,
    path: str,
    body: dict | None = None,
    timeout: float = 8.0,
) -> dict | list | None:
    creds = comms_hub_creds()
    if not creds:
        return None
    base_url, token = creds
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return json.loads(raw.decode("utf-8")) if raw else {}
    except Exception as exc:
        print(f"[meeting-rec] comms-hub {method} {path} failed: {exc}", file=sys.stderr)
        return None


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except Exception:
        return None


class CalendarCache:
    def __init__(self, ttl_seconds: float = 300.0):
        self.ttl = ttl_seconds
        self.fetched_at = 0.0
        self.events: list[dict] = []

    def get_events(self, force: bool = False) -> list[dict]:
        now = time.monotonic()
        if not force and self.events and (now - self.fetched_at) < self.ttl:
            return self.events
        res = comms_hub_request("GET", "/api/v1/agent/calendar?days=2", timeout=5.0)
        if isinstance(res, dict) and isinstance(res.get("events"), list):
            self.events = [ev for ev in res["events"] if isinstance(ev, dict)]
            self.fetched_at = now
        return self.events

    def match_current(self, at: datetime | None = None, window_minutes: int = 15) -> dict | None:
        now = at or utc_now()
        pad = timedelta(minutes=window_minutes)
        candidates: list[tuple[int, float, dict]] = []
        for ev in self.get_events():
            if str(ev.get("status") or "").lower() == "cancelled":
                continue
            start = _parse_iso(ev.get("startAt"))
            end = _parse_iso(ev.get("endAt"))
            if not start:
                continue
            if not end or end <= start:
                end = start + timedelta(hours=1)
            # Skip all-day or multi-day events (> 6h) when auto-matching calls.
            if (end - start) > timedelta(hours=6):
                continue
            if (start - pad) <= now <= (end + pad):
                attendees = normalize_attendees(ev.get("attendees") or [])
                score = 0
                if start <= now <= end:
                    score += 10
                if attendees:
                    score += 5
                loc = str(ev.get("location") or "")
                if any(k in loc.lower() for k in ("meet.google.com", "zoom.us", "teams.microsoft.com", "cal.com")):
                    score += 4
                dist = abs((now - start).total_seconds())
                candidates.append((score, -dist, ev))
        if not candidates:
            return None
        candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return candidates[0][2]


def normalize_attendees(raw: list) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, dict):
            val = str(item.get("name") or item.get("email") or "").strip()
        else:
            val = str(item or "").strip()
        if not val:
            continue
        low = val.lower()
        if low in OWN_EMAILS or low in seen:
            continue
        seen.add(low)
        out.append(val)
    return out


def attendee_display_name(raw: str) -> str:
    s = raw.strip()
    if "@" in s and " " not in s:
        local = s.split("@", 1)[0]
        parts = [p for p in re.split(r"[._-]+", local) if p]
        if parts:
            return " ".join(p.capitalize() for p in parts[:3])
    return s


def _parse_pactl_blocks(raw: str) -> list[dict[str, str]]:
    blocks: list[dict[str, str]] = []
    cur: dict[str, str] = {}
    for line in raw.splitlines():
        if re.match(r"^(Source Output|Sink Input) #\d+", line):
            if cur:
                blocks.append(cur)
            cur = {}
            continue
        s = line.strip()
        if s.startswith("Corked:"):
            cur["corked"] = s.split(":", 1)[1].strip().lower()
        elif s.startswith("application.name ="):
            cur["app"] = s.split("=", 1)[1].strip().strip('"')
        elif s.startswith("media.name ="):
            cur["media"] = s.split("=", 1)[1].strip().strip('"')
        elif s.startswith("application.process.binary ="):
            cur["binary"] = s.split("=", 1)[1].strip().strip('"')
    if cur:
        blocks.append(cur)
    return blocks


def read_pactl_streams(pactl_bin: str) -> tuple[set[str], set[str]]:
    mic_apps: set[str] = set()
    sink_apps: set[str] = set()
    if not pactl_bin:
        return mic_apps, sink_apps
    try:
        out = subprocess.check_output(
            [pactl_bin, "list", "source-outputs"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
        )
        for b in _parse_pactl_blocks(out):
            if b.get("corked") == "yes":
                continue
            name = (b.get("app") or b.get("binary") or "").strip()
            media = (b.get("media") or "").strip().lower()
            if not name or name.lower() in IGNORE_CAPTURE_APPS:
                continue
            if "peak detect" in media or "meeting-recorder" in media:
                continue
            mic_apps.add(name)
    except Exception:
        pass
    try:
        out = subprocess.check_output(
            [pactl_bin, "list", "sink-inputs"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
        )
        for b in _parse_pactl_blocks(out):
            if b.get("corked") == "yes":
                continue
            name = (b.get("app") or b.get("binary") or "").strip()
            if name and name.lower() not in IGNORE_CAPTURE_APPS:
                sink_apps.add(name)
    except Exception:
        pass
    return mic_apps, sink_apps


def read_hyprland_clients(hyprctl_bin: str) -> list[dict]:
    if not hyprctl_bin:
        return []
    try:
        out = subprocess.check_output(
            [hyprctl_bin, "clients", "-j"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
        )
        parsed = json.loads(out)
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []


def read_recent_aw_web_urls(lookback_seconds: int = 90) -> list[tuple[str, str]]:
    """Query local ActivityWatch aw-watcher-web buckets for recent meeting URLs."""
    base = f"http://{AW_HOST}:{AW_PORT}/api/0"
    try:
        with urllib.request.urlopen(f"{base}/buckets/", timeout=1.5) as resp:
            buckets = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return []
    if not isinstance(buckets, dict):
        return []
    web_ids = [bid for bid in buckets if bid.startswith("aw-watcher-web")]
    if not web_ids:
        return []
    now = utc_now()
    start = now - timedelta(seconds=lookback_seconds)
    results: list[tuple[str, str]] = []
    qs = urllib.parse.urlencode({"start": iso_utc(start), "end": iso_utc(now), "limit": 20})
    for bid in web_ids:
        try:
            url = f"{base}/buckets/{urllib.parse.quote(bid, safe='')}/events?{qs}"
            with urllib.request.urlopen(url, timeout=1.5) as resp:
                events = json.loads(resp.read().decode("utf-8"))
            if isinstance(events, list):
                for ev in events:
                    data = ev.get("data") if isinstance(ev, dict) else None
                    if isinstance(data, dict):
                        u = str(data.get("url") or "").strip()
                        t = str(data.get("title") or "").strip()
                        if u:
                            results.append((u, t))
        except Exception:
            continue
    return results


def detect_meeting_signal(
    pactl_bin: str,
    hyprctl_bin: str,
    cal_cache: CalendarCache,
) -> dict | None:
    """Return meeting signal metadata if a live call is detected, else None."""
    mic_apps, sink_apps = read_pactl_streams(pactl_bin)
    if not mic_apps:
        return None

    # 1. Check dedicated call apps holding the microphone.
    for app in sorted(mic_apps):
        for platform, pat in MEETING_AUDIO_APPS:
            if pat.search(app):
                return {
                    "platform": platform,
                    "source": f"audio:{app}",
                    "window_title": "",
                    "url": "",
                    "mic_apps": sorted(mic_apps),
                    "sink_apps": sorted(sink_apps),
                }

    # 2. Check all open Hyprland windows (even when unfocused / screen-sharing).
    clients = read_hyprland_clients(hyprctl_bin)
    for cl in clients:
        cls = str(cl.get("class") or "")
        title = str(cl.get("title") or "")
        combined = f"{cls} {title}"
        for platform, pat in MEETING_WINDOW_PATTERNS:
            if pat.search(combined):
                return {
                    "platform": platform,
                    "source": f"window:{cls}",
                    "window_title": title[:160],
                    "url": "",
                    "mic_apps": sorted(mic_apps),
                    "sink_apps": sorted(sink_apps),
                }

    # 3. Check recent ActivityWatch browser URLs (catches background Google Meet tabs).
    for url, title in read_recent_aw_web_urls(lookback_seconds=120):
        for platform, pat in MEETING_URL_PATTERNS:
            if pat.search(url):
                return {
                    "platform": platform,
                    "source": "aw-web",
                    "window_title": title[:160],
                    "url": url[:240],
                    "mic_apps": sorted(mic_apps),
                    "sink_apps": sorted(sink_apps),
                }

    # 4. Fallback: active calendar event with other attendees while mic + sink are both active.
    if sink_apps:
        cal_ev = cal_cache.match_current(window_minutes=10)
        if cal_ev and normalize_attendees(cal_ev.get("attendees") or []):
            return {
                "platform": "calendar_call",
                "source": "calendar+audio",
                "window_title": str(cal_ev.get("title") or "")[:160],
                "url": str(cal_ev.get("location") or "")[:240],
                "mic_apps": sorted(mic_apps),
                "sink_apps": sorted(sink_apps),
            }

    return None


def resolve_audio_devices(pactl_bin: str) -> tuple[str, str]:
    src = "@DEFAULT_SOURCE@"
    sink_mon = "@DEFAULT_SINK@.monitor"
    if not pactl_bin:
        return src, sink_mon
    try:
        s = subprocess.check_output([pactl_bin, "get-default-source"], text=True, stderr=subprocess.DEVNULL, timeout=2.0).strip()
        if s:
            src = s
    except Exception:
        pass
    try:
        k = subprocess.check_output([pactl_bin, "get-default-sink"], text=True, stderr=subprocess.DEVNULL, timeout=2.0).strip()
        if k:
            sink_mon = f"{k}.monitor"
    except Exception:
        pass
    return src, sink_mon


def _deepgram_url(keyterms: list[str]) -> str:
    params: list[tuple[str, str]] = [
        ("model", "nova-3"),
        ("smart_format", "true"),
        ("punctuate", "true"),
        ("paragraphs", "true"),
        ("utterances", "true"),
        ("diarize", "true"),
        ("multichannel", "true"),
        ("language", "en"),
    ]
    seen: set[str] = set()
    for term in keyterms:
        clean = term.strip()
        if not clean or clean.lower() in seen:
            continue
        seen.add(clean.lower())
        params.append(("keyterm", clean))
        if len(seen) >= 25:
            break
    return "https://api.deepgram.com/v1/listen?" + urllib.parse.urlencode(params)


def transcribe_deepgram(audio_path: Path, meta: dict) -> dict:
    api_key = get_deepgram_key()
    if not api_key:
        raise RuntimeError(
            f"Deepgram API key missing. Run `meeting-rec set-key` or write it to {DEEPGRAM_KEY_FILE}"
        )

    attendees = meta.get("attendees") or []
    keyterms = list(BASE_KEYTERMS)
    for att in attendees:
        name = attendee_display_name(str(att))
        if name:
            keyterms.append(name)

    url = _deepgram_url(keyterms)
    audio_bytes = audio_path.read_bytes()
    if len(audio_bytes) < 512:
        raise RuntimeError(f"Audio file too small ({len(audio_bytes)} bytes): {audio_path}")

    req = urllib.request.Request(
        url,
        data=audio_bytes,
        headers={
            "Authorization": f"Token {api_key}",
            "Content-Type": "audio/ogg",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=300.0) as resp:
        raw = resp.read()
    return json.loads(raw.decode("utf-8"))


def format_transcript(dg_resp: dict, meta: dict) -> tuple[str, list[dict]]:
    """Build speaker-labeled utterances from Deepgram multichannel + diarized JSON."""
    results = dg_resp.get("results") or {}
    utterances = results.get("utterances") or []
    attendees = [attendee_display_name(str(a)) for a in (meta.get("attendees") or [])]
    single_remote_name = attendees[0] if len(attendees) == 1 else None

    entries: list[dict] = []
    if utterances:
        for utt in utterances:
            text = str(utt.get("transcript") or "").strip()
            if not text:
                continue
            ch = int(utt.get("channel", 0))
            spk_id = utt.get("speaker")
            if ch == 0:
                speaker = "Ben"
            elif single_remote_name:
                speaker = single_remote_name
            elif spk_id is not None:
                speaker = f"Speaker {spk_id}"
            else:
                speaker = "Remote"
            entries.append(
                {
                    "start": float(utt.get("start") or 0.0),
                    "end": float(utt.get("end") or 0.0),
                    "channel": ch,
                    "speaker": speaker,
                    "text": text,
                }
            )
    else:
        channels = results.get("channels") or []
        for idx, ch_obj in enumerate(channels):
            alts = ch_obj.get("alternatives") or []
            if not alts:
                continue
            text = str(alts[0].get("transcript") or "").strip()
            if not text:
                continue
            speaker = "Ben" if idx == 0 else (single_remote_name or "Remote")
            entries.append({"start": 0.0, "end": 0.0, "channel": idx, "speaker": speaker, "text": text})

    entries.sort(key=lambda e: e["start"])

    # Merge consecutive turns by the same speaker within 2 seconds.
    merged: list[dict] = []
    for ent in entries:
        if merged and merged[-1]["speaker"] == ent["speaker"] and (ent["start"] - merged[-1]["end"]) <= 2.5:
            merged[-1]["text"] = (merged[-1]["text"] + " " + ent["text"]).strip()
            merged[-1]["end"] = max(merged[-1]["end"], ent["end"])
        else:
            merged.append(dict(ent))

    lines = [
        f"# Transcript: {meta.get('title') or 'Meeting'}",
        "",
        f"- **Started:** {meta.get('started_pt') or ''}",
        f"- **Duration:** {fmt_mmss(float(meta.get('duration_seconds') or 0))}",
        f"- **Platform:** {meta.get('platform') or 'manual'}",
    ]
    if meta.get("attendees"):
        lines.append(f"- **Attendees:** {', '.join(str(a) for a in meta['attendees'])}")
    lines.append("")
    lines.append("---")
    lines.append("")
    for ent in merged:
        lines.append(f"**[{fmt_mmss(ent['start'])}] {ent['speaker']}:** {ent['text']}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n", merged


def _strip_em_dashes(obj):
    if isinstance(obj, str):
        return obj.replace("\u2014", " - ").replace("\u2013", "-")
    if isinstance(obj, list):
        return [_strip_em_dashes(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _strip_em_dashes(v) for k, v in obj.items()}
    return obj


def _extract_json_object(raw: str) -> dict | None:
    s = raw.strip()
    if not s:
        return None
    try:
        parsed = json.loads(s)
        if isinstance(parsed, dict):
            # agy/claude --output-format json wraps response in {"result": "..."} or similar
            if "summary" in parsed and "action_items" in parsed:
                return parsed
            for key in ("result", "text", "content", "structured_output"):
                inner = parsed.get(key)
                if isinstance(inner, dict) and "summary" in inner:
                    return inner
                if isinstance(inner, str):
                    sub = _extract_json_object(inner)
                    if sub:
                        return sub
    except Exception:
        pass
    m = re.search(r"\{[\s\S]*\}", s)
    if m:
        try:
            parsed = json.loads(m.group(0))
            if isinstance(parsed, dict) and "summary" in parsed:
                return parsed
        except Exception:
            pass
    return None


def summarize_meeting(transcript_md: str, meta: dict, scratch_notes: str = "") -> tuple[dict | None, str]:
    """Generate Granola-style structured notes using agy (Gemini 4 Neon), claude, or codex."""
    attendees_str = ", ".join(str(a) for a in (meta.get("attendees") or [])) or "(unknown)"
    prompt_parts = [
        "You are Ben's meeting note-taker (Granola style). Write crisp, high-signal, factual meeting notes.",
        "Rules:",
        "- Never use em dashes anywhere (use commas, colons, or plain hyphens).",
        "- Only state facts supported by the transcript or Ben's scratch notes.",
        "- Infer real speaker names from the attendee list and dialogue when clear; leave uncertain speakers as-is.",
        "- Classify call_type as one of: sales (prospect/demo/discovery), customer (existing customer onboarding/support), investor (VC/angel/fundraising), internal (Graphide team), other.",
        "- Set company_name to the external company name discussed (or '' for internal/personal calls).",
        "- Keep action items concrete with clear owner ('Ben' or participant name), due date if mentioned (else ''), and priority (p1/p2/p3).",
        "- Return ONLY valid JSON matching the requested schema.",
        "",
        f"Meeting title: {meta.get('title') or 'Untitled Meeting'}",
        f"Date/Time: {meta.get('started_pt') or ''}",
        f"Platform: {meta.get('platform') or 'manual'}",
        f"Calendar attendees: {attendees_str}",
    ]
    if scratch_notes.strip():
        prompt_parts.extend(["", "Ben's live scratch notes:", scratch_notes.strip()[:4000]])
    prompt_parts.extend(["", "Transcript:", transcript_md[:80000]])
    prompt = "\n".join(prompt_parts)

    with tempfile.TemporaryDirectory(prefix="meeting-rec-llm-") as tmpdir:
        schema_path = Path(tmpdir) / "schema.json"
        schema_path.write_text(json.dumps(NOTES_SCHEMA, indent=2), encoding="utf-8")

        # 1. Preferred: Gemini 4 Neon via agy CLI.
        agy_bin = os.environ.get("MEETING_REC_AGY_BIN") or shutil.which("agy")
        if agy_bin:
            try:
                res = subprocess.run(
                    [
                        agy_bin,
                        "--print",
                        "--model",
                        "gemini-4-neon",
                        "--effort",
                        "low",
                        "--disable-slash-commands",
                        "--output-format",
                        "json",
                        "--json-schema",
                        str(schema_path),
                        prompt,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                if res.returncode == 0:
                    parsed = _extract_json_object(res.stdout)
                    if parsed:
                        return _strip_em_dashes(parsed), "agy:gemini-4-neon"
            except Exception:
                pass

        # 2. Fallback: claude CLI.
        claude_bin = os.environ.get("MEETING_REC_CLAUDE_BIN") or shutil.which("claude")
        if claude_bin:
            try:
                res = subprocess.run(
                    [
                        claude_bin,
                        "-p",
                        "--model",
                        "sonnet",
                        "--output-format",
                        "json",
                        "--json-schema",
                        json.dumps(NOTES_SCHEMA),
                        prompt,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                if res.returncode == 0:
                    parsed = _extract_json_object(res.stdout)
                    if parsed:
                        return _strip_em_dashes(parsed), "claude:sonnet"
            except Exception:
                pass

        # 3. Fallback: codex exec (same sanctioned CLI pattern as telemetry/triage.py).
        codex_bin = os.environ.get("MEETING_REC_CODEX_BIN") or shutil.which("codex")
        if codex_bin:
            out_path = Path(tmpdir) / "out.json"
            try:
                res = subprocess.run(
                    [
                        codex_bin,
                        "exec",
                        "--skip-git-repo-check",
                        "--sandbox",
                        "read-only",
                        "--output-schema",
                        str(schema_path),
                        "-o",
                        str(out_path),
                        prompt,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                if res.returncode == 0 and out_path.exists():
                    parsed = _extract_json_object(out_path.read_text(encoding="utf-8"))
                    if parsed:
                        return _strip_em_dashes(parsed), "codex"
            except Exception:
                pass

    return None, ""


def render_notes_markdown(meeting_dir: Path, meta: dict, notes: dict | None, model_used: str) -> str:
    title = (notes.get("title") if notes else None) or meta.get("title") or "Meeting"
    attendees = meta.get("attendees") or []
    lines = [
        "---",
        f"id: {meta.get('id') or meeting_dir.name}",
        f"title: {json.dumps(title)}",
        f"started_pt: {json.dumps(meta.get('started_pt') or '')}",
        f"started_utc: {json.dumps(meta.get('started_utc') or '')}",
        f"duration_seconds: {int(round(float(meta.get('duration_seconds') or 0)))}",
        f"platform: {json.dumps(meta.get('platform') or 'manual')}",
        f"attendees: {json.dumps(attendees)}",
        f"calendar_event_id: {json.dumps(meta.get('calendar_event_id') or '')}",
        f"model: {json.dumps(model_used)}",
        "---",
        "",
        f"# {title}",
        "",
        f"**When:** {meta.get('started_pt') or ''} ({fmt_mmss(float(meta.get('duration_seconds') or 0))})",
        f"**Platform:** {meta.get('platform') or 'manual'}",
    ]
    if attendees:
        lines.append(f"**Attendees:** {', '.join(str(a) for a in attendees)}")
    lines.append(f"**Transcript:** [transcript.md]({meeting_dir / 'transcript.md'})")
    lines.append("")

    if not notes:
        lines.extend(
            [
                "## Summary",
                "",
                "_AI summary unavailable. Run `meeting-rec summarize` on this folder to generate notes._",
                "",
            ]
        )
        return "\n".join(lines)

    lines.extend(["## Summary", "", notes.get("summary") or "", ""])

    key_points = notes.get("key_points") or []
    if key_points:
        lines.append("## Key Points")
        lines.append("")
        for kp in key_points:
            lines.append(f"- {kp}")
        lines.append("")

    decisions = notes.get("decisions") or []
    if decisions:
        lines.append("## Decisions")
        lines.append("")
        for dec in decisions:
            lines.append(f"- {dec}")
        lines.append("")

    action_items = notes.get("action_items") or []
    if action_items:
        lines.append("## Action Items")
        lines.append("")
        for ai in action_items:
            owner = ai.get("owner") or "Ben"
            task = ai.get("task") or ""
            due = f" (due: {ai['due']})" if ai.get("due") else ""
            prio = f" [{ai.get('priority', 'p2')}]"
            lines.append(f"- [ ] **{owner}:** {task}{due}{prio}")
        lines.append("")

    follow_ups = notes.get("follow_ups") or []
    if follow_ups:
        lines.append("## Follow-ups")
        lines.append("")
        for fu in follow_ups:
            lines.append(f"- {fu}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def sync_to_comms_hub(
    meeting_dir: Path,
    meta: dict,
    notes: dict | None,
    action_items_override: list[dict] | None = None,
) -> dict:
    """Push meeting summary task and Ben's action-item todos to Ben's Comms Hub."""
    result = {"task_id": meta.get("comms_hub_task_id"), "todo_ids": list(meta.get("comms_hub_todo_ids") or [])}
    if not comms_hub_creds():
        return result

    title = (notes.get("title") if notes else None) or meta.get("title") or meeting_dir.name
    attendees = meta.get("attendees") or []
    call_type = meta.get("call_type") or (notes.get("call_type") if notes else None) or "other"
    summary_lines = [
        f"When: {meta.get('started_pt') or ''} ({fmt_mmss(float(meta.get('duration_seconds') or 0))})",
        f"Platform: {meta.get('platform') or 'manual'} | Type: {call_type}",
    ]
    if attendees:
        summary_lines.append(f"Attendees: {', '.join(str(a) for a in attendees)}")
    if notes and notes.get("summary"):
        summary_lines.append("")
        summary_lines.append(str(notes["summary"]))
    if notes and notes.get("decisions"):
        summary_lines.append("")
        summary_lines.append("Decisions:")
        for d in notes["decisions"][:6]:
            summary_lines.append(f"- {d}")
    summary_lines.append("")
    summary_lines.append(f"Local notes: {meeting_dir / 'notes.md'}")

    if not result["task_id"]:
        task_payload = {
            "dedupeKey": f"meeting:{meta.get('id') or meeting_dir.name}",
            "title": f"Meeting notes: {title}"[:180],
            "summary": "\n".join(summary_lines)[:3500],
            "tags": ["meeting", "meeting-recorder", str(call_type), str(meta.get("platform") or "manual")],
            "priority": "p2",
            "sourceRef": {"kind": "agent", "agentName": "meeting-recorder"},
        }
        created = comms_hub_request("POST", "/api/v1/tasks", task_payload, timeout=10.0)
        if isinstance(created, dict):
            tid = created.get("id") or (created.get("task") or {}).get("id")
            if tid:
                result["task_id"] = str(tid)

    # Create todos for checked Ben action items (once per meeting).
    items_src = action_items_override if action_items_override is not None else ((notes or {}).get("action_items") or [])
    if items_src and not result["todo_ids"]:
        cal_id = meta.get("calendar_event_id") or None
        for ai in items_src:
            if ai.get("checked") is False:
                continue
            owner = str(ai.get("owner") or "Ben").strip()
            if action_items_override is None and owner and "ben" not in owner.lower() and owner.lower() not in ("me", "unassigned", ""):
                continue
            task_text = str(ai.get("task") or "").strip()
            if not task_text:
                continue
            todo_payload: dict = {
                "title": f"[{title}] {task_text}"[:220],
                "notes": f"From meeting '{title}' ({meta.get('started_pt') or ''}).\nNotes: {meeting_dir / 'notes.md'}",
                "source": "agent",
                "priority": ai.get("priority") if ai.get("priority") in ("p1", "p2", "p3") else "p2",
            }
            if cal_id:
                todo_payload["calendarEventId"] = cal_id
            created_todo = comms_hub_request("POST", "/api/v1/todos", todo_payload, timeout=8.0)
            if isinstance(created_todo, dict) and created_todo.get("id"):
                result["todo_ids"].append(str(created_todo["id"]))

    return result


def _run_yc_json(args: list[str], timeout: float = 45.0) -> dict:
    yc_bin = os.environ.get("MEETING_REC_YC_BIN") or shutil.which("yc")
    if not yc_bin:
        raise RuntimeError("`yc` CLI not found on PATH")
    res = subprocess.run([yc_bin, *args], capture_output=True, text=True, timeout=timeout)
    if res.returncode != 0:
        err = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
        raise RuntimeError(f"yc {' '.join(args[:2])} failed: {err[:280]}")
    raw = (res.stdout or "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {"result": parsed}
    except Exception:
        return {"raw": raw}


def yc_sales_feedback_upload(transcript_path: Path) -> str:
    data = _run_yc_json(["sales-feedback", "upload", str(transcript_path), "--json"], timeout=60.0)
    rid = data.get("id") or data.get("report_id") or (data.get("report") or {}).get("id")
    return str(rid or "queued")


def yc_pitch_feedback_upload(transcript_path: Path) -> str:
    data = _run_yc_json(["pitch-feedback", "upload", str(transcript_path), "--json"], timeout=60.0)
    rid = data.get("id") or data.get("report_id") or (data.get("report") or {}).get("id")
    return str(rid or "queued")


def yc_sales_crm_list(query: str = "") -> list[dict]:
    inp: dict = {"page_size": 100}
    if query:
        inp["query"] = query
    data = _run_yc_json(["tools", "run", "sales_crm.get", "--input", json.dumps(inp), "--json"], timeout=30.0)
    customers = data.get("customers") or (data.get("result") or {}).get("customers") or []
    return [c for c in customers if isinstance(c, dict)]


def yc_sales_crm_upsert_note(
    meeting_dir: Path,
    meta: dict,
    notes: dict,
    *,
    customer_id: int | None = None,
    customer_name: str = "",
    stage: str = "",
) -> dict:
    """Append dated call notes to an existing YC Sales CRM customer or create a new one."""
    name = customer_name.strip() or str(meta.get("company_name") or "").strip()
    if not customer_id and not name:
        raise RuntimeError("Customer name is required for YC Sales CRM sync")

    date_str = (meta.get("started_pt") or fmt_pt())[:10]
    title = meta.get("title") or meeting_dir.name
    note_lines = [f"[{date_str}] {title}"]
    if notes.get("summary"):
        note_lines.append(str(notes["summary"]).strip())
    for kp in (notes.get("key_points") or [])[:5]:
        note_lines.append(f"- {kp}")
    for dec in (notes.get("decisions") or [])[:4]:
        note_lines.append(f"Decision: {dec}")
    call_block = "\n".join(note_lines).strip()

    existing_row = None
    if customer_id:
        for c in yc_sales_crm_list(query=name):
            if c.get("id") == customer_id:
                existing_row = c
                break
    elif name:
        for c in yc_sales_crm_list(query=name):
            if str(c.get("customer_name") or "").strip().lower() == name.lower():
                existing_row = c
                customer_id = c.get("id")
                break

    if customer_id:
        prev_notes = str((existing_row or {}).get("notes") or "").strip()
        combined_notes = f"{prev_notes}\n\n{call_block}".strip() if prev_notes else call_block
        inp: dict = {"customer_id": int(customer_id), "notes": combined_notes}
        if stage:
            inp["relationship_status"] = stage
        res = _run_yc_json(["tools", "run", "sales_crm.update_customer", "--input", json.dumps(inp), "--json"], timeout=30.0)
        return {"action": "updated", "customer_id": int(customer_id), "response": res}

    inp_create: dict = {
        "customer_name": name[:255],
        "notes": call_block,
    }
    if stage:
        inp_create["relationship_status"] = stage
    pocs = []
    for att in (meta.get("attendees") or [])[:5]:
        s = str(att).strip()
        if "@" in s:
            pocs.append({"name": attendee_display_name(s), "email": s})
    if pocs:
        inp_create["buyer_pocs_attributes"] = pocs
    res = _run_yc_json(["tools", "run", "sales_crm.create_customer", "--input", json.dumps(inp_create), "--json"], timeout=30.0)
    cid = res.get("id") or (res.get("customer") or {}).get("id") or (res.get("result") or {}).get("id")
    return {"action": "created", "customer_id": cid, "response": res}


def _apply_board_edits(meeting_dir: Path, payload: dict) -> tuple[dict, dict]:
    meta_path = meeting_dir / "meeting.json"
    notes_json_path = meeting_dir / "notes.json"
    notes_md_path = meeting_dir / "notes.md"

    meta = read_json(meta_path) or {"id": meeting_dir.name}
    notes = read_json(notes_json_path) or {}

    if payload.get("title"):
        meta["title"] = str(payload["title"]).strip()
        notes["title"] = meta["title"]
    if payload.get("call_type"):
        meta["call_type"] = str(payload["call_type"]).strip()
        notes["call_type"] = meta["call_type"]
    yc_crm = payload.get("yc_crm") or {}
    if yc_crm.get("customer_name"):
        meta["company_name"] = str(yc_crm["customer_name"]).strip()
        notes["company_name"] = meta["company_name"]
    if "summary" in payload:
        notes["summary"] = str(payload["summary"] or "").strip()
    if isinstance(payload.get("key_points"), list):
        notes["key_points"] = [str(x).strip() for x in payload["key_points"] if str(x).strip()]
    if isinstance(payload.get("decisions"), list):
        notes["decisions"] = [str(x).strip() for x in payload["decisions"] if str(x).strip()]
    if isinstance(payload.get("action_items"), list):
        notes["action_items"] = payload["action_items"]

    notes = _strip_em_dashes(notes)
    write_json_atomic(notes_json_path, notes)
    notes_md_path.write_text(
        render_notes_markdown(meeting_dir, meta, notes, str(meta.get("summary_model") or "")),
        encoding="utf-8",
    )
    write_json_atomic(meta_path, meta)
    return meta, notes


def approve_and_route_meeting(meeting_dir: Path, payload: dict) -> dict:
    """Save user edits from the post-meeting board and dispatch to selected destinations."""
    meta, notes = _apply_board_edits(meeting_dir, payload)
    dests = payload.get("destinations") or {}
    sync_results = dict(meta.get("sync_results") or {})
    messages: list[str] = []
    errors: list[str] = []
    transcript_path = meeting_dir / "transcript.md"

    if dests.get("comms_hub"):
        try:
            ai_list = payload.get("action_items") if isinstance(payload.get("action_items"), list) else None
            res = sync_to_comms_hub(meeting_dir, meta, notes, action_items_override=ai_list)
            meta["comms_hub_task_id"] = res.get("task_id")
            meta["comms_hub_todo_ids"] = res.get("todo_ids") or []
            messages.append(f"Comms Hub: task={res.get('task_id') or 'ok'}, {len(meta['comms_hub_todo_ids'])} todos")
        except Exception as exc:
            errors.append(f"Comms Hub: {exc}")

    if dests.get("yc_sales_feedback") and not sync_results.get("yc_sales_feedback_id"):
        try:
            if not transcript_path.exists():
                raise RuntimeError("transcript.md missing")
            rid = yc_sales_feedback_upload(transcript_path)
            sync_results["yc_sales_feedback_id"] = rid
            messages.append(f"YC Sales Feedback: report #{rid}")
        except Exception as exc:
            errors.append(f"YC Sales Feedback: {exc}")

    if dests.get("yc_pitch_feedback") and not sync_results.get("yc_pitch_feedback_id"):
        try:
            if not transcript_path.exists():
                raise RuntimeError("transcript.md missing")
            rid = yc_pitch_feedback_upload(transcript_path)
            sync_results["yc_pitch_feedback_id"] = rid
            messages.append(f"YC Pitch Feedback: report #{rid}")
        except Exception as exc:
            errors.append(f"YC Pitch Feedback: {exc}")

    if dests.get("yc_sales_crm"):
        try:
            yc_crm = payload.get("yc_crm") or {}
            res = yc_sales_crm_upsert_note(
                meeting_dir,
                meta,
                notes,
                customer_id=yc_crm.get("customer_id"),
                customer_name=str(yc_crm.get("customer_name") or ""),
                stage=str(yc_crm.get("stage") or ""),
            )
            sync_results["yc_sales_crm_customer_id"] = res.get("customer_id")
            messages.append(f"YC Sales CRM: {res['action']} customer #{res.get('customer_id')}")
        except Exception as exc:
            errors.append(f"YC Sales CRM: {exc}")

    meta["sync_results"] = sync_results
    meta["reviewed_utc"] = iso_utc()
    meta["status"] = "reviewed" if not errors else "pending_review"
    write_json_atomic(meeting_dir / "meeting.json", meta)
    if errors:
        messages.extend(errors)
    return {"ok": not errors, "messages": messages, "errors": errors, "sync_results": sync_results}


def open_board_url(port: int, meeting_id: str | None = None) -> None:
    url = f"http://127.0.0.1:{port}/"
    if meeting_id:
        url += f"?meeting={urllib.parse.quote(meeting_id)}"
    opener = os.environ.get("MEETING_REC_XDG_OPEN") or shutil.which("xdg-open")
    if not opener:
        return
    try:
        subprocess.Popen([opener, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def start_board_server(port: int = BOARD_PORT) -> ThreadingHTTPServer | None:
    """Loopback-only HTTP server for the post-meeting classification & routing board."""
    crm_cache: dict = {"ts": 0.0, "customers": []}

    class BoardHandler(BaseHTTPRequestHandler):
        def log_message(self, _fmt, *_args):
            return

        def _send_json(self, code: int, obj: dict):
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict:
            n = int(self.headers.get("Content-Length") or "0")
            if n <= 0:
                return {}
            raw = self.rfile.read(min(n, 2 * 1024 * 1024))
            parsed = json.loads(raw.decode("utf-8"))
            return parsed if isinstance(parsed, dict) else {}

        def _resolve_dir(self, mid: str) -> Path | None:
            safe = os.path.basename(urllib.parse.unquote(mid))
            if not safe or safe in (".", ".."):
                return None
            p = MEETINGS_DIR / safe
            return p if p.is_dir() else None

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if path in ("/", "/index.html"):
                if not BOARD_HTML_PATH.exists():
                    self._send_json(500, {"error": f"board.html missing at {BOARD_HTML_PATH}"})
                    return
                body = BOARD_HTML_PATH.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if path == "/api/meetings":
                out = []
                if MEETINGS_DIR.exists():
                    for d in sorted([x for x in MEETINGS_DIR.iterdir() if x.is_dir()], reverse=True)[:100]:
                        m = read_json(d / "meeting.json") or {"id": d.name, "title": d.name, "status": "unknown"}
                        m.setdefault("id", d.name)
                        out.append(m)
                self._send_json(200, {"meetings": out})
                return

            if path == "/api/yc/customers":
                now_m = time.monotonic()
                if (now_m - crm_cache["ts"]) > 60.0:
                    try:
                        crm_cache["customers"] = yc_sales_crm_list()
                        crm_cache["ts"] = now_m
                    except Exception:
                        pass
                self._send_json(200, {"customers": crm_cache["customers"]})
                return

            m_get = re.match(r"^/api/meetings/([^/]+)$", path)
            if m_get:
                mdir = self._resolve_dir(m_get.group(1))
                if not mdir:
                    self._send_json(404, {"error": "meeting not found"})
                    return
                meta = read_json(mdir / "meeting.json") or {"id": mdir.name}
                notes = read_json(mdir / "notes.json") or {}
                tr = (mdir / "transcript.md").read_text(encoding="utf-8") if (mdir / "transcript.md").exists() else ""
                sc = (mdir / "scratch.md").read_text(encoding="utf-8") if (mdir / "scratch.md").exists() else ""
                self._send_json(200, {"meta": meta, "notes": notes, "transcript": tr, "scratch": sc})
                return

            self._send_json(404, {"error": "not found"})

        def do_POST(self):
            path = urllib.parse.urlparse(self.path).path
            m_app = re.match(r"^/api/meetings/([^/]+)/approve$", path)
            if m_app:
                mdir = self._resolve_dir(m_app.group(1))
                if not mdir:
                    self._send_json(404, {"error": "meeting not found"})
                    return
                try:
                    res = approve_and_route_meeting(mdir, self._read_json())
                    self._send_json(200, res)
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
                return

            m_loc = re.match(r"^/api/meetings/([^/]+)/local-only$", path)
            if m_loc:
                mdir = self._resolve_dir(m_loc.group(1))
                if not mdir:
                    self._send_json(404, {"error": "meeting not found"})
                    return
                meta, _ = _apply_board_edits(mdir, self._read_json())
                meta["status"] = "reviewed"
                meta["reviewed_utc"] = iso_utc()
                write_json_atomic(mdir / "meeting.json", meta)
                self._send_json(200, {"ok": True})
                return

            self._send_json(404, {"error": "not found"})

        def do_DELETE(self):
            path = urllib.parse.urlparse(self.path).path
            m_del = re.match(r"^/api/meetings/([^/]+)$", path)
            if m_del:
                mdir = self._resolve_dir(m_del.group(1))
                if not mdir:
                    self._send_json(404, {"error": "meeting not found"})
                    return
                shutil.rmtree(mdir, ignore_errors=True)
                self._send_json(200, {"ok": True})
                return
            self._send_json(404, {"error": "not found"})

    try:
        srv = ThreadingHTTPServer(("127.0.0.1", port), BoardHandler)
        srv.daemon_threads = True
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        return srv
    except Exception as exc:
        print(f"[meeting-rec] board server failed on 127.0.0.1:{port}: {exc}", file=sys.stderr)
        return None


def record_telem_marker(title: str) -> None:
    telem_bin = shutil.which("telem")
    if not telem_bin:
        return
    try:
        subprocess.run(
            [telem_bin, "mark", "meeting", title[:120]],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
    except Exception:
        pass


def process_meeting_dir(
    meeting_dir: Path,
    *,
    do_transcribe: bool = True,
    do_summarize: bool = True,
    do_sync: bool = True,
) -> dict:
    meta_path = meeting_dir / "meeting.json"
    meta = read_json(meta_path) or {
        "id": meeting_dir.name,
        "title": meeting_dir.name,
        "started_pt": fmt_pt(),
        "started_utc": iso_utc(),
        "platform": "manual",
        "attendees": [],
    }
    audio_path = meeting_dir / "audio.ogg"
    dg_path = meeting_dir / "deepgram.json"
    transcript_path = meeting_dir / "transcript.md"
    notes_json_path = meeting_dir / "notes.json"
    notes_md_path = meeting_dir / "notes.md"
    scratch_path = meeting_dir / "scratch.md"

    if do_transcribe and audio_path.exists():
        meta["status"] = "transcribing"
        write_json_atomic(meta_path, meta)
        dg_resp = transcribe_deepgram(audio_path, meta)
        write_json_atomic(dg_path, dg_resp)
        transcript_md, utterances = format_transcript(dg_resp, meta)
        transcript_path.write_text(transcript_md, encoding="utf-8")
        meta["utterance_count"] = len(utterances)
        meta["transcribed_utc"] = iso_utc()
        write_json_atomic(meta_path, meta)

    notes_obj = read_json(notes_json_path)
    model_used = str(meta.get("summary_model") or "")
    if do_summarize and transcript_path.exists():
        meta["status"] = "summarizing"
        write_json_atomic(meta_path, meta)
        scratch = scratch_path.read_text(encoding="utf-8") if scratch_path.exists() else ""
        notes_obj, model_used = summarize_meeting(
            transcript_path.read_text(encoding="utf-8"),
            meta,
            scratch_notes=scratch,
        )
        if notes_obj:
            write_json_atomic(notes_json_path, notes_obj)
            meta["summary_model"] = model_used
            if notes_obj.get("title"):
                meta["title"] = notes_obj["title"]
            if notes_obj.get("call_type"):
                meta["call_type"] = notes_obj["call_type"]
            if notes_obj.get("company_name"):
                meta["company_name"] = notes_obj["company_name"]
        notes_md_path.write_text(
            render_notes_markdown(meeting_dir, meta, notes_obj, model_used),
            encoding="utf-8",
        )
        meta["summarized_utc"] = iso_utc()
        write_json_atomic(meta_path, meta)

    if do_sync and notes_md_path.exists():
        sync_res = sync_to_comms_hub(meeting_dir, meta, notes_obj)
        meta["comms_hub_task_id"] = sync_res.get("task_id")
        meta["comms_hub_todo_ids"] = sync_res.get("todo_ids") or []
        meta["synced_utc"] = iso_utc()
        meta["status"] = "reviewed"
    else:
        meta["status"] = "pending_review"

    write_json_atomic(meta_path, meta)
    return meta


class ActiveRecording:
    def __init__(
        self,
        meeting_dir: Path,
        meta: dict,
        proc: subprocess.Popen,
        manual: bool,
    ):
        self.meeting_dir = meeting_dir
        self.meta = meta
        self.proc = proc
        self.manual = manual
        self.started_mono = time.monotonic()

    def duration_seconds(self) -> float:
        return max(0.0, time.monotonic() - self.started_mono)


class MeetingRecorderDaemon:
    def __init__(
        self,
        *,
        ffmpeg_bin: str,
        pactl_bin: str,
        hyprctl_bin: str,
        auto_record: bool,
        comms_sync: bool,
        start_debounce: int,
        stop_grace: int,
        min_duration: int,
        board_port: int = BOARD_PORT,
        open_board: bool = True,
    ):
        self.ffmpeg_bin = ffmpeg_bin
        self.pactl_bin = pactl_bin
        self.hyprctl_bin = hyprctl_bin
        self.auto_record = auto_record
        self.comms_sync = comms_sync
        self.start_debounce = start_debounce
        self.stop_grace = stop_grace
        self.min_duration = min_duration
        self.board_port = board_port
        self.open_board = open_board

        self.cal_cache = CalendarCache()
        self.active: ActiveRecording | None = None
        self.running = True
        self._board_srv: ThreadingHTTPServer | None = None
        self._signal_first_seen: float | None = None
        self._signal_last_seen: float | None = None
        self._last_signal: dict | None = None
        self._cooldown_until: float = 0.0

    def _publish_state(self, status: str = "idle", extra: dict | None = None) -> None:
        payload: dict = {
            "status": status,
            "pid": os.getpid(),
            "updated_utc": iso_utc(),
            "auto_record": self.auto_record,
        }
        if self.active is not None:
            payload.update(
                {
                    "status": "recording",
                    "manual": self.active.manual,
                    "meeting_id": self.active.meta.get("id"),
                    "title": self.active.meta.get("title"),
                    "platform": self.active.meta.get("platform"),
                    "attendees": self.active.meta.get("attendees") or [],
                    "meeting_dir": str(self.active.meeting_dir),
                    "started_pt": self.active.meta.get("started_pt"),
                    "duration_seconds": int(self.active.duration_seconds()),
                }
            )
        if extra:
            payload.update(extra)
        write_json_atomic(STATE_FILE, payload)

    def start_recording(
        self,
        *,
        title: str | None = None,
        manual: bool = False,
        signal_info: dict | None = None,
    ) -> ActiveRecording | None:
        if self.active is not None:
            return self.active

        now_utc = utc_now()
        now_pt = now_utc.astimezone(PT_TZ)
        cal_ev = self.cal_cache.match_current(at=now_utc, window_minutes=15)

        platform = (signal_info or {}).get("platform") or ("manual" if manual else "call")
        resolved_title = (title or "").strip()
        if not resolved_title and cal_ev and cal_ev.get("title"):
            resolved_title = str(cal_ev["title"]).strip()
        if not resolved_title and (signal_info or {}).get("window_title"):
            resolved_title = str(signal_info["window_title"]).strip()
        if not resolved_title:
            resolved_title = f"{platform.replace('_', ' ').title()} {now_pt.strftime('%I:%M %p').lstrip('0')}"

        attendees = normalize_attendees((cal_ev or {}).get("attendees") or [])
        meeting_id = f"{now_pt.strftime('%Y-%m-%d_%H-%M')}_{slugify(resolved_title)}"
        meeting_dir = MEETINGS_DIR / meeting_id
        if meeting_dir.exists():
            meeting_id = f"{now_pt.strftime('%Y-%m-%d_%H-%M-%S')}_{slugify(resolved_title)}"
            meeting_dir = MEETINGS_DIR / meeting_id
        meeting_dir.mkdir(parents=True, exist_ok=True)

        src, sink_mon = resolve_audio_devices(self.pactl_bin)
        audio_path = meeting_dir / "audio.ogg"
        log_path = meeting_dir / "ffmpeg.log"

        env = os.environ.copy()
        env["PULSE_PROP"] = "application.name=meeting-recorder media.role=production"

        cmd = [
            self.ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "warning",
            "-y",
            "-f",
            "pulse",
            "-name",
            "meeting-recorder",
            "-i",
            src,
            "-f",
            "pulse",
            "-name",
            "meeting-recorder",
            "-i",
            sink_mon,
            "-filter_complex",
            "[0:a]pan=mono|c0=c0[mic];[1:a]pan=mono|c0=0.5*c0+0.5*c1[sys];[mic][sys]amerge=inputs=2[out]",
            "-map",
            "[out]",
            "-ac",
            "2",
            "-c:a",
            "libopus",
            "-b:a",
            "64k",
            str(audio_path),
        ]
        log_fp = log_path.open("wb")
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=log_fp,
            env=env,
        )
        log_fp.close()

        meta = {
            "id": meeting_id,
            "title": resolved_title,
            "started_utc": iso_utc(now_utc),
            "started_pt": fmt_pt(now_utc),
            "platform": platform,
            "manual": manual,
            "attendees": attendees,
            "calendar_event_id": str((cal_ev or {}).get("id") or ""),
            "calendar_title": str((cal_ev or {}).get("title") or ""),
            "signal": signal_info or {},
            "audio_source": src,
            "audio_sink_monitor": sink_mon,
            "status": "recording",
        }
        write_json_atomic(meeting_dir / "meeting.json", meta)
        (meeting_dir / "scratch.md").write_text(
            f"# Scratch notes: {resolved_title}\n\n",
            encoding="utf-8",
        )

        self.active = ActiveRecording(meeting_dir, meta, proc, manual)
        self._publish_state("recording")
        att_line = f"\nWith: {', '.join(attendee_display_name(a) for a in attendees[:5])}" if attendees else ""
        notify(
            f"Recording: {resolved_title}",
            f"Bot-free stereo capture started ({platform}).{att_line}",
        )
        record_telem_marker(resolved_title)
        return self.active

    def stop_recording(self, *, discard: bool = False, reason: str = "stopped") -> None:
        rec = self.active
        if rec is None:
            return
        self.active = None
        dur = rec.duration_seconds()

        # Gracefully ask ffmpeg to flush and finalize the Ogg container.
        if rec.proc.poll() is None:
            try:
                if rec.proc.stdin:
                    rec.proc.stdin.write(b"q\n")
                    rec.proc.stdin.flush()
                rec.proc.wait(timeout=8)
            except Exception:
                try:
                    rec.proc.terminate()
                    rec.proc.wait(timeout=5)
                except Exception:
                    rec.proc.kill()

        rec.meta["ended_utc"] = iso_utc()
        rec.meta["ended_pt"] = fmt_pt()
        rec.meta["duration_seconds"] = round(dur, 1)
        rec.meta["stop_reason"] = reason
        write_json_atomic(rec.meeting_dir / "meeting.json", rec.meta)
        self._publish_state("idle")

        if discard or (not rec.manual and dur < self.min_duration):
            shutil.rmtree(rec.meeting_dir, ignore_errors=True)
            if discard:
                notify("Recording discarded", f"Cancelled: {rec.meta.get('title')}")
                # Cooldown so auto-trigger does not immediately re-fire for the same call.
                self._cooldown_until = time.monotonic() + 300.0
            return

        notify(
            f"Processing meeting ({fmt_mmss(dur)})",
            f"Transcribing with Deepgram Nova-3: {rec.meta.get('title')}",
        )
        t = threading.Thread(
            target=self._post_process_bg,
            args=(rec.meeting_dir,),
            daemon=True,
        )
        t.start()

    def _post_process_bg(self, meeting_dir: Path) -> None:
        try:
            meta = process_meeting_dir(
                meeting_dir,
                do_transcribe=True,
                do_summarize=True,
                do_sync=False,
            )
            call_type = meta.get("call_type") or "other"
            notify(
                f"Review meeting: {meta.get('title')}",
                f"Classified as {call_type}. Opening post-meeting board to route notes.",
            )
            if self.open_board and self._board_srv is not None:
                open_board_url(self.board_port, meeting_id=meta.get("id") or meeting_dir.name)
        except Exception as exc:
            meta_path = meeting_dir / "meeting.json"
            meta = read_json(meta_path) or {}
            meta["status"] = "error"
            meta["error"] = str(exc)
            write_json_atomic(meta_path, meta)
            print(f"[meeting-rec] post-process failed for {meeting_dir}: {exc}", file=sys.stderr)
            notify(
                f"Meeting transcription failed",
                f"{exc}\nAudio kept at {meeting_dir}",
                urgency="critical",
            )

    def _handle_control(self) -> None:
        if not CONTROL_FILE.exists():
            return
        cmd_obj = read_json(CONTROL_FILE)
        try:
            CONTROL_FILE.unlink(missing_ok=True)
        except Exception:
            pass
        if not cmd_obj:
            return
        action = str(cmd_obj.get("action") or "").lower()
        if action == "start":
            self.start_recording(title=cmd_obj.get("title"), manual=True)
        elif action == "stop":
            self.stop_recording(discard=False, reason="manual_stop")
        elif action == "cancel":
            self.stop_recording(discard=True, reason="manual_cancel")
        elif action == "toggle":
            if self.active is not None:
                self.stop_recording(discard=False, reason="manual_toggle")
            else:
                self.start_recording(title=cmd_obj.get("title"), manual=True)

    def run(self) -> int:
        def _stop(_sig, _frame):
            self.running = False

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        MEETINGS_DIR.mkdir(parents=True, exist_ok=True)
        self._board_srv = start_board_server(self.board_port)
        self._publish_state("idle")

        while self.running:
            self._handle_control()
            now_m = time.monotonic()

            # Check if ffmpeg died unexpectedly.
            if self.active is not None and self.active.proc.poll() is not None:
                self.stop_recording(discard=False, reason="ffmpeg_exited")

            if self.auto_record:
                sig = detect_meeting_signal(self.pactl_bin, self.hyprctl_bin, self.cal_cache)
                if sig is not None:
                    self._last_signal = sig
                    self._signal_last_seen = now_m
                    if self._signal_first_seen is None:
                        self._signal_first_seen = now_m
                    if (
                        self.active is None
                        and now_m >= self._cooldown_until
                        and (now_m - self._signal_first_seen) >= self.start_debounce
                    ):
                        self.start_recording(manual=False, signal_info=sig)
                else:
                    self._signal_first_seen = None
                    if (
                        self.active is not None
                        and not self.active.manual
                        and self._signal_last_seen is not None
                        and (now_m - self._signal_last_seen) >= self.stop_grace
                    ):
                        self.stop_recording(discard=False, reason="auto_end")

            self._publish_state("recording" if self.active else "idle")
            time.sleep(3)

        if self.active is not None:
            self.stop_recording(discard=False, reason="daemon_shutdown")
        if self._board_srv is not None:
            try:
                self._board_srv.shutdown()
            except Exception:
                pass
        self._publish_state("stopped")
        return 0


def send_control(action: str, title: str | None = None) -> None:
    payload: dict = {"action": action, "ts": iso_utc()}
    if title:
        payload["title"] = title
    write_json_atomic(CONTROL_FILE, payload)


def cmd_doctor(args) -> int:
    print(f"Meetings dir:   {MEETINGS_DIR}")
    print(f"State file:     {STATE_FILE}")
    print(f"Deepgram key:   {'OK (' + str(DEEPGRAM_KEY_FILE) + ')' if get_deepgram_key() else 'MISSING -> run `meeting-rec set-key`'}")
    creds = comms_hub_creds()
    print(f"Comms Hub:      {'OK (' + creds[0] + ')' if creds else 'NOT CONFIGURED'}")
    if creds:
        cal = CalendarCache()
        evs = cal.get_events(force=True)
        cur = cal.match_current()
        print(f"Calendar:       {len(evs)} events loaded; current match: {(cur or {}).get('title') or 'none'}")
    pactl_bin = os.environ.get("MEETING_REC_PACTL") or shutil.which("pactl") or ""
    hyprctl_bin = os.environ.get("MEETING_REC_HYPRCTL") or shutil.which("hyprctl") or ""
    src, sink_mon = resolve_audio_devices(pactl_bin)
    print(f"Mic source:     {src}")
    print(f"Sink monitor:   {sink_mon}")
    print(f"ffmpeg:         {os.environ.get('MEETING_REC_FFMPEG') or shutil.which('ffmpeg') or 'MISSING'}")
    print(f"LLM CLIs:       agy={shutil.which('agy') or 'no'}, claude={shutil.which('claude') or 'no'}, codex={shutil.which('codex') or 'no'}")
    sig = detect_meeting_signal(pactl_bin, hyprctl_bin, CalendarCache())
    print(f"Live signal:    {json.dumps(sig) if sig else 'none'}")
    st = read_json(STATE_FILE)
    print(f"Daemon state:   {json.dumps(st) if st else 'not running'}")
    return 0


def cmd_set_key(args) -> int:
    key = (args.key or "").strip()
    if not key:
        import getpass

        key = getpass.getpass("Deepgram API key: ").strip()
    if not key:
        print("No key provided.", file=sys.stderr)
        return 1
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    DEEPGRAM_KEY_FILE.write_text(key + "\n", encoding="utf-8")
    os.chmod(DEEPGRAM_KEY_FILE, 0o600)
    print(f"Saved Deepgram API key to {DEEPGRAM_KEY_FILE} (chmod 600).")
    return 0


def cmd_list(args) -> int:
    if not MEETINGS_DIR.exists():
        print("No meetings recorded yet.")
        return 0
    dirs = sorted([d for d in MEETINGS_DIR.iterdir() if d.is_dir()], reverse=True)[: args.limit]
    if not dirs:
        print("No meetings recorded yet.")
        return 0
    for d in dirs:
        m = read_json(d / "meeting.json") or {}
        dur = fmt_mmss(float(m.get("duration_seconds") or 0))
        st = m.get("status") or "?"
        title = m.get("title") or d.name
        print(f"{d.name}  [{st}]  ({dur})  {title}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="meeting-rec", description="Bot-free PipeWire + Deepgram meeting recorder")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_daemon = sub.add_parser("daemon", help="Run background auto-detection and recording daemon")
    p_daemon.add_argument("--ffmpeg", default=os.environ.get("MEETING_REC_FFMPEG") or shutil.which("ffmpeg") or "ffmpeg")
    p_daemon.add_argument("--pactl", default=os.environ.get("MEETING_REC_PACTL") or shutil.which("pactl") or "")
    p_daemon.add_argument("--hyprctl", default=os.environ.get("MEETING_REC_HYPRCTL") or shutil.which("hyprctl") or "")
    p_daemon.add_argument("--auto-record", action=argparse.BooleanOptionalAction, default=True)
    p_daemon.add_argument("--comms-sync", action=argparse.BooleanOptionalAction, default=True)
    p_daemon.add_argument("--start-debounce", type=int, default=8)
    p_daemon.add_argument("--stop-grace", type=int, default=25)
    p_daemon.add_argument("--min-duration", type=int, default=20)
    p_daemon.add_argument("--board-port", type=int, default=BOARD_PORT)
    p_daemon.add_argument("--open-board", action=argparse.BooleanOptionalAction, default=True)

    p_board = sub.add_parser("board", help="Open the post-meeting review & routing board")
    p_board.add_argument("--port", type=int, default=BOARD_PORT)
    p_board.add_argument("--meeting", default="")
    p_board.add_argument("--no-open", action="store_true")

    p_start = sub.add_parser("start", help="Manually start recording")
    p_start.add_argument("title", nargs="*", help="Optional meeting title")

    sub.add_parser("stop", help="Stop current recording and process notes")
    sub.add_parser("cancel", help="Stop and discard current recording")

    p_toggle = sub.add_parser("toggle", help="Toggle recording on/off")
    p_toggle.add_argument("title", nargs="*", help="Optional meeting title")

    p_status = sub.add_parser("status", help="Show current recorder state")
    p_status.add_argument("--json", action="store_true")

    p_list = sub.add_parser("list", help="List recorded meetings")
    p_list.add_argument("--limit", type=int, default=20)

    p_proc = sub.add_parser("process", help="Transcribe, summarize, and sync a meeting folder")
    p_proc.add_argument("dir", type=Path)
    p_proc.add_argument("--no-sync", action="store_true")

    p_tr = sub.add_parser("transcribe", help="Transcribe audio.ogg in a meeting folder with Deepgram")
    p_tr.add_argument("dir", type=Path)

    p_sum = sub.add_parser("summarize", help="Re-generate notes.md from transcript.md")
    p_sum.add_argument("dir", type=Path)
    p_sum.add_argument("--sync", action="store_true")

    p_sync = sub.add_parser("sync", help="Push meeting notes + action items to Comms Hub")
    p_sync.add_argument("dir", type=Path)

    sub.add_parser("doctor", help="Check PipeWire devices, Deepgram key, Calendar, and LLM CLIs")

    p_key = sub.add_parser("set-key", help="Save Deepgram API key to ~/.config/meeting-recorder/deepgram.key")
    p_key.add_argument("key", nargs="?", default="")

    args = parser.parse_args(argv)

    if args.cmd == "daemon":
        return MeetingRecorderDaemon(
            ffmpeg_bin=args.ffmpeg,
            pactl_bin=args.pactl,
            hyprctl_bin=args.hyprctl,
            auto_record=args.auto_record,
            comms_sync=args.comms_sync,
            start_debounce=args.start_debounce,
            stop_grace=args.stop_grace,
            min_duration=args.min_duration,
            board_port=args.board_port,
            open_board=args.open_board,
        ).run()

    if args.cmd == "board":
        # If the daemon's board is already listening, just open it.
        url = f"http://127.0.0.1:{args.port}/"
        if args.meeting:
            url += f"?meeting={urllib.parse.quote(args.meeting)}"
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{args.port}/api/meetings", timeout=1.0):
                if not args.no_open:
                    open_board_url(args.port, meeting_id=args.meeting or None)
                print(f"Post-meeting board running at {url}")
                return 0
        except Exception:
            pass
        srv = start_board_server(args.port)
        if srv is None:
            return 1
        print(f"Serving post-meeting board at {url} (Ctrl+C to stop)")
        if not args.no_open:
            open_board_url(args.port, meeting_id=args.meeting or None)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            srv.shutdown()
            return 0

    if args.cmd == "start":
        title = " ".join(args.title).strip() or None
        send_control("start", title=title)
        print(f"Signalled start{f': {title}' if title else ''}.")
        return 0

    if args.cmd == "stop":
        send_control("stop")
        print("Signalled stop.")
        return 0

    if args.cmd == "cancel":
        send_control("cancel")
        print("Signalled cancel (recording will be discarded).")
        return 0

    if args.cmd == "toggle":
        title = " ".join(args.title).strip() or None
        send_control("toggle", title=title)
        print("Signalled toggle.")
        return 0

    if args.cmd == "status":
        st = read_json(STATE_FILE) or {"status": "stopped"}
        if args.json:
            print(json.dumps(st, indent=2))
        elif st.get("status") == "recording":
            print(
                f"RECORDING ({fmt_mmss(float(st.get('duration_seconds') or 0))}) - "
                f"{st.get('title')} [{st.get('platform')}] -> {st.get('meeting_dir')}"
            )
        else:
            print(f"{str(st.get('status') or 'stopped').upper()} (auto_record={st.get('auto_record')})")
        return 0

    if args.cmd == "list":
        return cmd_list(args)

    if args.cmd == "process":
        meta = process_meeting_dir(args.dir, do_transcribe=True, do_summarize=True, do_sync=not args.no_sync)
        print(json.dumps(meta, indent=2))
        return 0

    if args.cmd == "transcribe":
        meta = process_meeting_dir(args.dir, do_transcribe=True, do_summarize=False, do_sync=False)
        print(f"Transcribed -> {args.dir / 'transcript.md'} ({meta.get('utterance_count', 0)} turns)")
        return 0

    if args.cmd == "summarize":
        meta = process_meeting_dir(args.dir, do_transcribe=False, do_summarize=True, do_sync=args.sync)
        print(f"Notes -> {args.dir / 'notes.md'} (model={meta.get('summary_model') or 'none'})")
        return 0

    if args.cmd == "sync":
        meta = process_meeting_dir(args.dir, do_transcribe=False, do_summarize=False, do_sync=True)
        print(f"Synced task={meta.get('comms_hub_task_id')} todos={len(meta.get('comms_hub_todo_ids') or [])}")
        return 0

    if args.cmd == "doctor":
        return cmd_doctor(args)

    if args.cmd == "set-key":
        return cmd_set_key(args)

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
