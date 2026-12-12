/* ---------------------------------------------------------------------------
 * T3 Code - Zero-keylogging human activity & attention telemetry hook.
 *
 * Emits exact per-thread human time states (composing, reviewing, reading,
 * waiting, away) and thread-switch dwell intervals to local ActivityWatch
 * (aw-watcher-t3-activity_<host>).
 *
 * Privacy contract: NEVER reads key names, key codes, clipboard text, or
 * composer content. Only records timestamps, durations, state transitions,
 * aggregate keystroke/paste counts, and character-length deltas.
 *
 * Opt-out at runtime without rebuild:
 *   localStorage['t3code:telemetry-hook'] = 'off'
 *   or __t3telemetry.disable() / __t3telemetry.enable() in devtools.
 * ------------------------------------------------------------------------- */
(() => {
  "use strict";

  if (typeof window === "undefined" || window.top !== window) return;
  if (window.__t3telemetry) return;

  const SWITCH_KEY = "t3code:telemetry-hook";
  const COMPOSER_SEL = '.composer-tiptap, [data-chat-composer-form="true"]';
  const REVIEW_SEL = [
    "[data-diff-type]",
    "[data-file-tree-virtualized]",
    "[data-file-tree-wrapper]",
    "[data-preview-panel-mode]",
    "[data-preview-viewport]",
    "webview",
  ].join(", ");

  const AW_ENDPOINTS = [
    "http://127.0.0.1:5600/api/0",
    "http://127.0.0.1:5601/api/0",
  ];

  const COMPOSE_IDLE_MS = 8000;
  const WAITING_IDLE_MS = 10000;
  const WAITING_AWAY_MS = 180000;
  const READING_GRACE_MS = 25000;
  const TICK_MS = 1000;
  const MIN_DWELL_S = 0.5;
  const MAX_CHUNK_MS = 60000;

  const lsGet = (k) => { try { return window.localStorage.getItem(k); } catch { return null; } };
  const lsSet = (k, v) => { try { window.localStorage.setItem(k, v); } catch { /* ignore */ } };

  let enabled = lsGet(SWITCH_KEY) !== "off";
  let activeBase = null;
  let hostname = "local";
  let bucketReady = false;
  let probing = false;
  const queue = [];

  function bucketId() {
    return "aw-watcher-t3-activity_" + hostname;
  }

  async function probeEndpoint() {
    if (probing || activeBase) return;
    probing = true;
    try {
      for (const base of AW_ENDPOINTS) {
        try {
          const resp = await fetch(base + "/info", { method: "GET", mode: "cors" });
          if (resp.ok) {
            const info = await resp.json();
            if (info && info.hostname) hostname = String(info.hostname);
            activeBase = base;
            break;
          }
        } catch {
          // Try fallback loopback forwarder if 5600 rejects CORS on ephemeral port.
        }
      }
      if (activeBase && !bucketReady) {
        await ensureBucket();
      }
      if (activeBase && bucketReady) {
        flushQueue();
      }
    } finally {
      probing = false;
    }
  }

  async function ensureBucket() {
    if (!activeBase) return false;
    try {
      const url = activeBase + "/buckets/" + encodeURIComponent(bucketId());
      const resp = await fetch(url, {
        method: "POST",
        mode: "cors",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          client: "t3code-telemetry-hook",
          type: "t3code.activity",
          hostname: hostname,
        }),
      });
      if (resp.ok || resp.status === 304 || resp.status === 409) {
        bucketReady = true;
        return true;
      }
    } catch {
      activeBase = null;
      bucketReady = false;
    }
    return false;
  }

  function postEvent(payload, keepalive) {
    if (!enabled) return;
    if (!activeBase || !bucketReady) {
      if (queue.length < 200) queue.push(payload);
      void probeEndpoint();
      return;
    }
    const url = activeBase + "/buckets/" + encodeURIComponent(bucketId()) + "/events";
    fetch(url, {
      method: "POST",
      mode: "cors",
      keepalive: !!keepalive,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify([payload]),
    }).then((resp) => {
      if (!resp.ok) {
        activeBase = null;
        bucketReady = false;
      }
    }).catch(() => {
      activeBase = null;
      bucketReady = false;
    });
  }

  function flushQueue() {
    while (queue.length > 0 && activeBase && bucketReady) {
      postEvent(queue.shift(), false);
    }
  }

  function parseRouteContext() {
    const path = (window.location.pathname || "") + (window.location.hash || "");
    let environmentId = "local";
    let threadId = "";

    // Standard T3 routes:
    //   /threads/<environmentId>/<threadId>
    //   /linked/<viaEnv>/<linkedEnv>/<linkedThreadId>
    //   /<environmentId>/<threadId>  (TanStack router primary route)
    const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
    const THREAD_RE = /^(?:thread_)?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
    let m = path.match(/\/threads\/([^/?#]+)\/([^/?#]+)/);
    if (m) {
      environmentId = decodeURIComponent(m[1]);
      threadId = decodeURIComponent(m[2]);
    } else {
      m = path.match(/\/linked\/[^/?#]+\/([^/?#]+)\/([^/?#]+)/);
      if (m) {
        environmentId = decodeURIComponent(m[1]);
        threadId = decodeURIComponent(m[2]);
      } else {
        const cleanPath = path.replace(/^#/, "");
        const segs = cleanPath.split(/[?#]/)[0].split("/").filter(Boolean);
        if (
          segs.length >= 2 &&
          (UUID_RE.test(segs[0]) || segs[0] === "local") &&
          THREAD_RE.test(segs[1])
        ) {
          environmentId = decodeURIComponent(segs[0]);
          threadId = decodeURIComponent(segs[1]).replace(/^thread_/, "");
        } else {
          // If multiple UUIDs appear in the path, environmentId precedes threadId.
          const allUuids = path.match(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/gi);
          if (allUuids && allUuids.length >= 2) {
            environmentId = allUuids[allUuids.length - 2];
            threadId = allUuids[allUuids.length - 1];
          } else if (allUuids && allUuids.length === 1) {
            threadId = allUuids[0];
          }
        }
      }
    }

    const rawTitle = (document.title || "").trim();
    let project = "";
    let title = rawTitle;
    const sep = rawTitle.indexOf(" / ");
    if (sep > 0) {
      project = rawTitle.slice(0, sep).trim();
      title = rawTitle.slice(sep + 3).trim();
    }

    let projectId = "";
    const projEl = document.querySelector("[data-project-id]");
    if (projEl) {
      projectId = projEl.getAttribute("data-project-id") || "";
    }

    // Detect whether the active thread currently has a live running turn.
    let threadStatus = "idle";
    const stopBtn = document.querySelector(
      '[data-chat-composer-form="true"] button[aria-label*="Stop" i], ' +
      '[data-chat-composer-form="true"] button[title*="Stop" i], ' +
      '[data-thread-status="running"]'
    );
    if (stopBtn) {
      threadStatus = "running";
    } else if (threadId) {
      const hasMessages = !!document.querySelector('[data-message-role="assistant"], .prose, article');
      threadStatus = hasMessages ? "completed" : "idle";
    }

    return {
      thread_id: threadId,
      project_id: projectId,
      project: project,
      environment_id: environmentId,
      title: title.slice(0, 160),
      thread_status: threadStatus,
    };
  }

  function composerLength() {
    const el = document.querySelector(".composer-tiptap");
    if (!el) return 0;
    return (el.textContent || "").length;
  }

  function isTargetInComposer(target) {
    if (!target || typeof target.closest !== "function") return false;
    return !!target.closest(COMPOSER_SEL);
  }

  function isTargetInReviewPane(target) {
    if (!target || typeof target.closest !== "function") return false;
    return !!target.closest(REVIEW_SEL);
  }

  function isWindowActive() {
    return !document.hidden && document.hasFocus();
  }

  const state = {
    cur: isWindowActive() ? "reading" : "away",
    startedAt: Date.now(),
    ctx: parseRouteContext(),
    lastInputAt: Date.now(),
    lastComposeAt: 0,
    lastReviewAt: 0,
    // Per-composing session aggregates (zero text/keycode logging).
    composeKeys: 0,
    composePastes: 0,
    composeStartLen: 0,
    composeSubmitted: false,
    lastKnownComposerLen: 0,
  };

  function emitSegment(endMs, reason) {
    const durS = (endMs - state.startedAt) / 1000.0;
    if (durS < MIN_DWELL_S) return;
    if (state.cur === "away" && reason !== "shutdown") {
      return;
    }
    const attnMeta =
      typeof window !== "undefined" &&
      window.__t3Attention &&
      typeof window.__t3Attention.metaFor === "function" &&
      state.ctx.thread_id
        ? window.__t3Attention.metaFor(state.ctx.thread_id)
        : null;
    const data = {
      state: state.cur,
      duration_s: Math.round(durS * 100) / 100,
      thread_id: state.ctx.thread_id,
      project_id: state.ctx.project_id,
      project: state.ctx.project,
      environment_id: state.ctx.environment_id,
      title: state.ctx.title,
      thread_status: state.ctx.thread_status,
      reason: reason || "transition",
      ...(attnMeta || {}),
    };
    if (state.cur === "composing") {
      const endLen = composerLength();
      const delta = state.composeSubmitted
        ? state.lastKnownComposerLen - state.composeStartLen
        : endLen - state.composeStartLen;
      data.keystroke_count = state.composeKeys;
      data.paste_count = state.composePastes;
      data.char_delta = delta;
      data.submitted = state.composeSubmitted;
    }
    postEvent({
      timestamp: new Date(state.startedAt).toISOString(),
      duration: Math.round(durS * 1000) / 1000,
      data: data,
    }, reason === "shutdown");
  }

  function transition(nextState, reason, nextCtx) {
    const now = Date.now();
    const ctx = nextCtx || state.ctx;
    const sameThread = ctx.thread_id === state.ctx.thread_id && ctx.title === state.ctx.title;
    if (nextState === state.cur && sameThread && reason !== "chunk" && reason !== "submit") {
      state.ctx = ctx;
      return;
    }
    emitSegment(now, reason);
    state.cur = nextState;
    state.startedAt = now;
    state.ctx = ctx;
    if (nextState === "composing") {
      state.composeKeys = 0;
      state.composePastes = 0;
      state.composeSubmitted = false;
      state.composeStartLen = composerLength();
      state.lastKnownComposerLen = state.composeStartLen;
    } else {
      state.composeKeys = 0;
      state.composePastes = 0;
      state.composeSubmitted = false;
    }
  }

  function computeDesiredState(now, ctx) {
    if (!isWindowActive()) return "away";
    if (state.lastComposeAt > 0 && now - state.lastComposeAt <= COMPOSE_IDLE_MS) {
      return "composing";
    }
    if (state.lastReviewAt > 0 && now - state.lastReviewAt <= READING_GRACE_MS) {
      return "reviewing";
    }
    const idleMs = now - state.lastInputAt;
    if (ctx.thread_status === "running") {
      if (idleMs >= WAITING_AWAY_MS) {
        return "away";
      }
      if (idleMs >= WAITING_IDLE_MS) {
        return "waiting";
      }
    }
    if (idleMs <= READING_GRACE_MS) {
      return "reading";
    }
    // Dwelling on a completed/idle thread without input beyond grace becomes away.
    return "away";
  }

  function onComposerActivity(isKeydown, isPaste) {
    if (!enabled) return;
    const now = Date.now();
    const ctx = parseRouteContext();
    state.lastInputAt = now;
    state.lastComposeAt = now;
    if (state.cur !== "composing" || ctx.thread_id !== state.ctx.thread_id) {
      transition("composing", "compose_start", ctx);
    }
    if (isKeydown) state.composeKeys += 1;
    if (isPaste) state.composePastes += 1;
    const curLen = composerLength();
    if (curLen > 0) state.lastKnownComposerLen = curLen;
  }

  function onComposerSubmit() {
    if (!enabled) return;
    if (state.cur === "composing") {
      state.composeSubmitted = true;
      state.lastComposeAt = 0;
      const ctx = parseRouteContext();
      transition("waiting", "submit", ctx);
    }
  }

  function onGeneralActivity(target) {
    if (!enabled) return;
    const now = Date.now();
    state.lastInputAt = now;
    if (isTargetInReviewPane(target)) {
      state.lastReviewAt = now;
      if (state.cur !== "composing" && state.cur !== "reviewing") {
        transition("reviewing", "review_focus", parseRouteContext());
      }
      return;
    }
    if (state.cur === "waiting" || state.cur === "away") {
      transition("reading", "activity", parseRouteContext());
    }
  }

  // Event listeners (zero keylogging: never inspect key names or text content).
  document.addEventListener("keydown", (ev) => {
    if (!ev.isTrusted) return;
    if (isTargetInComposer(ev.target)) {
      onComposerActivity(true, false);
    } else {
      onGeneralActivity(ev.target);
    }
  }, true);

  document.addEventListener("input", (ev) => {
    if (!isTargetInComposer(ev.target)) return;
    const len = composerLength();
    const inputType = typeof ev.inputType === "string" ? ev.inputType : "";
    // Ignore explicit draft deletions/cuts/undo-redo so clearing a draft is not logged as a submit.
    if (inputType.startsWith("delete") || inputType === "historyUndo" || inputType === "historyRedo") {
      if (len === 0) state.lastKnownComposerLen = 0;
      onComposerActivity(false, false);
      return;
    }
    // Composer cleared to 0 right after typing (non-delete) typically means prompt submission.
    if (state.cur === "composing" && state.lastKnownComposerLen > 0 && len === 0) {
      onComposerSubmit();
      return;
    }
    onComposerActivity(false, false);
  }, true);

  document.addEventListener("paste", (ev) => {
    if (isTargetInComposer(ev.target)) {
      onComposerActivity(false, true);
    }
  }, true);

  document.addEventListener("submit", (ev) => {
    if (isTargetInComposer(ev.target)) {
      onComposerSubmit();
    }
  }, true);

  let lastPointerSample = 0;
  document.addEventListener("pointermove", (ev) => {
    if (!ev.isTrusted) return;
    const now = Date.now();
    if (now - lastPointerSample < 400) return;
    lastPointerSample = now;
    onGeneralActivity(ev.target);
  }, true);

  document.addEventListener("pointerdown", (ev) => {
    if (!ev.isTrusted) return;
    if (!isTargetInComposer(ev.target) && state.cur === "composing") {
      state.lastComposeAt = 0;
    }
    onGeneralActivity(ev.target);
  }, true);

  document.addEventListener("wheel", (ev) => {
    if (!ev.isTrusted) return;
    onGeneralActivity(ev.target);
  }, { capture: true, passive: true });

  window.addEventListener("blur", () => {
    state.lastComposeAt = 0;
    transition("away", "blur", state.ctx);
  });

  window.addEventListener("focus", () => {
    const now = Date.now();
    state.lastInputAt = now;
    const ctx = parseRouteContext();
    transition("reading", "focus", ctx);
  });

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      state.lastComposeAt = 0;
      transition("away", "hidden", state.ctx);
    } else if (document.hasFocus()) {
      state.lastInputAt = Date.now();
      transition("reading", "visible", parseRouteContext());
    }
  });

  window.addEventListener("beforeunload", () => {
    emitSegment(Date.now(), "shutdown");
  });

  // Detect SPA route switches cleanly.
  function checkRouteSwitch() {
    if (!enabled) return;
    const ctx = parseRouteContext();
    if (ctx.thread_id !== state.ctx.thread_id) {
      state.lastComposeAt = 0;
      state.lastInputAt = Date.now();
      const next = isWindowActive() ? "reading" : "away";
      transition(next, "thread_switch", ctx);
    } else {
      state.ctx.title = ctx.title;
      state.ctx.project = ctx.project;
      state.ctx.thread_status = ctx.thread_status;
    }
  }

  for (const fnName of ["pushState", "replaceState"]) {
    const orig = history[fnName];
    if (typeof orig === "function") {
      history[fnName] = function () {
        const res = orig.apply(this, arguments);
        setTimeout(checkRouteSwitch, 50);
        return res;
      };
    }
  }
  window.addEventListener("popstate", () => setTimeout(checkRouteSwitch, 50));
  window.addEventListener("hashchange", () => setTimeout(checkRouteSwitch, 50));

  // Periodic state evaluator + 60s flush chunking so long sessions show up live.
  setInterval(() => {
    if (!enabled) return;
    const now = Date.now();
    const ctx = parseRouteContext();
    if (ctx.thread_id !== state.ctx.thread_id) {
      state.lastComposeAt = 0;
      state.lastInputAt = now;
      transition(isWindowActive() ? "reading" : "away", "thread_switch", ctx);
      return;
    }
    state.ctx = ctx;
    const desired = computeDesiredState(now, ctx);
    if (desired !== state.cur) {
      transition(desired, "timeout", ctx);
    } else if (state.cur !== "away" && now - state.startedAt >= MAX_CHUNK_MS) {
      transition(state.cur, "chunk", ctx);
    }
  }, TICK_MS);

  void probeEndpoint();

  window.__t3telemetry = {
    enable() {
      enabled = true;
      lsSet(SWITCH_KEY, "on");
      void probeEndpoint();
      return true;
    },
    disable() {
      emitSegment(Date.now(), "disabled");
      enabled = false;
      lsSet(SWITCH_KEY, "off");
      return false;
    },
    status() {
      return {
        enabled,
        state: state.cur,
        endpoint: activeBase,
        bucket: bucketId(),
        context: state.ctx,
        queued: queue.length,
      };
    },
  };
})();
