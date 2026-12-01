#!/usr/bin/env python3
"""Unit tests for patch-antigravity-subagent-settlement.py."""

import importlib.util
import pathlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
PATCHER_PATH = (
    pathlib.Path(sys.argv[1])
    if len(sys.argv) > 1
    else HERE / "patch-antigravity-subagent-settlement.py"
)
SPEC = importlib.util.spec_from_file_location("patch_antigravity_subagent_settlement", PATCHER_PATH)
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)

SAMPLE_SERVER = """const decodeChildMessage = decodeUnknownOption(fromJsonString(Struct({
\tsender: String$2,
\tcontent: optional$8(String$2),
\tsourceMetadata: optional$8(Struct({ tool: optional$8(Struct({
\t\tconversationId: optional$8(String$2),
\t\ttoolCall: optional$8(Struct({
\t\t\tid: String$2,
\t\t\tname: String$2,
\t\t\targumentsJson: optional$8(String$2)
\t\t}))
\t})) }))
})));
const readAntigravityChildrenAtWork = fn("readAntigravityChildrenAtWork")(function* (input) {
\tif (!NATIVE_ID.test(input.rootSessionId)) return [];
\tconst read = async () => {
\t\tconst profileRoot = await t3AntigravityReaderRoot(input.profileDirectory, input.rootSessionId);
\t\tconst childIds = profileRoot === void 0 ? void 0 : await listDetachedChildIds(profileRoot, input.rootSessionId);
\t\tif (profileRoot === void 0 || childIds === void 0) return [];
\t\tconst reported = new Set((await readInbox(profileRoot, input.rootSessionId)).map((message) => message.sender));
\t\tconst swarmMembers = await readDiskSwarmMembersByConversationId(profileRoot, input.rootSessionId);
\t\tconst atWork = /* @__PURE__ */ new Set();
\t\tfor (const childId of childIds) {
\t\t\tif (reported.has(childId)) continue;
\t\t}
\t\treturn [...atWork];
\t};
\treturn read;
});
"""

SAMPLE_RUNTIME = """\t\t\tconst schedulePostSettleHoldExpiry = fn("AcpAdapterV2.schedulePostSettleHoldExpiry")(function* (context) {
\t\t\t\treturn;
\t\t\t});
\t\t\tconst followPrompt = () => {
\t\t\t\t\tif (deferredBackgroundWork || pendingReply) {
\t\t\t\t\t\tyield* closeTextStreams(context);
\t\t\t\t\t\tyield* schedulePostSettleHoldExpiry(context);
\t\t\t\t\t}
\t\t\t};
\t\t\tconst cont = () => {
\t\t\t\t\tif (!context.finalized) {
\t\t\t\t\t\tyield* schedulePostSettleHoldExpiry(context);
\t\t\t\t\t}
\t\t\t};
"""


def main():
    p_server = MOD.patch_server(SAMPLE_SERVER)
    p_runtime = MOD.patch_runtime(SAMPLE_RUNTIME)

    assert MOD.MARKER in p_server
    assert "conversationId: optional$8(String$2)," in p_server
    assert MOD.RUNTIME_MARKER in p_runtime
    assert p_runtime.count("yield* schedulePostSettleSubagentRecheck(context);") == 2

    for fn, patched in ((MOD.patch_server, p_server), (MOD.patch_runtime, p_runtime)):
        try:
            fn(patched)
        except SystemExit as exc:
            assert exc.code != 0
        else:
            raise AssertionError("double-patch should fail")

    node = shutil.which("node")
    if node:
        with tempfile.TemporaryDirectory(prefix="t3-subagent-test-") as td:
            db_path = pathlib.Path(td) / "conversation_summaries.db"
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE TABLE conversation_summaries ("
                "conversation_id TEXT PRIMARY KEY, status TEXT, not_fully_idle INTEGER, "
                "killed INTEGER, step_count INTEGER)"
            )
            conn.executemany(
                "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?)",
                [
                    ("child-idle-done", "CASCADE_RUN_STATUS_IDLE", 0, 0, 3),
                    ("child-idle-unread", "CASCADE_RUN_STATUS_IDLE", 0, 0, 2),
                    ("child-idle-step0", "CASCADE_RUN_STATUS_IDLE", 0, 0, 0),
                    ("child-running", "CASCADE_RUN_STATUS_RUNNING", 0, 0, 5),
                    ("child-not-fully-idle", "CASCADE_RUN_STATUS_IDLE", 1, 0, 5),
                    ("child-killed", "CASCADE_RUN_STATUS_RUNNING", 1, 1, 1),
                ],
            )
            conn.commit()
            conn.close()

            js = f"""
const assert = require('assert');
const NodePath = require('path');
const NodeSqlite = require('node:sqlite');
const fs = require('fs');

async function antigravityManagedPath(root, segments, kind) {{
  const p = NodePath.join(root, ...segments);
  return fs.existsSync(p) ? {{ path: p }} : undefined;
}}
async function hasUnreadWakingInboxMessage(_root, cid) {{
  return cid === 'child-idle-unread';
}}

{MOD.HELPERS}

assert.strictEqual(t3AntigravityReportedChildId({{ sender: 'child-1' }}), 'child-1');
assert.strictEqual(
  t3AntigravityReportedChildId({{
    sender: 'system',
    sourceMetadata: {{ conversationId: 'child-idle-meta' }},
    content: 'Subagent child-idle-meta has gone idle.',
  }}),
  'child-idle-meta'
);
assert.strictEqual(
  t3AntigravityReportedChildId({{
    sender: 'system',
    content: 'The subagent Proprietary Web & Case Study Researcher (self) with id "8d1a8ee9-f000-4613-8252-8672e36b5b47" encountered an error and has either stopped or failed to start execution: Error 404',
  }}),
  '8d1a8ee9-f000-4613-8252-8672e36b5b47'
);
assert.strictEqual(
  t3AntigravityReportedChildId({{
    sender: 'system',
    content: '[Notice] Diagnostic quote: The subagent X (self) with id "child-still-live" encountered an error and has either stopped or failed to start execution: example',
  }}),
  undefined
);

(async () => {{
  const idle = await t3AntigravityIdleSummaryChildren({td!r}, [
    'child-idle-done',
    'child-idle-unread',
    'child-idle-step0',
    'child-running',
    'child-not-fully-idle',
    'child-killed',
    'child-missing',
  ]);
  assert.deepStrictEqual([...idle].sort(), ['child-idle-done', 'child-killed']);
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
            subprocess.run([node, "-e", js], check=True)

    print("test-antigravity-subagent-settlement: OK")


if __name__ == "__main__":
    main()
