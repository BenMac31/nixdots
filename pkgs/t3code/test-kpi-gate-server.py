#!/usr/bin/env python3
"""Unit tests for patch-kpi-gate-server.py (runs in Nix checkPhase)."""

import runpy
import sys
from pathlib import Path

FIXTURE_PEL = """
import { O as Literals, Ol as succeed, Y as Struct, a as Boolean$1, nr as withDecodingDefault, q as String } from "./Schema.mjs";
function buildThreadTitlePrompt(input) {
\tlet prompt = "title";
\tconst outputSchema = Struct({
\t\ttitle: String,
\t\tneedsRefinement: Boolean$1.pipe(withDecodingDefault(succeed(false)))
\t});
\treturn { prompt, outputSchema };
}
function fromRunner(name, run) {
\tconst generateThreadTitle = fn(`${name}.generateThreadTitle`)(function* (input) {
\t\tconst generated = yield* run({
\t\t\toperation: "generateThreadTitle",
\t\t\tcwd: input.cwd,
\t\t\tmodelSelection: input.modelSelection,
\t\t\tattachments: input.attachments,
\t\t\t...buildThreadTitlePrompt({
\t\t\t\tmessage: input.message,
\t\t\t\tprojectTitle: input.projectTitle,
\t\t\t\tpreviousTitle: input.previousTitle,
\t\t\t\tforkSource: input.forkSource,
\t\t\t\tlinkedContext: input.linkedContext,
\t\t\t\tattachments: input.attachments,
\t\t\t\tinstructions: input.instructions
\t\t\t})
\t\t});
\t\treturn {
\t\t\ttitle: yield* generatedThreadTitle(generated.title),
\t\t\t...generated.needsRefinement ? { needsRefinement: true } : {}
\t\t};
\t});
}
"""

FIXTURE_RL = """
async function run(input, projection, project, worktreeExists, worktreePath, context, inherited, settings, textGeneration) {
\t\t\tconst result = yield* textGeneration.generateThreadTitle({
\t\t\t\tcwd: worktreeExists ? worktreePath : project.value.workspaceRoot,
\t\t\t\tmessage: context.message,
\t\t\t\tprojectTitle: project.value.title,
\t\t\t\tattachments: context.attachments,
\t\t\t\t...input.kind.type === "regenerate" ? { previousTitle: projection.thread.title } : {},
\t\t\t\t...inherited === void 0 ? {} : { forkSource: inherited },
\t\t\t\tinstructions: settings.threadTitleInstructions,
\t\t\t\tmodelSelection: settings.textGenerationModelSelection,
\t\t\t\tprojectId: projection.thread.projectId
\t\t\t});
\t\t\treturn result;
}
"""


def main() -> int:
    patch_script = Path(sys.argv[1])
    mod = runpy.run_path(str(patch_script))

    pel_out = mod["patch_provider_event_loggers"](FIXTURE_PEL)
    assert mod["PEL_MARKER"] in pel_out
    assert "kpiGate: Literals(" in pel_out
    assert "kpiContext: input.kpiContext" in pel_out
    assert "kpiReason: generated.kpiReason" in pel_out

    rl_out = mod["patch_runtime_layer"](FIXTURE_RL)
    assert mod["RL_MARKER"] in rl_out
    assert "127.0.0.1:5601/api/kpi-gate/prompt-context" in rl_out
    assert "127.0.0.1:5601/api/kpi-gate/verdict" in rl_out
    assert "threadId: input.threadId" in rl_out

    # Double-patching must fail loudly.
    for fn_name, patched in (
        ("patch_provider_event_loggers", pel_out),
        ("patch_runtime_layer", rl_out),
    ):
        failed = False
        try:
            mod[fn_name](patched)
        except SystemExit:
            failed = True
        assert failed, f"{fn_name} should refuse double-patch"

    print("test-kpi-gate-server: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
