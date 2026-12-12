/* ---------------------------------------------------------------------------
 * T3 Code - Unified Thread Attention Runtime (Priority, Critical Alerts,
 * Background Agents, When Clear, KPI Gate, and Todo Sync).
 *
 * Polls local telemetry-enricher (http://127.0.0.1:5601/api/thread-attention/state)
 * every 5s and exposes `window.__t3Attention` (plus legacy aliases `__t3KpiGate`
 * and `__t3IdleOnly`) for the sidebar hook and `telemetry-hook.js`.
 *
 * Runtime escape hatches (no rebuild needed):
 *   localStorage['t3code:thread-attention'] = 'off'  -> disable everything
 *   localStorage['t3code:kpi-gate'] = 'off'          -> disable After KPI shelf
 *   localStorage['t3code:sidebar-idle-only'] = 'off' -> disable When clear shelf
 * ------------------------------------------------------------------------- */
(() => {
  "use strict";

  if (typeof window === "undefined") return;
  if (window.__t3Attention) return;

  const ATTN_BASE = "http://127.0.0.1:5601/api/thread-attention";
  const KPI_BASE = "http://127.0.0.1:5601/api/kpi-gate";

  const OFF_KEY = "t3code:thread-attention";
  const KPI_OFF_KEY = "t3code:kpi-gate";
  const IDLE_OFF_KEY = "t3code:sidebar-idle-only";
  const CACHE_KEY = "t3code:thread-attention:cache";
  const LEGACY_IDLE_KEY = "t3code:sidebar-idle-only:threads";
  const LEGACY_IDLE_MIGRATED_KEY = "t3code:thread-attention:idle-migrated";
  const KPI_EXP_KEY = "t3code:sidebar:kpi-gate-expanded";
  const IDLE_EXP_KEY = "t3code:sidebar:idle-only-expanded";

  const REMINDER_INTERVAL_MS = 15_000;
  const MAX_RING_DURATION_MS = 45_000;

  const JUMP_SLOTS = [
    { code: "KeyZ", label: "Z" },
    { code: "KeyX", label: "X" },
    { code: "KeyC", label: "C" },
    { code: "KeyV", label: "V" },
    { code: "KeyB", label: "B" },
    { code: "KeyN", label: "N" },
    { code: "KeyM", label: "M" },
  ];

  // ---- Storage helpers ----
  function lsGet(key) {
    try {
      return typeof localStorage !== "undefined" ? localStorage.getItem(key) : null;
    } catch {
      return null;
    }
  }
  function lsSet(key, val) {
    try {
      if (typeof localStorage !== "undefined") localStorage.setItem(key, val);
    } catch {}
  }

  function isAllOff() {
    return lsGet(OFF_KEY) === "off";
  }
  function isKpiOff() {
    return isAllOff() || lsGet(KPI_OFF_KEY) === "off";
  }
  function isIdleOff() {
    return isAllOff() || lsGet(IDLE_OFF_KEY) === "off";
  }

  // ---- Reactive store ----
  const listeners = new Set();
  let version = 0;
  let sidebarView = "threads"; // "threads" | "background-agents"
  let pollPromise = null;
  let pollTimer = null;
  let clsTimer = null;
  let expTimer = null;
  let menuEl = null;
  let menuCleanup = null;
  const sentMeta = new Map();
  const pendingCls = new Map();

  let st = {
    kpi: {
      unlocked: false,
      available: false,
      date: "",
      items: [],
      manual_unlock: null,
      checkin_url: "https://xiaserver.prairiedog-galaxy.ts.net/checkin",
    },
    effective: {},
    attention: {},
    todosByThread: {},
  };

  try {
    const raw = lsGet(CACHE_KEY);
    if (raw) {
      const p = JSON.parse(raw);
      if (p && typeof p === "object") {
        st = {
          kpi: p.kpi && typeof p.kpi === "object" ? p.kpi : st.kpi,
          effective: p.effective && typeof p.effective === "object" ? p.effective : {},
          attention: p.attention && typeof p.attention === "object" ? p.attention : {},
          todosByThread: p.todosByThread && typeof p.todosByThread === "object" ? p.todosByThread : {},
        };
      }
    }
  } catch {}

  function saveCache() {
    try {
      lsSet(CACHE_KEY, JSON.stringify(st));
    } catch {}
  }

  function notify() {
    version++;
    for (const fn of listeners) {
      try {
        fn();
      } catch {}
    }
    scheduleRowSync();
  }

  // ---- Critical Priority Audio Chime (45s cap, 15s reminders, dismissable) ----
  let audioCtx = null;
  let activeOscs = [];
  let seededCritical = false;
  const seenTriggeredAt = new Map(); // threadId -> triggeredAt
  const ringingDeadlines = new Map(); // threadId -> epoch ms deadline
  const openNotifications = new Map(); // threadId -> Notification
  let reminderTimer = null;

  function ensureAudioContext() {
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return null;
      if (!audioCtx) audioCtx = new Ctx();
      if (audioCtx.state === "suspended") {
        void audioCtx.resume().catch(() => {});
      }
      return audioCtx;
    } catch {
      return null;
    }
  }

  function stopChimeNodes() {
    for (const osc of activeOscs) {
      try {
        osc.stop();
        osc.disconnect();
      } catch {}
    }
    activeOscs = [];
  }

  function playCriticalChime() {
    const ctx = ensureAudioContext();
    if (!ctx) return;
    stopChimeNodes();
    const now = ctx.currentTime;
    const notes = [
      { freq: 880, start: 0.0, dur: 0.14 },
      { freq: 1174.66, start: 0.17, dur: 0.18 },
      { freq: 880, start: 0.44, dur: 0.14 },
      { freq: 1174.66, start: 0.61, dur: 0.22 },
    ];
    for (const n of notes) {
      try {
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = "triangle";
        osc.frequency.setValueAtTime(n.freq, now + n.start);
        gain.gain.setValueAtTime(0.0001, now + n.start);
        gain.gain.exponentialRampToValueAtTime(0.14, now + n.start + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + n.start + n.dur);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(now + n.start);
        osc.stop(now + n.start + n.dur + 0.02);
        activeOscs.push(osc);
      } catch {}
    }
  }

  function closeNotification(tid) {
    const n = openNotifications.get(tid);
    if (n) {
      openNotifications.delete(tid);
      try {
        n.close();
      } catch {}
    }
  }

  function pruneExpiredRinging(nowMs) {
    let changed = false;
    for (const [tid, deadline] of [...ringingDeadlines.entries()]) {
      if (nowMs >= deadline) {
        ringingDeadlines.delete(tid);
        changed = true;
      }
    }
    if (ringingDeadlines.size === 0 && reminderTimer) {
      clearInterval(reminderTimer);
      reminderTimer = null;
      stopChimeNodes();
    }
    if (changed) notify();
  }

  function ensureReminderTimer() {
    if (reminderTimer || ringingDeadlines.size === 0) return;
    reminderTimer = setInterval(() => {
      const nowMs = Date.now();
      pruneExpiredRinging(nowMs);
      if (ringingDeadlines.size > 0) {
        playCriticalChime();
      }
    }, REMINDER_INTERVAL_MS);
  }

  function silenceCritical(tid) {
    let changed = false;
    if (tid) {
      if (ringingDeadlines.delete(tid)) changed = true;
      closeNotification(tid);
    } else {
      if (ringingDeadlines.size > 0) {
        ringingDeadlines.clear();
        changed = true;
      }
      for (const key of [...openNotifications.keys()]) closeNotification(key);
    }
    if (ringingDeadlines.size === 0) {
      stopChimeNodes();
      if (reminderTimer) {
        clearInterval(reminderTimer);
        reminderTimer = null;
      }
    }
    if (changed) notify();
  }

  function showCriticalNotification(tid, reason) {
    if (typeof Notification === "undefined" || Notification.permission !== "granted") return;
    if (document.visibilityState === "visible" && document.hasFocus()) return;
    closeNotification(tid);
    try {
      const n = new Notification("T3 Critical Priority", {
        body: reason || "Agent requires immediate attention",
        tag: `t3-critical:${tid}`,
        requireInteraction: true,
      });
      n.onclick = () => {
        closeNotification(tid);
        silenceCritical(tid);
        window.focus();
        try {
          window.desktopBridge?.revealWindow?.().catch(() => {});
        } catch {}
        navigateToThreadId(tid);
      };
      openNotifications.set(tid, n);
    } catch {}
  }

  function reconcileCriticalAlerts(nextAttention) {
    const activeIds = new Set();
    const newlyTriggered = [];
    for (const [tid, entry] of Object.entries(nextAttention || {})) {
      if (entry && entry.priority === "critical") {
        activeIds.add(tid);
        const trig = String(entry.critical?.triggeredAt || entry.updatedAt || "");
        const prev = seenTriggeredAt.get(tid);
        if (seededCritical && trig && prev !== trig) {
          newlyTriggered.push({ tid, reason: String(entry.critical?.reason || "") });
        }
        if (trig) seenTriggeredAt.set(tid, trig);
      }
    }
    for (const tid of [...seenTriggeredAt.keys()]) {
      if (!activeIds.has(tid)) {
        seenTriggeredAt.delete(tid);
        ringingDeadlines.delete(tid);
        closeNotification(tid);
      }
    }
    seededCritical = true;
    if (newlyTriggered.length > 0 && !isAllOff()) {
      const nowMs = Date.now();
      const activeTid = getActiveThreadId();
      let shouldRing = false;
      for (const item of newlyTriggered) {
        if (item.tid !== activeTid || !document.hasFocus()) {
          ringingDeadlines.set(item.tid, nowMs + MAX_RING_DURATION_MS);
          shouldRing = true;
          showCriticalNotification(item.tid, item.reason);
        }
      }
      if (shouldRing) {
        playCriticalChime();
        ensureReminderTimer();
      }
    }
  }

  // ---- KPI Gate helpers (preserved 100% from patch-kpi-gate-sidebar.py) ----
  function activeOverride() {
    const mu = st.kpi?.manual_unlock;
    if (!mu) return null;
    if (mu.expires_at) {
      const t = Date.parse(mu.expires_at);
      if (Number.isFinite(t) && t <= Date.now()) return null;
    }
    return mu;
  }

  function fmtRem(mu) {
    if (!mu) return "";
    if (!mu.expires_at) return "manual";
    const t = Date.parse(mu.expires_at);
    if (!Number.isFinite(t)) return String(mu.remaining_label || mu.label || "on");
    const s = Math.max(0, Math.ceil((t - Date.now()) / 1000));
    if (s < 60) return "<1m";
    const m = Math.ceil(s / 60);
    if (m < 60) return m + "m";
    const h = Math.floor(m / 60);
    const rm = m % 60;
    if (h < 24) return rm ? `${h}h ${rm}m` : `${h}h`;
    const d = Math.floor(h / 24);
    const rh = h % 24;
    return rh ? `${d}d ${rh}h` : `${d}d`;
  }

  function armExpiry() {
    if (expTimer) {
      clearTimeout(expTimer);
      expTimer = null;
    }
    const mu = activeOverride();
    if (!mu || !mu.expires_at) return;
    const t = Date.parse(mu.expires_at);
    if (!Number.isFinite(t)) return;
    const ms = Math.max(250, Math.min(t - Date.now() + 200, 60_000));
    expTimer = setTimeout(() => {
      expTimer = null;
      notify();
      if (!activeOverride()) void poll();
      else armExpiry();
    }, ms);
  }

  function isKpiUnlocked() {
    if (isKpiOff()) return true;
    const k = st.kpi || {};
    if (k.free_for_day || k.free_for_week) return true;
    return activeOverride() !== null;
  }

  function hasManualOverride() {
    return !isKpiOff() && !(st.kpi?.free_for_day || st.kpi?.free_for_week) && activeOverride() !== null;
  }

  function overrideLabel() {
    return fmtRem(activeOverride());
  }

  function overrideTooltip() {
    const mu = activeOverride();
    if (!mu) return "Disable After KPI temporarily";
    return mu.expires_at_pt
      ? `After KPI disabled until ${mu.expires_at_pt} (click to change)`
      : "After KPI disabled until re-enabled (click to change)";
  }

  function progressLabel() {
    const k = st.kpi || {};
    if (isKpiUnlocked()) return "Done";
    const items = Array.isArray(k.items) ? k.items : [];
    if (items.length === 0) return "";
    return items.map((it) => (it.value == null ? "0" : String(it.value)) + "/" + String(it.daily_target ?? "?")).join(" · ");
  }

  function getKpiExpanded() {
    return lsGet(KPI_EXP_KEY) === "true";
  }
  function toggleKpiExpanded() {
    lsSet(KPI_EXP_KEY, getKpiExpanded() ? "false" : "true");
    notify();
  }
  function getIdleExpanded() {
    return lsGet(IDLE_EXP_KEY) === "true";
  }
  function toggleIdleExpanded() {
    lsSet(IDLE_EXP_KEY, getIdleExpanded() ? "false" : "true");
    notify();
  }

  // ---- Entry lookup helpers ----
  function getEntry(tid) {
    if (!tid) return null;
    return st.attention?.[tid] || null;
  }

  function getPriority(tid) {
    return getEntry(tid)?.priority || "normal";
  }

  function isCritical(tid) {
    return getPriority(tid) === "critical";
  }

  function isHigh(tid) {
    return getPriority(tid) === "high";
  }

  function isBackground(tid) {
    return Boolean(getEntry(tid)?.isBackground);
  }

  function getBackgroundOrder(tid) {
    const o = getEntry(tid)?.backgroundOrder;
    return typeof o === "number" ? o : null;
  }

  function isIdleOnly(tid) {
    if (isIdleOff() || !tid) return false;
    return Boolean(getEntry(tid)?.idleOnly);
  }

  function isThreadKpiGated(tid) {
    if (!tid) return false;
    const e = getEntry(tid);
    if (e && typeof e.kpiGated === "boolean") return e.kpiGated;
    return Boolean(st.effective?.[tid]?.gated);
  }

  function shouldSuppressNotification(tid) {
    if (isAllOff() || !tid) return false;
    const e = getEntry(tid);
    if (e) {
      if (e.priority === "critical") return false;
      if (e.isBackground) return true;
      if (!isKpiUnlocked() && e.kpiGated) return true;
      return false;
    }
    return !isKpiUnlocked() && isThreadKpiGated(tid);
  }

  function getTodo(tid) {
    if (!tid) return null;
    return getEntry(tid)?.todo || st.todosByThread?.[tid] || null;
  }

  function metaFor(tid) {
    const e = getEntry(tid);
    const todo = getTodo(tid);
    return {
      priority: e?.priority || "normal",
      priority_source: e?.prioritySource || "default",
      is_background: Boolean(e?.isBackground),
      idle_only: Boolean(e?.idleOnly),
      kpi_verdict: e?.kpiVerdict || st.effective?.[tid]?.verdict || "",
      kpi_gated: isThreadKpiGated(tid),
      todo_id: todo?.id || "",
      todo_priority: todo?.priority || "",
    };
  }

  // ---- Apply state helper ----
  function applyServerState(d) {
    if (!d || typeof d !== "object") return;
    st = {
      kpi: d.kpi && typeof d.kpi === "object" ? d.kpi : st.kpi,
      effective: d.effective && typeof d.effective === "object" ? d.effective : st.effective,
      attention: d.attention && typeof d.attention === "object" ? d.attention : st.attention,
      todosByThread: d.todosByThread && typeof d.todosByThread === "object" ? d.todosByThread : st.todosByThread,
    };
    reconcileCriticalAlerts(st.attention);
    saveCache();
    armExpiry();
    notify();
  }

  // ---- HTTP calls ----
  function poll() {
    if (isAllOff()) return Promise.resolve();
    if (pollPromise) return pollPromise;
    pollPromise = (async () => {
      try {
        const r = await fetch(ATTN_BASE + "/state", { method: "GET", mode: "cors" });
        if (r.ok) {
          applyServerState(await r.json());
        } else {
          // Fallback to legacy /api/kpi-gate/state if enricher hasn't restarted yet
          const r2 = await fetch(KPI_BASE + "/state", { method: "GET", mode: "cors" });
          if (r2.ok) applyServerState(await r2.json());
        }
      } catch {} finally {
        pollPromise = null;
      }
    })();
    return pollPromise;
  }

  async function migrateLegacyIdleOnly() {
    if (lsGet(LEGACY_IDLE_MIGRATED_KEY) === "1") return;
    const raw = lsGet(LEGACY_IDLE_KEY);
    if (!raw) {
      lsSet(LEGACY_IDLE_MIGRATED_KEY, "1");
      return;
    }
    try {
      const arr = JSON.parse(raw);
      if (Array.isArray(arr) && arr.length > 0) {
        const ids = arr
          .filter((x) => typeof x === "string" && x.length > 0)
          .map((k) => {
            const idx = k.lastIndexOf(":");
            return idx >= 0 ? k.slice(idx + 1) : k;
          });
        if (ids.length > 0) {
          const r = await fetch(ATTN_BASE + "/idle-only", {
            method: "POST",
            mode: "cors",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ threadIds: ids, idleOnly: true }),
          });
          if (r.ok) {
            const d = await r.json();
            if (d?.state) applyServerState(d.state);
            lsSet(LEGACY_IDLE_MIGRATED_KEY, "1");
          }
        } else {
          lsSet(LEGACY_IDLE_MIGRATED_KEY, "1");
        }
      } else {
        lsSet(LEGACY_IDLE_MIGRATED_KEY, "1");
      }
    } catch {}
  }

  async function flushCls() {
    clsTimer = null;
    if (isKpiOff() || pendingCls.size === 0) return;
    const batch = [...pendingCls.values()];
    pendingCls.clear();
    try {
      const r = await fetch(KPI_BASE + "/classify", {
        method: "POST",
        mode: "cors",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ threads: batch }),
      });
      if (r.ok) setTimeout(() => void poll(), 1200);
    } catch {}
  }

  function observe(threads) {
    if (isKpiOff() || !Array.isArray(threads)) return;
    let added = false;
    for (const t of threads) {
      if (!t || !t.id) continue;
      const title = String(t.title || "");
      const updated = String(t.latestRun?.completedAt || t.updatedAt || "");
      const sig = title + "|" + updated;
      if (sentMeta.get(t.id) === sig) continue;
      const cur = st.effective?.[t.id];
      if (cur && cur.source === "override") {
        sentMeta.set(t.id, sig);
        continue;
      }
      if (cur && cur.source === "t3-title" && sentMeta.has(t.id)) {
        sentMeta.set(t.id, sig);
        continue;
      }
      sentMeta.set(t.id, sig);
      pendingCls.set(t.id, {
        threadId: t.id,
        environmentId: String(t.environmentId || ""),
        project: String(t.projectTitle || t.projectName || t.projectId || ""),
        title,
        parentThreadId: String(t.parentThreadId || t.lineage?.rootThreadId || ""),
      });
      added = true;
    }
    if (added && !clsTimer) clsTimer = setTimeout(flushCls, 900);
  }

  async function setPriority(tid, priority, opts = {}) {
    if (!tid) return;
    const cur = getEntry(tid) || { priority: "normal", prevPriority: "normal", isBackground: false, backgroundOrder: null, idleOnly: false };
    const next = { ...cur };
    if (priority === "critical") {
      if (cur.priority !== "critical") next.prevPriority = cur.priority;
      next.priority = "critical";
      next.kpiGated = false;
      next.idleOnly = false;
      next.critical = { triggeredAt: new Date().toISOString(), reason: opts.reason || "" };
      if (opts.silent !== true) {
        seenTriggeredAt.set(tid, next.critical.triggeredAt);
      }
    } else if (priority === "clear_critical") {
      next.priority = cur.prevPriority === "high" ? "high" : "normal";
      delete next.critical;
      silenceCritical(tid);
    } else if (priority === "high") {
      next.priority = "high";
      next.prevPriority = "high";
      delete next.critical;
      silenceCritical(tid);
    } else if (priority === "normal") {
      next.priority = "normal";
      next.prevPriority = "normal";
      delete next.critical;
      silenceCritical(tid);
    }
    if (typeof opts.background === "boolean") {
      next.isBackground = opts.background;
      next.backgroundOrder = opts.background ? (cur.backgroundOrder ?? Date.now()) : null;
      if (opts.background) next.idleOnly = false;
    }
    st = { ...st, attention: { ...(st.attention || {}), [tid]: next } };
    saveCache();
    notify();

    const body = { threadId: tid, source: opts.source || "manual" };
    if (priority) body.priority = priority;
    if (opts.reason) body.reason = opts.reason;
    if (typeof opts.background === "boolean") body.background = opts.background;
    try {
      const r = await fetch(ATTN_BASE + "/priority", {
        method: "POST",
        mode: "cors",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (r.ok) {
        const d = await r.json();
        if (d?.state) applyServerState(d.state);
      }
    } catch {}
  }

  function toggleHigh(tid) {
    if (!tid) return;
    void setPriority(tid, isHigh(tid) ? "normal" : "high", { source: "manual" });
  }

  function toggleCritical(tid, reason) {
    if (!tid) return;
    if (isCritical(tid)) {
      void setPriority(tid, "clear_critical", { source: "manual" });
    } else {
      void setPriority(tid, "critical", { source: "manual", reason: reason || "Marked critical", silent: true });
    }
  }

  function clearCritical(tid) {
    if (!tid) return;
    void setPriority(tid, "clear_critical", { source: "manual" });
  }

  function toggleBackground(tid) {
    if (!tid) return;
    void setPriority(tid, undefined, { background: !isBackground(tid), source: "manual" });
  }

  async function setIdleOnly(ids, idleOnly) {
    const clean = (Array.isArray(ids) ? ids : [ids]).filter(Boolean);
    if (clean.length === 0) return;
    const attn = { ...(st.attention || {}) };
    for (const tid of clean) {
      attn[tid] = { ...(attn[tid] || { priority: "normal", isBackground: false }), idleOnly: Boolean(idleOnly) };
    }
    st = { ...st, attention: attn };
    saveCache();
    notify();
    try {
      const r = await fetch(ATTN_BASE + "/idle-only", {
        method: "POST",
        mode: "cors",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ threadIds: clean, idleOnly: Boolean(idleOnly) }),
      });
      if (r.ok) {
        const d = await r.json();
        if (d?.state) applyServerState(d.state);
      }
    } catch {}
  }

  function toggleIdleOnly(tid) {
    if (!tid) return;
    void setIdleOnly([tid], !isIdleOnly(tid));
  }

  async function overrideKpi(ids, verdict, note = "") {
    const clean = (Array.isArray(ids) ? ids : [ids]).filter(Boolean);
    if (clean.length === 0) return;
    const eff = { ...(st.effective || {}) };
    const attn = { ...(st.attention || {}) };
    for (const id of clean) {
      if (verdict === "clear") {
        delete eff[id];
      } else {
        eff[id] = {
          verdict,
          gated: verdict === "gate_defer",
          reason: note || "Manual override",
          source: "override",
          updatedAt: new Date().toISOString(),
        };
      }
      if (attn[id]) {
        attn[id] = { ...attn[id], kpiGated: verdict === "gate_defer" && attn[id].priority !== "critical" };
      }
    }
    st = { ...st, effective: eff, attention: attn };
    saveCache();
    notify();
    try {
      const r = await fetch(KPI_BASE + "/override", {
        method: "POST",
        mode: "cors",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ threadIds: clean, verdict, note }),
      });
      if (r.ok) void poll();
    } catch {}
  }

  async function unlockKpi(duration, reason = "") {
    try {
      const r = await fetch(KPI_BASE + "/unlock", {
        method: "POST",
        mode: "cors",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ duration: String(duration || "1h"), reason: String(reason || "") }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) return { ok: false, error: String(d.error || `Failed (${r.status})`) };
      void poll();
      return { ok: true, unlock: d.unlock || null };
    } catch (err) {
      return { ok: false, error: String(err?.message || "Offline") };
    }
  }

  async function lockKpi() {
    const k = { ...(st.kpi || {}) };
    k.manual_unlock = null;
    k.unlocked = Boolean(k.free_for_day || k.free_for_week);
    st = { ...st, kpi: k };
    saveCache();
    armExpiry();
    notify();
    try {
      const r = await fetch(KPI_BASE + "/lock", {
        method: "POST",
        mode: "cors",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      if (r.ok) void poll();
    } catch {}
  }

  // ---- Timed "After KPI" pause popover menu ----
  function closeMenu() {
    if (menuCleanup) {
      try {
        menuCleanup();
      } catch {}
      menuCleanup = null;
    }
    if (menuEl) {
      try {
        menuEl.remove();
      } catch {}
      menuEl = null;
    }
  }

  function openMenu(ev) {
    if (typeof document === "undefined") return;
    closeMenu();
    const rect = ev?.currentTarget?.getBoundingClientRect?.();
    const x = ev?.clientX || (rect ? rect.left : 24);
    const y = ev?.clientY || (rect ? rect.top : 200);
    const el = document.createElement("div");
    el.id = "__t3KpiMenu";
    el.setAttribute("role", "menu");
    el.style.cssText =
      "position:fixed;z-index:99999;min-width:210px;padding:4px;border-radius:8px;border:1px solid var(--border,rgba(255,255,255,.14));background:var(--popover,#18181b);color:var(--popover-foreground,#f4f4f5);box-shadow:0 10px 30px rgba(0,0,0,.38);font-family:var(--font-sans,inherit);font-size:12px;line-height:1.35;user-select:none";
    const mkHdr = (txt) => {
      const h = document.createElement("div");
      h.textContent = txt;
      h.style.cssText = "padding:5px 8px 4px;font-size:10px;font-weight:600;letter-spacing:.04em;text-transform:uppercase;opacity:.6";
      return h;
    };
    const mkSep = () => {
      const s = document.createElement("div");
      s.style.cssText = "height:1px;margin:4px 0;background:var(--border,rgba(255,255,255,.1))";
      return s;
    };
    const mkBtn = (lbl, hint, onClick, accent = false) => {
      const b = document.createElement("button");
      b.type = "button";
      b.setAttribute("role", "menuitem");
      b.style.cssText = `display:flex;width:100%;align-items:center;justify-content:space-between;gap:12px;padding:5px 8px;border:0;border-radius:5px;background:transparent;color:${accent ? "var(--primary,#60a5fa)" : "inherit"};font:inherit;text-align:left;cursor:pointer`;
      b.onmouseenter = () => {
        b.style.background = "var(--accent,rgba(255,255,255,.09))";
      };
      b.onmouseleave = () => {
        b.style.background = "transparent";
      };
      const s1 = document.createElement("span");
      s1.textContent = lbl;
      b.appendChild(s1);
      if (hint) {
        const s2 = document.createElement("span");
        s2.textContent = hint;
        s2.style.cssText = "font-size:11px;opacity:.55;font-variant-numeric:tabular-nums";
        b.appendChild(s2);
      }
      b.onclick = (e) => {
        e.stopPropagation();
        onClick();
      };
      return b;
    };
    const mu = activeOverride();
    if (mu) {
      el.appendChild(mkHdr(mu.expires_at_pt ? `Off until ${mu.expires_at_pt}` : "After KPI disabled"));
      el.appendChild(
        mkBtn(
          "Resume After KPI",
          "",
          () => {
            closeMenu();
            void lockKpi();
          },
          true
        )
      );
      el.appendChild(mkSep());
    }
    el.appendChild(mkHdr(mu ? "Change duration" : "Disable After KPI"));
    for (const [dur, lbl, hint] of [
      ["30m", "30 minutes", "30m"],
      ["1h", "1 hour", "1h"],
      ["2h", "2 hours", "2h"],
      ["4h", "4 hours", "4h"],
      ["today", "Rest of today", "EOD"],
      ["1d", "1 day", "24h"],
      ["3d", "3 days", "3d"],
      ["1w", "1 week", "7d"],
      ["forever", "Until re-enabled", "manual"],
    ]) {
      el.appendChild(
        mkBtn(lbl, hint, () => {
          closeMenu();
          void unlockKpi(dur, `T3 sidebar (${dur})`);
        })
      );
    }
    el.appendChild(mkSep());
    const form = document.createElement("form");
    form.style.cssText = "display:flex;gap:4px;padding:3px 4px 2px";
    const inp = document.createElement("input");
    inp.type = "text";
    inp.placeholder = "Custom (90m, 2d, 5pm)";
    inp.style.cssText =
      "flex:1;min-width:0;padding:4px 6px;border-radius:5px;border:1px solid var(--border,rgba(255,255,255,.16));background:var(--background,rgba(0,0,0,.22));color:inherit;font:inherit;font-size:11px;outline:none";
    const go = document.createElement("button");
    go.type = "submit";
    go.textContent = "Set";
    go.style.cssText =
      "padding:4px 8px;border-radius:5px;border:1px solid var(--border,rgba(255,255,255,.16));background:var(--secondary,rgba(255,255,255,.08));color:inherit;font:inherit;font-size:11px;cursor:pointer";
    const errEl = document.createElement("div");
    errEl.style.cssText = "display:none;padding:2px 6px 4px;font-size:10px;color:var(--destructive,#f87171)";
    form.onsubmit = async (e) => {
      e.preventDefault();
      const val = inp.value.trim();
      if (!val) return;
      errEl.style.display = "none";
      const res = await unlockKpi(val, `T3 sidebar (${val})`);
      if (res && res.ok) closeMenu();
      else {
        errEl.textContent = res?.error || "Invalid duration";
        errEl.style.display = "block";
      }
    };
    form.appendChild(inp);
    form.appendChild(go);
    el.appendChild(form);
    el.appendChild(errEl);
    document.body.appendChild(el);
    menuEl = el;
    const w = el.offsetWidth || 215;
    const h = el.offsetHeight || 320;
    const vw = window.innerWidth || 1200;
    const vh = window.innerHeight || 800;
    const lx = Math.max(8, Math.min(x, vw - w - 8));
    const ly = y + h + 8 > vh ? Math.max(8, y - h - 6) : Math.max(8, y + 4);
    el.style.left = lx + "px";
    el.style.top = ly + "px";
    const onDown = (e) => {
      if (menuEl && !menuEl.contains(e.target)) closeMenu();
    };
    const onKey = (e) => {
      if (e.key === "Escape") closeMenu();
    };
    setTimeout(() => {
      document.addEventListener("pointerdown", onDown, true);
      document.addEventListener("keydown", onKey, true);
      window.addEventListener("blur", closeMenu);
    }, 0);
    menuCleanup = () => {
      document.removeEventListener("pointerdown", onDown, true);
      document.removeEventListener("keydown", onKey, true);
      window.removeEventListener("blur", closeMenu);
    };
  }

  // ---- Unified Deterministic Sidebar Partitioning ----
  function promoteHigh(list) {
    if (!Array.isArray(list) || list.length <= 1) return list || [];
    const high = [];
    const normal = [];
    for (const t of list) {
      if (t && isHigh(t.id)) high.push(t);
      else normal.push(t);
    }
    return high.length > 0 ? [...high, ...normal] : list;
  }

  let lastBackgroundThreads = [];

  function partition(input) {
    const pinnedIn = input.pinnedThreads || [];
    const activeIn = input.activeThreads || [];
    const workingIn = input.workingThreads || [];
    const snoozedIn = input.snoozedThreads || [];
    const settledIn = input.settledThreads || [];
    const visibleIn = input.visibleThreads || [...pinnedIn, ...activeIn, ...workingIn, ...snoozedIn, ...settledIn];
    const isWorkingFn = typeof input.isWorkingFn === "function" ? input.isWorkingFn : () => false;

    if (isAllOff()) {
      lastBackgroundThreads = [];
      return {
        criticalThreads: [],
        backgroundThreads: [],
        pinnedThreads: pinnedIn,
        activeThreads: activeIn,
        workingThreads: workingIn,
        snoozedThreads: snoozedIn,
        settledThreads: settledIn,
        idleDeferredThreads: [],
        kpiDeferredThreads: [],
        hasCriticalBackground: false,
      };
    }

    // Observe active + working threads for KPI fallback classification.
    observe([...activeIn, ...workingIn]);

    // 1. Extract Critical threads across ALL visible threads (punches through Background, Pinned, KPI, When clear).
    const seenCrit = new Set();
    const criticalThreads = [];
    for (const t of visibleIn) {
      if (t && isCritical(t.id) && !seenCrit.has(t.id)) {
        seenCrit.add(t.id);
        criticalThreads.push(t);
      }
    }
    criticalThreads.sort((a, b) => {
      const ta = String(getEntry(a.id)?.critical?.triggeredAt || "");
      const tb = String(getEntry(b.id)?.critical?.triggeredAt || "");
      return tb.localeCompare(ta);
    });
    const critSet = new Set(criticalThreads.map((t) => t.id));

    // 2. Extract Background Agents across ALL visible threads (stable order by backgroundOrder).
    const seenBg = new Set();
    const bgAll = [];
    let hasCriticalBackground = false;
    for (const t of visibleIn) {
      if (t && isBackground(t.id) && !seenBg.has(t.id)) {
        seenBg.add(t.id);
        if (critSet.has(t.id)) hasCriticalBackground = true;
        bgAll.push(t);
      }
    }
    bgAll.sort((a, b) => {
      const oa = getBackgroundOrder(a.id) ?? Number.MAX_SAFE_INTEGER;
      const ob = getBackgroundOrder(b.id) ?? Number.MAX_SAFE_INTEGER;
      return oa - ob || String(a.createdAt || "").localeCompare(String(b.createdAt || ""));
    });
    lastBackgroundThreads = bgAll;
    const bgSet = new Set(bgAll.map((t) => t.id));

    const excludeMain = (t) => !t || critSet.has(t.id) || bgSet.has(t.id);

    const pinnedThreads = pinnedIn.filter((t) => !excludeMain(t));
    const workingThreads = promoteHigh(workingIn.filter((t) => !excludeMain(t)));
    const snoozedThreads = snoozedIn.filter((t) => !excludeMain(t));
    const settledThreads = settledIn.filter((t) => !excludeMain(t));

    // 3. Active inbox: apply After KPI gate (Critical + P0 already have kpiGated === false from controller).
    let activeCandidates = activeIn.filter((t) => !excludeMain(t));
    let kpiDeferredThreads = [];
    if (!isKpiOff() && !isKpiUnlocked()) {
      const keep = [];
      for (const t of activeCandidates) {
        if (isThreadKpiGated(t.id) && !isWorkingFn(t)) {
          kpiDeferredThreads.push(t);
        } else {
          keep.push(t);
        }
      }
      activeCandidates = keep;
      kpiDeferredThreads = promoteHigh(kpiDeferredThreads);
    }

    // 4. Apply "When clear" (idle-only): hide marked threads while any non-marked active thread exists.
    let idleDeferredThreads = [];
    if (!isIdleOff() && activeCandidates.length > 0) {
      const nonIdle = [];
      const idle = [];
      for (const t of activeCandidates) {
        if (isIdleOnly(t.id)) idle.push(t);
        else nonIdle.push(t);
      }
      if (idle.length > 0 && nonIdle.length > 0) {
        activeCandidates = nonIdle;
        idleDeferredThreads = promoteHigh(idle);
      }
    }

    // 5. Float High Priority above Normal while preserving FIFO within each tier.
    const activeThreads = promoteHigh(activeCandidates);

    return {
      criticalThreads,
      backgroundThreads: bgAll,
      pinnedThreads,
      activeThreads,
      workingThreads,
      snoozedThreads,
      settledThreads,
      idleDeferredThreads,
      kpiDeferredThreads,
      hasCriticalBackground,
    };
  }

  // ---- Navigation bridge + Global Shortcuts ----
  let navBridge = null; // { getActiveThreadId, navigateToThread }

  function bindNavigation(bridge) {
    navBridge = bridge;
  }

  function getActiveThreadId() {
    if (navBridge?.getActiveThreadId) {
      const id = navBridge.getActiveThreadId();
      if (id) return id;
    }
    const path = (window.location?.pathname || "") + (window.location?.hash || "");
    const m = path.match(/\/threads\/[^/?#]+\/([^/?#]+)/);
    if (m) return decodeURIComponent(m[1]);
    const segs = path.replace(/^#/, "").split(/[?#]/)[0].split("/").filter(Boolean);
    if (segs.length >= 2) return decodeURIComponent(segs[1]);
    return "";
  }

  function navigateToThread(thread) {
    if (!thread) return false;
    silenceCritical(thread.id);
    if (navBridge?.navigateToThread) {
      navBridge.navigateToThread(thread);
      return true;
    }
    return false;
  }

  function navigateToThreadId(tid) {
    if (!tid) return false;
    const found = lastBackgroundThreads.find((t) => t.id === tid);
    if (found && navBridge?.navigateToThread) {
      navBridge.navigateToThread(found);
      return true;
    }
    if (navBridge?.navigateToThreadId) {
      navBridge.navigateToThreadId(tid);
      return true;
    }
    return false;
  }

  function setSidebarView(view) {
    const next = view === "background-agents" ? "background-agents" : "threads";
    if (sidebarView !== next) {
      sidebarView = next;
      notify();
    }
    return sidebarView;
  }

  function toggleSidebarView() {
    return setSidebarView(sidebarView === "background-agents" ? "threads" : "background-agents");
  }

  function isEditableTarget(target) {
    if (!target || typeof target.closest !== "function") return false;
    return Boolean(target.closest("input, textarea, select, [contenteditable='true'], .composer-tiptap, .xterm"));
  }

  let altShiftArmed = false;

  function installShortcuts() {
    const onPointerDown = () => ensureAudioContext();
    const onKeyDown = (e) => {
      ensureAudioContext();
      if (isAllOff() || e.isComposing || e.keyCode === 229) return;

      // Bare Alt+Shift arming (disarms if any non-modifier key is pressed while held)
      if (e.key === "Alt" || e.key === "Shift") {
        altShiftArmed = Boolean(e.altKey && e.shiftKey && !e.ctrlKey && !e.metaKey);
        return;
      }
      altShiftArmed = false;

      // Alt+Z..M direct jump to Background Agents slots 1..7
      if (e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey) {
        const slotIdx = JUMP_SLOTS.findIndex((s) => s.code === e.code);
        if (slotIdx >= 0 && lastBackgroundThreads[slotIdx]) {
          e.preventDefault();
          e.stopPropagation();
          navigateToThread(lastBackgroundThreads[slotIdx]);
          return;
        }
        // Alt+I -> toggle High Priority on active thread
        if (e.code === "KeyI" && !isEditableTarget(e.target)) {
          const tid = getActiveThreadId();
          if (tid) {
            e.preventDefault();
            e.stopPropagation();
            toggleHigh(tid);
          }
          return;
        }
        // Alt+A -> toggle Background Agent on active thread
        if (e.code === "KeyA" && !isEditableTarget(e.target)) {
          const tid = getActiveThreadId();
          if (tid) {
            e.preventDefault();
            e.stopPropagation();
            toggleBackground(tid);
          }
          return;
        }
      }

      // Alt+Shift+I -> toggle Critical Priority on active thread
      if (e.altKey && e.shiftKey && !e.ctrlKey && !e.metaKey && e.code === "KeyI" && !isEditableTarget(e.target)) {
        const tid = getActiveThreadId();
        if (tid) {
          e.preventDefault();
          e.stopPropagation();
          toggleCritical(tid);
        }
      }
    };

    const onKeyUp = (e) => {
      if (!altShiftArmed) return;
      if (e.key === "Alt" || e.key === "Shift") {
        altShiftArmed = false;
        if (!isAllOff()) toggleSidebarView();
      }
    };

    const onBlur = () => {
      altShiftArmed = false;
    };

    window.addEventListener("pointerdown", onPointerDown, true);
    window.addEventListener("keydown", onKeyDown, true);
    window.addEventListener("keyup", onKeyUp, true);
    window.addEventListener("blur", onBlur);

    // Custom events for Vim <leader> chords
    window.addEventListener("t3code:attention-high", () => {
      const tid = getActiveThreadId();
      if (tid) toggleHigh(tid);
    });
    window.addEventListener("t3code:attention-critical", () => {
      const tid = getActiveThreadId();
      if (tid) toggleCritical(tid);
    });
    window.addEventListener("t3code:attention-background", () => {
      const tid = getActiveThreadId();
      if (tid) toggleBackground(tid);
    });
    window.addEventListener("t3code:attention-bg-view", () => {
      toggleSidebarView();
    });
  }

  // ---- Non-invasive CSS + DOM attribute sync on [data-sidebar-row] ----
  function injectStyles() {
    if (typeof document === "undefined" || document.getElementById("t3-attention-styles")) return;
    const style = document.createElement("style");
    style.id = "t3-attention-styles";
    style.textContent = `
      @keyframes t3AttnCritPulse {
        0%, 100% { background-color: rgba(239, 68, 68, 0.11); }
        50% { background-color: rgba(239, 68, 68, 0.22); }
      }
      [data-sidebar-row][data-t3-attn-priority="critical"] {
        box-shadow: inset 3px 0 0 #ef4444 !important;
        animation: t3AttnCritPulse 1.8s ease-in-out infinite;
      }
      [data-sidebar-row][data-t3-attn-priority="high"] {
        box-shadow: inset 2px 0 0 rgba(245, 158, 11, 0.88);
        background-color: rgba(245, 158, 11, 0.05);
      }
      [data-sidebar-row][data-t3-attn-priority="high"]:hover {
        background-color: rgba(245, 158, 11, 0.10);
      }
      [data-sidebar-row][data-t3-attn-todo]::after {
        content: attr(data-t3-attn-todo);
        position: absolute;
        top: 6px;
        right: 8px;
        font-size: 9px;
        font-weight: 700;
        letter-spacing: 0.03em;
        line-height: 1;
        padding: 2px 4px;
        border-radius: 3px;
        pointer-events: none;
        opacity: 0.85;
      }
      [data-sidebar-row][data-t3-attn-todo="P0"]::after {
        background: rgba(239, 68, 68, 0.18);
        color: #f87171;
        border: 1px solid rgba(239, 68, 68, 0.35);
      }
      [data-sidebar-row][data-t3-attn-todo="P1"]::after {
        background: rgba(245, 158, 11, 0.16);
        color: #fbbf24;
        border: 1px solid rgba(245, 158, 11, 0.32);
      }
      @media (prefers-reduced-motion: reduce) {
        [data-sidebar-row][data-t3-attn-priority="critical"] {
          animation: none;
          background-color: rgba(239, 68, 68, 0.15);
        }
      }
    `;
    (document.head || document.documentElement).appendChild(style);
  }

  let rowSyncScheduled = false;
  function syncRowStylesNow() {
    rowSyncScheduled = false;
    if (typeof document === "undefined") return;
    const rows = document.querySelectorAll("[data-sidebar-row]");
    const off = isAllOff();
    for (const el of rows) {
      const key = el.getAttribute("data-sidebar-row") || "";
      if (!key || key.startsWith("shelf:") || key.startsWith("draft:") || key.startsWith("settled:")) continue;
      const idx = key.lastIndexOf(":");
      const tid = idx >= 0 ? key.slice(idx + 1) : key;
      if (off) {
        el.removeAttribute("data-t3-attn-priority");
        el.removeAttribute("data-t3-attn-todo");
        continue;
      }
      const pri = getPriority(tid);
      if (pri === "critical" || pri === "high") {
        el.setAttribute("data-t3-attn-priority", pri);
      } else {
        el.removeAttribute("data-t3-attn-priority");
      }
      const todo = getTodo(tid);
      if (todo && (todo.priority === "p0" || todo.priority === "p1")) {
        el.setAttribute("data-t3-attn-todo", todo.priority.toUpperCase());
      } else {
        el.removeAttribute("data-t3-attn-todo");
      }
    }
  }

  function scheduleRowSync() {
    if (rowSyncScheduled || typeof requestAnimationFrame === "undefined") return;
    rowSyncScheduled = true;
    requestAnimationFrame(syncRowStylesNow);
  }

  function startDomObserver() {
    if (typeof MutationObserver === "undefined" || typeof document === "undefined") return;
    const target = document.body || document.documentElement;
    if (!target) {
      window.addEventListener("DOMContentLoaded", startDomObserver, { once: true });
      return;
    }
    injectStyles();
    scheduleRowSync();
    const mo = new MutationObserver(() => scheduleRowSync());
    mo.observe(target, { childList: true, subtree: true });
  }

  // ---- Boot ----
  if (typeof window !== "undefined") {
    installShortcuts();
    startDomObserver();
    window.addEventListener("storage", (e) => {
      if (!e || e.key === OFF_KEY || e.key === KPI_OFF_KEY || e.key === IDLE_OFF_KEY || e.key === CACHE_KEY || e.key === KPI_EXP_KEY || e.key === IDLE_EXP_KEY) {
        try {
          const raw = lsGet(CACHE_KEY);
          if (raw) {
            const p = JSON.parse(raw);
            if (p && typeof p === "object") st = { ...st, ...p };
          }
        } catch {}
        armExpiry();
        notify();
      }
    });
    window.addEventListener("focus", () => {
      const activeTid = getActiveThreadId();
      if (activeTid) silenceCritical(activeTid);
      void poll();
    });
    document?.addEventListener?.("visibilitychange", () => {
      if (document.visibilityState === "visible") void poll();
    });
    armExpiry();
    void poll().then(() => void migrateLegacyIdleOnly());
    pollTimer = setInterval(() => void poll(), 5000);
  }

  // ---- Public API ----
  const api = {
    subscribe: (fn) => {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
    getSnapshot: () => version,
    isDisabled: isAllOff,
    isKpiDisabled: isKpiOff,
    isIdleDisabled: isIdleOff,
    // Partition & view
    partition,
    JUMP_SLOTS,
    getSidebarView: () => sidebarView,
    setSidebarView,
    toggleSidebarView,
    bindNavigation,
    // Priority & Background & Idle-Only
    getEntry,
    getPriority,
    isCritical,
    isHigh,
    isBackground,
    getBackgroundOrder,
    isIdleOnly,
    getTodo,
    getCriticalReason: (tid) => String(getEntry(tid)?.critical?.reason || ""),
    isRinging: (tid) => ringingDeadlines.has(tid),
    hasAnyRinging: () => ringingDeadlines.size > 0,
    silenceCritical,
    setPriority,
    toggleHigh,
    toggleCritical,
    clearCritical,
    toggleBackground,
    setIdleOnly,
    toggleIdleOnly,
    // KPI gate API
    isUnlocked: isKpiUnlocked,
    hasManualOverride,
    overrideLabel,
    overrideTooltip,
    isThreadGated: isThreadKpiGated,
    isActiveGated: (tid) => !isKpiUnlocked() && isThreadKpiGated(tid),
    shouldSuppressNotification,
    getExpanded: getKpiExpanded,
    toggleExpanded: toggleKpiExpanded,
    getIdleExpanded,
    toggleIdleExpanded,
    observe,
    override: overrideKpi,
    unlock: unlockKpi,
    lock: lockKpi,
    openMenu,
    closeMenu,
    poll,
    progressLabel,
    getCheckinUrl: () => String(st.kpi?.checkin_url || "https://xiaserver.prairiedog-galaxy.ts.net/checkin"),
    getReason: (tid) => String(getEntry(tid)?.kpiReason || st.effective?.[tid]?.reason || ""),
    // Telemetry hook metadata
    metaFor,
  };

  window.__t3Attention = api;
  window.__t3KpiGate = api;
  window.__t3IdleOnly = {
    subscribe: api.subscribe,
    getSnapshot: api.getSnapshot,
    isDisabled: isIdleOff,
    has: (k) => {
      const idx = String(k || "").lastIndexOf(":");
      return isIdleOnly(idx >= 0 ? String(k).slice(idx + 1) : String(k));
    },
    set: (ks, on) => {
      const ids = (Array.isArray(ks) ? ks : [ks]).map((k) => {
        const idx = String(k || "").lastIndexOf(":");
        return idx >= 0 ? String(k).slice(idx + 1) : String(k);
      });
      void setIdleOnly(ids, on);
    },
    toggle: (k) => {
      const idx = String(k || "").lastIndexOf(":");
      toggleIdleOnly(idx >= 0 ? String(k).slice(idx + 1) : String(k));
    },
    getExpanded: getIdleExpanded,
    toggleExpanded: toggleIdleExpanded,
  };
})();
