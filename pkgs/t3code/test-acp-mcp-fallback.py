#!/usr/bin/env python3
"""Unit tests for patch-acp-mcp-fallback.py."""

import importlib.util
import pathlib
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
PATCHER_PATH = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "patch-acp-mcp-fallback.py"
SPEC = importlib.util.spec_from_file_location("patch_acp_mcp_fallback", PATCHER_PATH)
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)

# Copied from T3 Code 0.1.12 apps/server/dist/runtimeLayer-*.mjs.
SAMPLE_RUNTIME = (
    "const T3_CODE_ACP_MCP_FALLBACK_INSTRUCTIONS = `ACP fallback: if the T3 tools are absent and "
    "\\`T3_ACP_MCP_NODE\\` is present, call them through the terminal: \\`ELECTRON_RUN_AS_NODE=1 "
    "\"$T3_ACP_MCP_NODE\" \\${T3_ACP_MCP_ENTRYPOINT:+\"$T3_ACP_MCP_ENTRYPOINT\"} acp-mcp-call "
    "orchestrator_capabilities '{}'\\` (\\`T3_ACP_MCP_ENTRYPOINT\\` is unset for a standalone "
    "executable). Delegate with \\`acp-mcp-call delegate_task "
    "'{\"task\":\"...\",\"target\":{\"providerInstanceId\":\"...\",\"model\":\"...\"},"
    "\"mode\":\"async\",\"clientRequestId\":\"...\"}'\\`.`;\n"
    "module.exports = T3_CODE_ACP_MCP_FALLBACK_INSTRUCTIONS;\n"
)


def main():
    patched = MOD.patch_runtime(SAMPLE_RUNTIME)
    assert patched.count(MOD.MARKER) == 1
    assert "the T3 tools are absent" not in patched
    assert "acp-mcp-call delegate_task" in patched
    assert "\u2014" not in patched, "no em dashes"

    try:
        MOD.patch_runtime(patched)
    except SystemExit as exc:
        assert exc.code != 0
    else:
        raise AssertionError("double-patch should fail")

    try:
        MOD.patch_runtime(SAMPLE_RUNTIME.replace("ACP fallback:", "ACP fallback now:"))
    except SystemExit as exc:
        assert exc.code != 0
    else:
        raise AssertionError("a moved anchor should fail loudly")

    node = shutil.which("node")
    if node:
        # The template literal must still parse and render the escaped backticks.
        out = subprocess.run(
            [node, "-e", patched.replace("module.exports = ", "process.stdout.write(") .replace(
                "INSTRUCTIONS;\n", "INSTRUCTIONS);\n")],
            check=True, capture_output=True, text=True,
        ).stdout
        assert "`call_mcp_tool` answers `tool <name> is not enabled for server t3-code`" in out, out
        assert "it is not a fallback to a CLI: `ELECTRON_RUN_AS_NODE=1" in out, out

    print("test-acp-mcp-fallback: OK")


if __name__ == "__main__":
    main()
