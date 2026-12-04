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


def _load_json_dict(path: Path) -> dict | None:
    if not path.exists():
        return {}
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def wire_json_mcp(
    path: Path,
    command: str,
    include_type: bool = False,
    server_name: str = "telemetry",
    only_if_missing: bool = False,
) -> None:
    data = _load_json_dict(path)
    if data is None:
        return
    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        return
    if only_if_missing and server_name in servers:
        return
    desired = {"command": command, "args": []}
    if include_type:
        desired["type"] = "stdio"
    if servers.get(server_name) == desired:
        return
    servers[server_name] = desired
    atomic_write(path, json.dumps(data, indent=2) + "\n")


def sync_antigravity_skills(skills_src_dir: Path, target_skills_dir: Path) -> None:
    """Symlink each valid skill dir in ~/.agents/skills into an Antigravity skills dir."""
    if not skills_src_dir.is_dir():
        return
    target_skills_dir.mkdir(parents=True, exist_ok=True)
    for child in sorted(skills_src_dir.iterdir()):
        if not child.is_dir() or not (child / "SKILL.md").is_file():
            continue
        dst = target_skills_dir / child.name
        try:
            if dst.is_symlink():
                if os.readlink(dst) == str(child):
                    continue
                dst.unlink()
            elif dst.exists():
                continue
            dst.symlink_to(child)
        except OSError:
            continue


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
    comms_hub_bin = home / ".local" / "bin" / "comms-hub-mcp"
    agents_skills_dir = home / ".agents" / "skills"

    if (home / ".claude.json").exists():
        wire_json_mcp(home / ".claude.json", mcp_bin, include_type=True)
    if (home / ".codex" / "config.toml").exists():
        wire_codex_toml(home / ".codex" / "config.toml", mcp_bin)

    # Global Antigravity config dirs
    agy_config_dirs: list[Path] = []
    if (home / ".gemini").exists():
        agy_config_dirs.append(home / ".gemini" / "config")
    if (home / ".gemini" / "antigravity" / "mcp_config.json").exists():
        wire_json_mcp(home / ".gemini" / "antigravity" / "mcp_config.json", mcp_bin, include_type=False)

    # T3 Code's isolated Antigravity provider config dirs
    t3_agy_root = home / ".t3" / "userdata" / "providers" / "antigravity"
    if t3_agy_root.is_dir():
        for prov_dir in sorted(t3_agy_root.iterdir()):
            cfg_dir = prov_dir / "config"
            if prov_dir.is_dir() and cfg_dir.is_dir():
                agy_config_dirs.append(cfg_dir)

    for cfg_dir in agy_config_dirs:
        mcp_path = cfg_dir / "mcp_config.json"
        wire_json_mcp(mcp_path, mcp_bin, include_type=False, server_name="telemetry")
        if comms_hub_bin.is_file():
            wire_json_mcp(
                mcp_path,
                str(comms_hub_bin),
                include_type=False,
                server_name="comms-hub",
                only_if_missing=True,
            )
        sync_antigravity_skills(agents_skills_dir, cfg_dir / "skills")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
