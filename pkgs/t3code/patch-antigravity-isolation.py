#!/usr/bin/env python3
"""Backport T3 Code #43675's session isolation to the 0.1.12 Linux bundle."""

import runpy
import sys
from pathlib import Path


def replace(text, old, new):
    if text.count(old) != 1:
        raise SystemExit(f"Antigravity isolation anchor changed: {old[:100]!r}")
    return text.replace(old, new, 1)


def patch_server(text, helpers):
    text = replace(text, "// src/provider/acp/AntigravityChildWork.ts", helpers + "\n// src/provider/acp/AntigravityChildWork.ts")
    start = text.index("async function readChildTranscript(")
    end = text.index("// src/provider/Drivers/AntigravitySkills.ts", start)
    child_work = text[start:end]
    if child_work.count('"antigravity-acp",') != 8:
        raise SystemExit("Antigravity child-work paths changed")
    child_work = "\n".join(line for line in child_work.split("\n") if line.strip() != '"antigravity-acp",')
    reader = "const profileRoot = await antigravityProfileRoot(input.profileDirectory);"
    if child_work.count(reader) != 3:
        raise SystemExit("Antigravity child-work entrypoints changed")
    for native_id in ("rootSessionId", "sessionId", "rootSessionId"):
        child_work = child_work.replace(reader, f"const profileRoot = await t3AntigravityReaderRoot(input.profileDirectory, input.{native_id});", 1)
    child_work = replace(child_work, "if (await NodeFSP.realpath(named).catch(() => void 0) !== expected) return void 0;", '''const resolved = await NodeFSP.realpath(named).catch(() => void 0);
		const slots = NodePath.dirname(profileRoot);
		const legacy = NodePath.join(NodePath.dirname(slots), "antigravity-acp", "brain",
			child.conversationId, ".system_generated", "logs", "transcript.jsonl");
		if (resolved !== expected && (NodePath.basename(slots) !== "sessions" || resolved !== legacy)) return void 0;''')
    text = text[:start] + child_work + text[end:]

    text = replace(text, '"--app-data-dir",\n\t\t\t"antigravity-acp"', '"--app-data-dir",\n\t\t\tinput.appDataDir ?? "antigravity-acp"')
    text = replace(text, 'const conversationSegments = ["antigravity-acp", "conversations"];\n', "")
    text = replace(text, 'const segments = [...conversationSegments, `${sessionId}.db`];\n\tconst before', 'const before')
    text = replace(text, 'if (await antigravityManagedPath(root, conversationSegments, "directory") === void 0) return;', '''const conversationSegments = [...await t3AntigravityDataSegments(root, sessionId), "conversations"];
			const segments = [...conversationSegments, `${sessionId}.db`];
			if (await antigravityManagedPath(root, conversationSegments, "directory") === void 0) return;''')
    text = replace(text, 'root,\n\t\t\t\tidentity: void 0,\n\t\t\t\tstartIndex: -1', 'root,\n\t\t\t\tsegments,\n\t\t\t\tidentity: void 0,\n\t\t\t\tstartIndex: -1')
    text = replace(text, 'root,\n\t\t\t\tidentity: database.info,', 'root,\n\t\t\t\tsegments,\n\t\t\t\tidentity: database.info,')
    text = replace(text, 'const startIndex = before.startIndex ??', 'const { segments } = before;\n\tconst startIndex = before.startIndex ??')
    text = replace(text, 'roots.push(path.join(directories.profile, "antigravity-acp"));', '''roots.push(path.join(directories.profile, "antigravity-acp"));
		const slots = path.join(directories.profile, "sessions");
		const names = yield* fileSystem.readDirectory(slots).pipe(orElseSucceed(() => []));
		for (const name of names.filter((name) => t3AntigravitySlotId.test(name))) {
			const root = path.join(slots, name, "conversations");
			if (yield* fileSystem.exists(root).pipe(orElseSucceed(() => false))) roots.push(root);
		}''')

    text = replace(text, 'runtimeHarness: "Antigravity",', 'runtimeHarness: "Antigravity",\n\t\tantigravitySessionIsolation: true,')
    text = replace(text, 'resumeMethod: "resume",\n\t\tcancelBehavior: "wait-for-prompt",',
                   'resumeMethod: input.loadAntigravitySnapshot ? "load" : "resume",\n\t\tcancelBehavior: "wait-for-prompt",')
    text = replace(text, 'fn("AntigravityDriver.prepareSpawn")(function* (cwd, baseEnv)', 'fn("AntigravityDriver.prepareSpawn")(function* (cwd, baseEnv, slotOptions)')
    text = replace(text, '''return {
				executable,
				spawn: buildAntigravityAcpSpawnInput({''', '''const slot = slotOptions === undefined ? undefined : yield* tryPromise({
				try: () => t3AntigravityPrepareSlot(profile, slotOptions.resumeSessionId, slotOptions.disposable),
				catch: (cause) => new ProviderSetupError({
					instanceId, operation: "start", detail: "Could not prepare isolated Antigravity session storage.", cause
				})
			});
			if (slot !== undefined) yield* addFinalizer$1(() =>
				slotOptions.disposable || !slot.bound
					? fileSystem.remove(slot.directory, { recursive: true, force: true }).pipe(ignore)
					: void_);
			return {
				executable,
				slot,
				spawn: buildAntigravityAcpSpawnInput({
					appDataDir: slot?.appDataDir,''')
    text = replace(text, 'const { processEnvironment: threadEnvironment, ...runtimeInput } = input;', 'const { processEnvironment: threadEnvironment, disposable = false, ...runtimeInput } = input;')
    text = replace(text, '''const { executable, spawn } = yield* prepareSpawn(runtimeInput.cwd, threadEnvironment === void 0 ? processEnvironment : {
				...processEnvironment,
				...threadEnvironment
			});''', '''const { executable, spawn, slot } = yield* prepareSpawn(runtimeInput.cwd, threadEnvironment === void 0 ? processEnvironment : {
				...processEnvironment,
				...threadEnvironment
			}, { resumeSessionId: runtimeInput.resumeSessionId, disposable });''')
    text = replace(text, '''return yield* runtime.start();
			});
			return {
				...runtime,
				setMode:''', '''const started = yield* runtime.start();
				if (!disposable) yield* tryPromise({
					try: async () => {
						await t3AntigravityBind(slot.root, started.sessionId, slot.slot);
						slot.bound = true;
					},
					catch: (cause) => new AcpTransportError({ detail: "Could not save the Antigravity session slot.", cause })
				});
				return started;
			});
			return {
				...runtime,
				setMode:''')
    text = replace(text, '''const runtime = yield* makeRuntime({
				cwd,
				mcpServers: [],
				...input.onAuthorizationUrl''', '''const runtime = yield* makeRuntime({
				cwd,
				disposable: true,
				mcpServers: [],
				...input.onAuthorizationUrl''')
    return replace(text, '''makeRuntime: (cwd) => makeRuntime({
				cwd,
				mcpServers: []''', '''makeRuntime: (cwd) => makeRuntime({
				cwd,
				disposable: true,
				mcpServers: []''')


def patch_runtime(text):
    text = replace(text, 'const spawnAcpRuntime = fnUntraced(function* (threadId, resumeSessionId)', 'const spawnAcpRuntime = fnUntraced(function* (threadId, resumeSessionId, loadAntigravitySnapshot)')
    text = replace(text, 'flavor.makeRuntime(makeRuntimeInput(runtimeGeneration, openAgentRequests, mcpContext, resumeSessionId))',
                   'flavor.makeRuntime({ ...makeRuntimeInput(runtimeGeneration, openAgentRequests, mcpContext, resumeSessionId), loadAntigravitySnapshot })')
    text = replace(text, 'const startAcpRuntime = fnUntraced(function* (threadId, resumeSessionId)', 'const startAcpRuntime = fnUntraced(function* (threadId, resumeSessionId, loadAntigravitySnapshot)')
    text = replace(text, 'yield* spawnAcpRuntime(threadId, resumeSessionId);', 'yield* spawnAcpRuntime(threadId, resumeSessionId, loadAntigravitySnapshot);')
    text = replace(text, '''const canLoadSession = started.initializeResult.agentCapabilities?.loadSession === true;''', '''if (flavor.antigravitySessionIsolation) {
				capabilities.threads.canForkThread = false;
				capabilities.threads.canForkFromTurn = false;
			}
			const canLoadSession = started.initializeResult.agentCapabilities?.loadSession === true;''')
    text = replace(text, '''yield* reportStartupPhase("resume");
					return canLoadSession ?''', '''yield* reportStartupPhase("resume");
					if (flavor.antigravitySessionIsolation) {
						yield* set$2(activeSessionId, null);
						return yield* startAcpRuntime(threadId, sessionId);
					}
					return canLoadSession ?''')
    # Isolated activation will start in the destination slot; skip the empty
    # bootstrap process that other ACP providers use when recovering a runtime.
    text = replace(text, 'yield* restartAcpRuntime(threadId);\n\t\t\t\tyield* set$2(runtimeRestartRequired, false);',
                   'if (!flavor.antigravitySessionIsolation) yield* restartAcpRuntime(threadId);\n\t\t\t\tyield* set$2(runtimeRestartRequired, false);')
    text = replace(text, '''const activated = yield* runtime.loadSession(sessionId, acpMcpActivation(mcpContext)).pipe(onError(() => set$2(loadingSessionId, null)));''', '''if (flavor.antigravitySessionIsolation) {
								if ((yield* get$2(activeTurn)) !== null) return yield* new ProviderAdapterProtocolError({
									driver, detail: "An Antigravity turn is already active in this runtime."
								});
								yield* set$2(activeSessionId, null);
							}
							const activated = flavor.antigravitySessionIsolation
								? yield* startAcpRuntime(snapshotInput.providerThread.appThreadId, sessionId, true)
								: yield* runtime.loadSession(sessionId, acpMcpActivation(mcpContext)).pipe(onError(() => set$2(loadingSessionId, null)));''')
    return text


def main():
    archive, helper_path, asar_api = map(Path, sys.argv[1:])
    api = runpy.run_path(str(asar_api))
    original = archive.read_bytes()
    header, _, payload_offset = api["read_header"](original)
    dist = api["entry"](header, ("apps", "server", "dist"))["files"]
    payload = original[payload_offset:]
    for prefix, marker, patch in (
        ("server-", b"AntigravityDriver.prepareSpawn", lambda text: patch_server(text, helper_path.read_text())),
        ("runtimeLayer-", b"AcpAdapterV2.openSession", patch_runtime),
    ):
        matches = []
        for name, item in dist.items():
            if not name.startswith(prefix) or not name.endswith(".mjs"):
                continue
            start = int(item["offset"])
            if marker in payload[start:start + item["size"]]:
                matches.append(name)
        if len(matches) != 1:
            raise SystemExit(f"Antigravity isolation bundle entry changed: {prefix}")
        item = dist[matches[0]]
        start = int(item["offset"])
        data = patch(payload[start:start + item["size"]].decode()).encode()
        payload = api["payload_patch"](payload, item, data)
    archive.write_bytes(api["write_header"](header) + payload)
    print("Antigravity ACP per-session storage patched")


if __name__ == "__main__":
    main()
