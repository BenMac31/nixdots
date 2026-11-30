// Linux backport of T3 Code #43675. Slot names and the native ID index match
// upstream so the next T3 build can open conversations created here.
const t3AntigravityShared = "antigravity-acp";
const t3AntigravityNativeId = /^[A-Za-z0-9-]{1,64}$/;
const t3AntigravitySlotId = /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i;

async function t3AntigravityPrivateDir(directory) {
  await NodeFSP.mkdir(directory, { recursive: true, mode: 0o700 });
  if (!(await NodeFSP.lstat(directory)).isDirectory()) {
    throw new Error("Expected a private Antigravity directory");
  }
}

async function t3AntigravitySlot(profile, nativeId) {
  if (!t3AntigravityNativeId.test(nativeId ?? "")) return undefined;
  const index = await antigravityManagedPath(profile, ["session-slots", nativeId], "file");
  if (!index || index.info.size > 128) return undefined;
  const handle = await NodeFSP.open(index.path, NodeFS.constants.O_RDONLY | NodeFS.constants.O_NOFOLLOW);
  try {
    const slot = (await handle.readFile("utf8")).trim();
    if (t3AntigravitySlotId.test(slot) &&
        await antigravityManagedPath(profile, ["sessions", slot], "directory")) return slot;
  } finally {
    await handle.close();
  }
}

async function t3AntigravityDataSegments(profile, nativeId) {
  const slot = await t3AntigravitySlot(profile, nativeId);
  return slot ? ["sessions", slot] : [t3AntigravityShared];
}

async function t3AntigravityReaderRoot(profileDirectory, nativeId) {
  const profile = await antigravityProfileRoot(profileDirectory);
  if (profile === undefined) return undefined;
  return (await antigravityManagedPath(profile, await t3AntigravityDataSegments(profile, nativeId), "directory"))?.path;
}

async function t3AntigravityRealConversationFiles(profile, target, id) {
  const database = await antigravityManagedPath(profile, [t3AntigravityShared, "conversations", id + ".db"], "file");
  if (!database) return false;
  await t3AntigravityPrivateDir(NodePath.join(target, "conversations"));
  const copy = NodePath.join(target, "conversations", id + ".db");
  // SQLite takes a consistent snapshot including committed WAL rows.
  const source = new NodeSqlite.DatabaseSync(database.path, { readOnly: true });
  try {
    await NodeSqlite.backup(source, copy);
  } finally {
    source.close();
  }
  await NodeFSP.chmod(copy, 0o600);
  await NodeFSP.utimes(copy, database.info.atime, database.info.mtime);
  for (const [folder, name] of [["conversations", id + ".meta"], ["annotations", id + ".pbtxt"]]) {
    const entry = await antigravityManagedPath(profile, [t3AntigravityShared, folder, name], "file");
    if (!entry) continue;
    await t3AntigravityPrivateDir(NodePath.join(target, folder));
    await NodeFSP.copyFile(entry.path, NodePath.join(target, folder, name), NodeFS.constants.COPYFILE_EXCL);
  }
  return true;
}

async function t3AntigravityCopyBrain(profile, target, id) {
  const brain = await antigravityManagedPath(profile, [t3AntigravityShared, "brain", id], "directory");
  if (!brain) return;
  await t3AntigravityPrivateDir(NodePath.join(target, "brain"));
  await NodeFSP.cp(brain.path, NodePath.join(target, "brain", id), {
    recursive: true,
    filter: async (entry) => {
      const info = await NodeFSP.lstat(entry);
      return info.isDirectory() || info.isFile();
    },
  });
}

async function t3AntigravityMigrate(profile, target, id) {
  if (!await t3AntigravityRealConversationFiles(profile, target, id)) return false;
  await t3AntigravityCopyBrain(profile, target, id);
  const copied = new NodeSqlite.DatabaseSync(NodePath.join(target, "conversations", id + ".db"), { readOnly: true });
  const children = new Set();
  try {
    const rows = copied.prepare("SELECT step_payload FROM steps WHERE step_type = ? AND step_format = 0 AND length(step_payload) <= ? LIMIT ?")
      .all(INVOKE_SUBAGENT_STEP_TYPE, MAX_STEP_BYTES, MAX_INVOKE_ROWS);
    for (const row of rows) {
      const payload = payloadOf(row);
      const record = payload && decodeInvokeRecord(payload);
      for (const child of record?.children ?? []) children.add(child.conversationId);
    }
  } finally {
    copied.close();
  }
  const detached = await antigravityManagedPath(
    profile, [t3AntigravityShared, "brain", id, ".system_generated", "subagents"], "directory",
  );
  if (detached) {
    for (const item of await NodeFSP.readdir(detached.path, { withFileTypes: true })) {
      const child = item.name.slice(0, -5);
      if (item.isFile() && item.name.endsWith(".json")) children.add(child);
    }
  }
  for (const child of children) {
    if (child !== id && t3AntigravityNativeId.test(child ?? "")) await t3AntigravityCopyBrain(profile, target, child);
  }
  return true;
}

async function t3AntigravityBind(profile, nativeId, slot) {
  if (!t3AntigravityNativeId.test(nativeId)) throw new Error("Invalid Antigravity native session ID");
  const index = NodePath.join(profile, "session-slots");
  await t3AntigravityPrivateDir(index);
  const temp = NodePath.join(index, "." + NodeCrypto.randomUUID());
  try {
    await NodeFSP.writeFile(temp, slot + "\n", { flag: "wx", mode: 0o600 });
    try {
      await NodeFSP.link(temp, NodePath.join(index, nativeId));
    } catch (error) {
      if (error.code !== "EEXIST" || await t3AntigravitySlot(profile, nativeId) !== slot) throw error;
    }
  } finally {
    await NodeFSP.rm(temp, { force: true });
  }
}

async function t3AntigravityLink(source, target) {
  try {
    await NodeFSP.symlink(source, target);
  } catch (error) {
    if (error.code !== "EEXIST" || await NodeFSP.readlink(target).catch(() => undefined) !== source) throw error;
  }
}

async function t3AntigravityPrepareSlot(profile, nativeId, disposable) {
  const root = await NodeFSP.realpath(profile.geminiHome);
  const shared = NodePath.join(root, t3AntigravityShared);
  const existing = await t3AntigravitySlot(root, nativeId);
  const slot = existing ?? NodeCrypto.randomUUID();
  const kind = disposable ? "disposable" : "sessions";
  const appDataDir = kind + "/" + slot;
  const directory = NodePath.join(root, kind, slot);
  await t3AntigravityPrivateDir(NodePath.dirname(directory));
  await t3AntigravityPrivateDir(directory);
  try {
    await NodeFSP.copyFile(NodePath.join(shared, "settings.json"), NodePath.join(directory, "settings.json"));
    for (const name of ["acp_token.json", "antigravity-oauth-token", "mcp_oauth_tokens.json"]) {
      await t3AntigravityLink(NodePath.join(shared, name), NodePath.join(directory, name));
    }
    await t3AntigravityPrivateDir(NodePath.join(shared, "plugin_data"));
    await t3AntigravityLink(NodePath.join(shared, "plugin_data"), NodePath.join(directory, "plugin_data"));
    const migrated = existing === undefined && !disposable &&
      t3AntigravityNativeId.test(nativeId ?? "") && await t3AntigravityMigrate(root, directory, nativeId);
    if (migrated) await t3AntigravityBind(root, nativeId, slot);
    // A resumed session is loaded explicitly over ACP. Leave interrupted-run
    // summaries behind so agy doesn't also start it via startup recovery.
    if (existing !== undefined) {
      for (const name of ["jetbox_summaries_proto.pb", "conversation_summaries.db",
        "conversation_summaries.db-wal", "conversation_summaries.db-shm", "conversation_summaries.db-journal"]) {
        await NodeFSP.rm(NodePath.join(directory, name), { force: true });
      }
      const cache = await antigravityManagedPath(directory, ["cache", "conversation_metadata.json"], "file");
      if (cache) await NodeFSP.rm(cache.path, { force: true });
    }
    return { root, slot, appDataDir, directory, bound: existing !== undefined || migrated };
  } catch (error) {
    if (existing === undefined) await NodeFSP.rm(directory, { recursive: true, force: true });
    throw error;
  }
}
