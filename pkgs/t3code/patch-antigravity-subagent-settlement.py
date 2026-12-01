#!/usr/bin/env python3
"""Patch T3 Code 0.1.12 so Antigravity turns do not stay stuck 'Working' when a
detached subagent stops with an error or goes idle without calling send_message.

Combines:
1. Upstream #45102 (merged on main): read `sourceMetadata.conversationId` on
   `sender === "system"` idle notices in `readAntigravityChildrenAtWork`.
2. Upstream #45769 (open PR for #45765): match `agy`'s anchored `sender === "system"`
   subagent error notice when `sourceMetadata` is absent.
3. Read-only `conversation_summaries.db` fallback: treat a child whose summary is
   `killed != 0` or (`CASCADE_RUN_STATUS_IDLE`, `not_fully_idle == 0`,
   `step_count > 0`, and no unread waking message in its own inbox) as idle,
   covering silent exits (e.g. permission errors) that emit no parent inbox message.
4. Post-settle subagent recheck in `AcpAdapterV2`: when a settled turn is held open
   by `subagentsOutlivingPrompt`, periodically re-run `idleReportedSubagents` +
   `rearmDeferredFinalize` so a child that crashes after `session/prompt` returns
   cannot deadlock the turn forever.
"""

import runpy
import sys
from pathlib import Path

MARKER = "t3AntigravityReportedChildId"
RUNTIME_MARKER = "schedulePostSettleSubagentRecheck"

DECODE_CHILD_OLD = (
    "\tsourceMetadata: optional$8(Struct({ tool: optional$8(Struct({"
)
DECODE_CHILD_NEW = (
    "\tsourceMetadata: optional$8(Struct({\n"
    "\t\tconversationId: optional$8(String$2),\n"
    "\t\ttool: optional$8(Struct({"
)

HELPERS = r"""const T3_SUBAGENT_ERROR_NOTICE = /^The subagent [^\r\n]+? with id "([A-Za-z0-9-]{1,64})" encountered an error and has either stopped or failed to start execution:/;
function t3AntigravityReportedChildId(message) {
	if (message.sender !== "system") return message.sender;
	const metadataId = message.sourceMetadata?.conversationId;
	if (metadataId !== void 0 && metadataId.length > 0) return metadataId;
	return message.content?.match(T3_SUBAGENT_ERROR_NOTICE)?.[1];
}
async function t3AntigravityIdleSummaryChildren(profileRoot, childIds) {
	const idle = /* @__PURE__ */ new Set();
	if (childIds.length === 0) return idle;
	const dbFile = await antigravityManagedPath(profileRoot, ["conversation_summaries.db"], "file")
		?? await antigravityManagedPath(profileRoot, ["antigravity-acp", "conversation_summaries.db"], "file");
	if (dbFile === void 0) return idle;
	let db;
	try {
		db = new NodeSqlite.DatabaseSync(dbFile.path, { readOnly: true });
		const stmt = db.prepare("SELECT status, not_fully_idle, killed, step_count FROM conversation_summaries WHERE conversation_id = ?");
		for (const childId of childIds) {
			const row = stmt.get(childId);
			if (row === void 0) continue;
			if (Number(row.killed ?? 0) !== 0) {
				idle.add(childId);
				continue;
			}
			if (row.status === "CASCADE_RUN_STATUS_IDLE" && Number(row.not_fully_idle ?? 0) === 0 && Number(row.step_count ?? 0) > 0) {
				if (!(await hasUnreadWakingInboxMessage(profileRoot, childId))) idle.add(childId);
			}
		}
	} catch {
		// Fall back to inbox + detached subagent records if the DB is absent, locked, or schema-drifted.
	} finally {
		db?.close();
	}
	return idle;
}
"""

CHILDREN_AT_WORK_OLD = """\t\tconst reported = new Set((await readInbox(profileRoot, input.rootSessionId)).map((message) => message.sender));
\t\tconst swarmMembers = await readDiskSwarmMembersByConversationId(profileRoot, input.rootSessionId);
\t\tconst atWork = /* @__PURE__ */ new Set();
\t\tfor (const childId of childIds) {
\t\t\tif (reported.has(childId)) continue;"""

CHILDREN_AT_WORK_NEW = """\t\tconst reported = new Set((await readInbox(profileRoot, input.rootSessionId)).map(t3AntigravityReportedChildId));
\t\tconst idleSummaries = await t3AntigravityIdleSummaryChildren(profileRoot, childIds.filter((childId) => !reported.has(childId)));
\t\tconst swarmMembers = await readDiskSwarmMembersByConversationId(profileRoot, input.rootSessionId);
\t\tconst atWork = /* @__PURE__ */ new Set();
\t\tfor (const childId of childIds) {
\t\t\tif (reported.has(childId) || idleSummaries.has(childId)) continue;"""

RUNTIME_HELPER_ANCHOR = """\t\t\tconst schedulePostSettleHoldExpiry = fn("AcpAdapterV2.schedulePostSettleHoldExpiry")(function* (context) {"""

RUNTIME_HELPER_CODE = """\t\t\tconst schedulePostSettleSubagentRecheck = fn("AcpAdapterV2.schedulePostSettleSubagentRecheck")(function* (context) {
\t\t\t\tif (flavor.subagentsOutlivingPrompt === void 0) return;
\t\t\t\tif (!context.promptSettled || context.finalized || context.t3SubagentRecheckActive) return;
\t\t\t\tif (![...context.subagents.values()].some((subagent) => acpSubagentStatusBlocksTurnSettlement(subagent.task.status))) return;
\t\t\t\tcontext.t3SubagentRecheckActive = true;
\t\t\t\tyield* gen$1(function* () {
\t\t\t\t\ttry {
\t\t\t\t\t\twhile (!context.finalized && !context.interrupted && context.promptSettled) {
\t\t\t\t\t\t\tyield* sleep(millis(5e3));
\t\t\t\t\t\t\tif (context.finalized || context.interrupted || !context.promptSettled) return;
\t\t\t\t\t\t\tconst done = yield* runtimeCallbackPermit.withPermit(gen$1(function* () {
\t\t\t\t\t\t\t\tif (context.finalized || context.interrupted || !context.promptSettled) return true;
\t\t\t\t\t\t\t\tif (![...context.subagents.values()].some((subagent) => acpSubagentStatusBlocksTurnSettlement(subagent.task.status))) return true;
\t\t\t\t\t\t\t\tyield* idleReportedSubagents(context);
\t\t\t\t\t\t\t\tyield* rearmDeferredFinalize(context);
\t\t\t\t\t\t\t\treturn ![...context.subagents.values()].some((subagent) => acpSubagentStatusBlocksTurnSettlement(subagent.task.status));
\t\t\t\t\t\t\t}));
\t\t\t\t\t\t\tif (done) return;
\t\t\t\t\t\t}
\t\t\t\t\t} finally {
\t\t\t\t\t\tcontext.t3SubagentRecheckActive = false;
\t\t\t\t\t}
\t\t\t\t}).pipe(forkIn(sessionScope), asVoid);
\t\t\t});
"""

RUNTIME_CALL_FOLLOW_OLD = """\t\t\t\t\tif (deferredBackgroundWork || pendingReply) {
\t\t\t\t\t\tyield* closeTextStreams(context);
\t\t\t\t\t\tyield* schedulePostSettleHoldExpiry(context);"""

RUNTIME_CALL_FOLLOW_NEW = """\t\t\t\t\tif (deferredBackgroundWork || pendingReply) {
\t\t\t\t\t\tyield* closeTextStreams(context);
\t\t\t\t\t\tyield* schedulePostSettleHoldExpiry(context);
\t\t\t\t\t\tyield* schedulePostSettleSubagentRecheck(context);"""

RUNTIME_CALL_CONT_OLD = """\t\t\t\t\tif (!context.finalized) {
\t\t\t\t\t\tyield* schedulePostSettleHoldExpiry(context);"""

RUNTIME_CALL_CONT_NEW = """\t\t\t\t\tif (!context.finalized) {
\t\t\t\t\t\tyield* schedulePostSettleHoldExpiry(context);
\t\t\t\t\t\tyield* schedulePostSettleSubagentRecheck(context);"""


def replace_once(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        raise SystemExit(
            f"Antigravity subagent settlement anchor '{label}' matched {count} times (expected 1)"
        )
    return text.replace(old, new, 1)


def patch_server(text: str) -> str:
    if MARKER in text:
        raise SystemExit("Antigravity subagent settlement patch already applied to server")
    text = replace_once(text, DECODE_CHILD_OLD, DECODE_CHILD_NEW, "decodeChildMessage")
    text = replace_once(
        text,
        'const readAntigravityChildrenAtWork = fn("readAntigravityChildrenAtWork")',
        HELPERS + 'const readAntigravityChildrenAtWork = fn("readAntigravityChildrenAtWork")',
        "readAntigravityChildrenAtWork declaration",
    )
    text = replace_once(text, CHILDREN_AT_WORK_OLD, CHILDREN_AT_WORK_NEW, "readAntigravityChildrenAtWork body")
    return text


def patch_runtime(text: str) -> str:
    if RUNTIME_MARKER in text:
        raise SystemExit("Antigravity subagent settlement patch already applied to runtimeLayer")
    text = replace_once(
        text,
        RUNTIME_HELPER_ANCHOR,
        RUNTIME_HELPER_CODE + RUNTIME_HELPER_ANCHOR,
        "schedulePostSettleHoldExpiry",
    )
    text = replace_once(text, RUNTIME_CALL_FOLLOW_OLD, RUNTIME_CALL_FOLLOW_NEW, "followPrompt deferred hook")
    text = replace_once(text, RUNTIME_CALL_CONT_OLD, RUNTIME_CALL_CONT_NEW, "continuation deferred hook")
    return text


def main():
    archive, asar_api = map(Path, sys.argv[1:])
    api = runpy.run_path(str(asar_api))
    original = archive.read_bytes()
    header, _, payload_offset = api["read_header"](original)
    dist = api["entry"](header, ("apps", "server", "dist"))["files"]
    payload = original[payload_offset:]
    for prefix, marker, patch in (
        ("server-", b"readAntigravityChildrenAtWork", patch_server),
        ("runtimeLayer-", b"AcpAdapterV2.schedulePostSettleHoldExpiry", patch_runtime),
    ):
        matches = []
        for name, item in dist.items():
            if not name.startswith(prefix) or not name.endswith(".mjs"):
                continue
            start = int(item["offset"])
            if marker in payload[start:start + item["size"]]:
                matches.append(name)
        if len(matches) != 1:
            raise SystemExit(
                f"Antigravity subagent settlement bundle entry changed: {prefix} ({len(matches)} matches)"
            )
        item = dist[matches[0]]
        start = int(item["offset"])
        data = patch(payload[start:start + item["size"]].decode()).encode()
        payload = api["payload_patch"](payload, item, data)
    archive.write_bytes(api["write_header"](header) + payload)
    print("Antigravity subagent settlement patched")


if __name__ == "__main__":
    main()
