#!/usr/bin/env python3
"""Patch T3 Code 0.1.12 so ACP agents use the terminal route for a T3 tool
that `agy` (Antigravity CLI 1.5.18) shows but cannot call.

Why: when a workspace adds MCP servers of its own (the graphide checkout's
`.agents/mcp_config.json` brings comms-hub and gred-devtools, about 105 tools),
`agy` stops declaring every t3-code tool. It keeps the small ones and turns
each t3-code tool whose schema is over about 1 KB into a "lazy" tool:
delegate_task, t3_thread_launch, schedule_task, create_threads, preview_open,
preview_act, preview_navigate, html_render, request_secret,
t3_project_create, t3_project_update, t3_environment_link and
watch_pull_request. The model then finds the schema file and calls the
tool through `call_mcp_tool`, which fails for the ACP-provided t3-code
server with `tool delegate_task is not enabled for server t3-code`.
`call_mcp_tool` works for lazy tools on servers from `mcp_config.json`, so
the fault is in `agy`, and T3 cannot change which tools it declares.

T3 already tells ACP agents about a terminal route (`acp-mcp-call`) that
reaches the same T3 tool, but only "if the T3 tools are absent". With most
t3-code tools present, the agent does not count one missing tool as that
case. The orchestration text also says to avoid falling back to CLIs, so
the agent stops and asks the user instead. This patch names the
`not enabled for server t3-code` case and says the terminal route is the
same T3 tool, not a CLI fallback.

Remove this patch once `agy` lets `call_mcp_tool` reach lazy tools on
ACP-provided MCP servers, or once T3 rewords the fallback itself.
"""

import runpy
import sys
from pathlib import Path

MARKER = "is not enabled for server t3-code"

FALLBACK_OLD = (
    "const T3_CODE_ACP_MCP_FALLBACK_INSTRUCTIONS = `ACP fallback: if the T3 tools "
    "are absent and \\`T3_ACP_MCP_NODE\\` is present, call them through the terminal: "
)
FALLBACK_NEW = (
    "const T3_CODE_ACP_MCP_FALLBACK_INSTRUCTIONS = `ACP fallback: if a T3 tool is "
    "absent from your tool list, or \\`call_mcp_tool\\` answers \\`tool <name> " + MARKER + "\\` "
    "(Antigravity can list a large t3-code tool such as \\`delegate_task\\` without "
    "being able to call it), and \\`T3_ACP_MCP_NODE\\` is present, call it through the "
    "terminal. This reaches the same T3 tool, so it is not a fallback to a CLI: "
)


def patch_runtime(text: str) -> str:
    if MARKER in text:
        raise SystemExit("ACP MCP fallback patch already applied to runtimeLayer")
    count = text.count(FALLBACK_OLD)
    if count != 1:
        raise SystemExit(
            f"ACP MCP fallback anchor matched {count} times (expected 1); "
            "T3 changed T3_CODE_ACP_MCP_FALLBACK_INSTRUCTIONS"
        )
    return text.replace(FALLBACK_OLD, FALLBACK_NEW, 1)


def main():
    archive, asar_api = map(Path, sys.argv[1:])
    api = runpy.run_path(str(asar_api))
    original = archive.read_bytes()
    header, _, payload_offset = api["read_header"](original)
    dist = api["entry"](header, ("apps", "server", "dist"))["files"]
    payload = original[payload_offset:]
    needle = b"const T3_CODE_ACP_MCP_FALLBACK_INSTRUCTIONS = "
    matches = [
        name
        for name, item in dist.items()
        if name.startswith("runtimeLayer-")
        and name.endswith(".mjs")
        and needle in payload[int(item["offset"]):int(item["offset"]) + item["size"]]
    ]
    if len(matches) != 1:
        raise SystemExit(f"ACP MCP fallback bundle entry changed: runtimeLayer- ({len(matches)} matches)")
    item = dist[matches[0]]
    start = int(item["offset"])
    data = patch_runtime(payload[start:start + item["size"]].decode()).encode()
    payload = api["payload_patch"](payload, item, data)
    archive.write_bytes(api["write_header"](header) + payload)
    print("ACP MCP fallback patched")


if __name__ == "__main__":
    main()
