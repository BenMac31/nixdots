#!/usr/bin/env python3
"""Patch T3 Code's server text-generation pipeline (Option A) so `generateThreadTitle`
also classifies each thread for Ben's daily KPI gate inside the exact sanctioned
CLI/ACP call T3 already runs (zero extra model invocations, zero raw cliproxy HTTP calls).

Patches inside app.asar:
1. ProviderEventLoggers-*.mjs:
   - Append Ben's live KPI gate rubric (`input.kpiContext`) to `buildThreadTitlePrompt`
     when present, and extend its structured `outputSchema` with defaulted fields
     `kpiGate` ("allow_kpi" | "allow_urgent_fire" | "gate_defer" | "") and `kpiReason`.
   - Pass `kpiContext` through `fromRunner.generateThreadTitle` and return `kpiGate`
     and `kpiReason` alongside `title`.
2. runtimeLayer-*.mjs:
   - Before calling `textGeneration.generateThreadTitle`, fetch the cached KPI rubric
     from local `telemetry-enricher` (`http://127.0.0.1:5601/api/kpi-gate/prompt-context`)
     with a 350ms timeout (gracefully ignored if offline).
   - After `generateThreadTitle` returns, fire-and-forget POST the verdict to
     `http://127.0.0.1:5601/api/kpi-gate/verdict`.

Fails loudly if any anchor is missing or ambiguous.
"""

import runpy
import sys
from pathlib import Path

PEL_MARKER = "t3code-kpi-gate-server-pel"
RL_MARKER = "t3code-kpi-gate-server-rl"

PEL_PROMPT_OLD = (
    "\tconst outputSchema = Struct({\n"
    "\t\ttitle: String,\n"
    "\t\tneedsRefinement: Boolean$1.pipe(withDecodingDefault(succeed(false)))\n"
    "\t});"
)
PEL_PROMPT_NEW = (
    "\t/* " + PEL_MARKER + " */\n"
    "\tif (typeof input.kpiContext === \"string\" && input.kpiContext.trim().length > 0) {\n"
    "\t\tprompt += `\\n\\nIn addition to the title, classify this thread for Ben's daily KPI gate.\\n"
    "Set kpiGate to one of: \\\"allow_kpi\\\", \\\"allow_urgent_fire\\\", or \\\"gate_defer\\\", and kpiReason to one crisp <=100-char reason.\\n"
    "${input.kpiContext}`;\n"
    "\t}\n"
    "\tconst outputSchema = Struct({\n"
    "\t\ttitle: String,\n"
    "\t\tneedsRefinement: Boolean$1.pipe(withDecodingDefault(succeed(false))),\n"
    "\t\tkpiGate: Literals([\"allow_kpi\", \"allow_urgent_fire\", \"gate_defer\", \"\"]).pipe(withDecodingDefault(succeed(\"\"))),\n"
    "\t\tkpiReason: String.pipe(withDecodingDefault(succeed(\"\")))\n"
    "\t});"
)

PEL_RUNNER_OLD = (
    "\t\t\t...buildThreadTitlePrompt({\n"
    "\t\t\t\tmessage: input.message,\n"
    "\t\t\t\tprojectTitle: input.projectTitle,\n"
    "\t\t\t\tpreviousTitle: input.previousTitle,\n"
    "\t\t\t\tforkSource: input.forkSource,\n"
    "\t\t\t\tlinkedContext: input.linkedContext,\n"
    "\t\t\t\tattachments: input.attachments,\n"
    "\t\t\t\tinstructions: input.instructions\n"
    "\t\t\t})\n"
    "\t\t});\n"
    "\t\treturn {\n"
    "\t\t\ttitle: yield* generatedThreadTitle(generated.title),\n"
    "\t\t\t...generated.needsRefinement ? { needsRefinement: true } : {}\n"
    "\t\t};"
)
PEL_RUNNER_NEW = (
    "\t\t\t...buildThreadTitlePrompt({\n"
    "\t\t\t\tmessage: input.message,\n"
    "\t\t\t\tprojectTitle: input.projectTitle,\n"
    "\t\t\t\tpreviousTitle: input.previousTitle,\n"
    "\t\t\t\tforkSource: input.forkSource,\n"
    "\t\t\t\tlinkedContext: input.linkedContext,\n"
    "\t\t\t\tattachments: input.attachments,\n"
    "\t\t\t\tinstructions: input.instructions,\n"
    "\t\t\t\tkpiContext: input.kpiContext\n"
    "\t\t\t})\n"
    "\t\t});\n"
    "\t\treturn {\n"
    "\t\t\ttitle: yield* generatedThreadTitle(generated.title),\n"
    "\t\t\t...generated.needsRefinement ? { needsRefinement: true } : {},\n"
    "\t\t\t...generated.kpiGate ? { kpiGate: generated.kpiGate, kpiReason: generated.kpiReason ?? \"\" } : {}\n"
    "\t\t};"
)

RL_CALL_OLD = (
    "\t\t\tconst result = yield* textGeneration.generateThreadTitle({\n"
    "\t\t\t\tcwd: worktreeExists ? worktreePath : project.value.workspaceRoot,\n"
    "\t\t\t\tmessage: context.message,\n"
    "\t\t\t\tprojectTitle: project.value.title,\n"
    "\t\t\t\tattachments: context.attachments,\n"
    "\t\t\t\t...input.kind.type === \"regenerate\" ? { previousTitle: projection.thread.title } : {},\n"
    "\t\t\t\t...inherited === void 0 ? {} : { forkSource: inherited },\n"
    "\t\t\t\tinstructions: settings.threadTitleInstructions,\n"
    "\t\t\t\tmodelSelection: settings.textGenerationModelSelection,\n"
    "\t\t\t\tprojectId: projection.thread.projectId\n"
    "\t\t\t});"
)
RL_CALL_NEW = (
    "\t\t\t/* " + RL_MARKER + " */\n"
    "\t\t\tconst __kpiCtx = yield* promise(async () => {\n"
    "\t\t\t\ttry {\n"
    "\t\t\t\t\tconst ctrl = new AbortController();\n"
    "\t\t\t\t\tconst timer = setTimeout(() => ctrl.abort(), 350);\n"
    "\t\t\t\t\ttry {\n"
    "\t\t\t\t\t\tconst resp = await fetch(\"http://127.0.0.1:5601/api/kpi-gate/prompt-context\", { signal: ctrl.signal });\n"
    "\t\t\t\t\t\treturn resp.ok ? await resp.json() : null;\n"
    "\t\t\t\t\t} finally {\n"
    "\t\t\t\t\t\tclearTimeout(timer);\n"
    "\t\t\t\t\t}\n"
    "\t\t\t\t} catch {\n"
    "\t\t\t\t\treturn null;\n"
    "\t\t\t\t}\n"
    "\t\t\t});\n"
    "\t\t\tconst result = yield* textGeneration.generateThreadTitle({\n"
    "\t\t\t\tcwd: worktreeExists ? worktreePath : project.value.workspaceRoot,\n"
    "\t\t\t\tmessage: context.message,\n"
    "\t\t\t\tprojectTitle: project.value.title,\n"
    "\t\t\t\tattachments: context.attachments,\n"
    "\t\t\t\t...input.kind.type === \"regenerate\" ? { previousTitle: projection.thread.title } : {},\n"
    "\t\t\t\t...inherited === void 0 ? {} : { forkSource: inherited },\n"
    "\t\t\t\tinstructions: settings.threadTitleInstructions,\n"
    "\t\t\t\tmodelSelection: settings.textGenerationModelSelection,\n"
    "\t\t\t\tprojectId: projection.thread.projectId,\n"
    "\t\t\t\t...__kpiCtx?.text ? { kpiContext: __kpiCtx.text } : {}\n"
    "\t\t\t});\n"
    "\t\t\tif (result.kpiGate) {\n"
    "\t\t\t\tconst __promptCount = Array.isArray(projection.messages) ? projection.messages.filter((m) => m.role === \"user\").length : 1;\n"
    "\t\t\t\tfetch(\"http://127.0.0.1:5601/api/kpi-gate/verdict\", {\n"
    "\t\t\t\t\tmethod: \"POST\",\n"
    "\t\t\t\t\theaders: { \"Content-Type\": \"application/json\" },\n"
    "\t\t\t\t\tbody: JSON.stringify({\n"
    "\t\t\t\t\t\tthreadId: input.threadId,\n"
    "\t\t\t\t\t\tprojectTitle: project.value.title,\n"
    "\t\t\t\t\t\ttitle: result.title,\n"
    "\t\t\t\t\t\tpromptCount: __promptCount,\n"
    "\t\t\t\t\t\tkpiGate: result.kpiGate,\n"
    "\t\t\t\t\t\tkpiReason: result.kpiReason ?? \"\",\n"
    "\t\t\t\t\t\tkpiDate: __kpiCtx?.kpiDate ?? \"\",\n"
    "\t\t\t\t\t\tgoalsHash: __kpiCtx?.goalsHash ?? \"\",\n"
    "\t\t\t\t\t\tsource: \"t3-title\"\n"
    "\t\t\t\t\t})\n"
    "\t\t\t\t}).catch(() => void 0);\n"
    "\t\t\t}"
)


def die(msg: str) -> None:
    sys.stderr.write(f"patch-kpi-gate-server: {msg}\n")
    raise SystemExit(1)


def replace_exact(src: str, old: str, new: str, desc: str) -> str:
    n = src.count(old)
    if n != 1:
        die(f"expected 1 match for {desc}, found {n}")
    return src.replace(old, new, 1)


def patch_provider_event_loggers(src: str) -> str:
    if PEL_MARKER in src:
        die("ProviderEventLoggers is already patched")
    src = replace_exact(src, PEL_PROMPT_OLD, PEL_PROMPT_NEW, "buildThreadTitlePrompt schema")
    src = replace_exact(src, PEL_RUNNER_OLD, PEL_RUNNER_NEW, "fromRunner.generateThreadTitle")
    return src


def patch_runtime_layer(src: str) -> str:
    if RL_MARKER in src:
        die("runtimeLayer is already patched")
    return replace_exact(src, RL_CALL_OLD, RL_CALL_NEW, "runtimeLayer generateThreadTitle call")


def find_server_chunk(files: dict, payload: bytes, prefix: str, anchor: str) -> tuple[str, dict]:
    candidates = [
        (name, item)
        for name, item in files.items()
        if name.startswith(prefix) and name.endswith(".mjs") and "files" not in item
    ]
    matches = []
    for name, item in candidates:
        off, size = int(item["offset"]), int(item["size"])
        if anchor in payload[off:off + size].decode("utf-8", errors="ignore"):
            matches.append((name, item))
    if len(matches) != 1:
        die(
            f"expected 1 server chunk matching {prefix}*.mjs with target anchor, "
            f"found {len(matches)} (candidates: {[c[0] for c in candidates]})"
        )
    return matches[0]


def main() -> int:
    if len(sys.argv) != 3:
        die("usage: patch-kpi-gate-server.py <app.asar> <inject-vim.py>")
    asar_path = Path(sys.argv[1])
    helper_path = Path(sys.argv[2])

    helpers = runpy.run_path(str(helper_path))
    read_header = helpers["read_header"]
    write_header = helpers["write_header"]
    payload_patch = helpers["payload_patch"]

    buf = asar_path.read_bytes()
    header, _, payload_start = read_header(buf)
    node = header
    for part in ("apps", "server", "dist"):
        files = node.get("files")
        if not isinstance(files, dict) or part not in files:
            die(f"asar missing directory {part!r}")
        node = files[part]
    dist_files = node["files"]

    payload = buf[payload_start:]

    pel_name, pel_item = find_server_chunk(dist_files, payload, "ProviderEventLoggers-", PEL_PROMPT_OLD)
    rl_name, rl_item = find_server_chunk(dist_files, payload, "runtimeLayer-", RL_CALL_OLD)

    def read_item(item: dict) -> str:
        off, size = int(item["offset"]), int(item["size"])
        return payload[off:off + size].decode("utf-8")

    pel_patched = patch_provider_event_loggers(read_item(pel_item)).encode("utf-8")
    rl_patched = patch_runtime_layer(read_item(rl_item)).encode("utf-8")

    payload = payload_patch(payload, pel_item, pel_patched)
    payload = payload_patch(payload, rl_item, rl_patched)

    out = write_header(header) + payload
    asar_path.write_bytes(out)

    # Read-back verification.
    h2, _, start2 = read_header(out)
    d2 = h2["files"]["apps"]["files"]["server"]["files"]["dist"]["files"]
    for cname, expected, marker in (
        (pel_name, pel_patched, PEL_MARKER),
        (rl_name, rl_patched, RL_MARKER),
    ):
        it2 = d2[cname]
        at = start2 + int(it2["offset"])
        got = out[at:at + int(it2["size"])]
        if got != expected or marker not in got.decode("utf-8"):
            die(f"read-back verification failed for {cname}")

    sys.stderr.write(
        f"patch-kpi-gate-server: patched {pel_name} and {rl_name}\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
