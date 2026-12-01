#!/usr/bin/env python3
"""Idempotently register the local telemetry MCP server for Claude, Codex, and Antigravity."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile

import tomlkit


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def wire_json_mcp(path: Path, command: str, include_type: bool = False) -> None:
    if not path.exists():
        data: dict = {}
    else:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(data, dict):
            return
    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        return
    desired = {"command": command, "args": []}
    if include_type:
        desired["type"] = "stdio"
    if servers.get("telemetry") == desired:
        return
    servers["telemetry"] = desired
    atomic_write(path, json.dumps(data, indent=2) + "\n")


def wire_codex_toml(path: Path, command: str) -> None:
    original = path.read_text(encoding="utf-8") if path.exists() else ""
    try:
        doc = tomlkit.parse(original)
    except Exception:
        return
    mcp_servers = doc.get("mcp_servers")
    if mcp_servers is None:
        mcp_servers = tomlkit.table(is_super_table=True)
        doc["mcp_servers"] = mcp_servers
    entry = mcp_servers.get("telemetry")
    if entry is None:
        entry = tomlkit.table()
        mcp_servers["telemetry"] = entry
    if entry.get("command") == command:
        return
    entry["command"] = command
    updated = tomlkit.dumps(doc)
    if updated != original:
        atomic_write(path, updated)


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: wire-mcp.py <telem-mcp-binary>", file=sys.stderr)
        return 2
    mcp_bin = sys.argv[1]
    home = Path.home()

    if (home / ".claude.json").exists():
        wire_json_mcp(home / ".claude.json", mcp_bin, include_type=True)
    if (home / ".codex" / "config.toml").exists():
        wire_codex_toml(home / ".codex" / "config.toml", mcp_bin)
    if (home / ".gemini" / "config" / "mcp_config.json").exists():
        wire_json_mcp(home / ".gemini" / "config" / "mcp_config.json", mcp_bin, include_type=False)
    if (home / ".gemini" / "antigravity" / "mcp_config.json").exists():
        wire_json_mcp(home / ".gemini" / "antigravity" / "mcp_config.json", mcp_bin, include_type=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
