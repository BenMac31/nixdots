/* ---------------------------------------------------------------------------
 * T3 Code - vim mode for the chat composer.
 *
 * T3's composer is a Tiptap (ProseMirror) contenteditable. T3's own keybinding
 * layer cannot reach it: a binding is one key plus modifiers with no modal
 * state, and the command registry holds no text-editing command at all. So
 * this runs in the renderer instead, and talks to the editor only through the
 * web platform and ProseMirror's own keymap:
 *
 *   motions   a DOM Range over a text<->offset map built from the live DOM
 *   deletes   execCommand('delete') on the native selection; PM's
 *             MutationObserver reconciles it, the same path IME takes
 *   inserts   execCommand('insertText')
 *   newline   synthetic Shift-Enter on view.dom -> HardBreak's own shortcut
 *   undo      synthetic Mod-z / Shift-Mod-z on view.dom -> History extension
 *
 * Synthetic events are dispatched with bubbles:false directly on view.dom, so
 * ProseMirror's listeners fire and T3's React tree never sees them. Nothing
 * here reads a minified symbol, so a T3 release only breaks this if the
 * composer stops being a ProseMirror contenteditable.
 *
 * Off switch, no rebuild needed:  localStorage['t3code:vim-composer'] = 'off'
 * or __t3vim.disable() in devtools. __t3vim.enable() turns it back on.
 * ------------------------------------------------------------------------- */
(() => {
  "use strict";

  const SWITCH = "t3code:vim-composer";
  const EDITABLE_SEL = ".composer-tiptap";
  const FORM_SEL = '[data-chat-composer-form="true"]';

  const lsGet = (k) => { try { return window.localStorage.getItem(k); } catch { return null; } };
  const lsSet = (k, v) => { try { window.localStorage.setItem(k, v); } catch { /* ignore */ } };

  /* Graphide's `timeoutlen`, whose default is 300 ms (gred's config.rs). It
     is both how long a pending prefix waits before the which-key bar comes
     up, and the one wait modal::Resolver makes: "A sequence that is bound
     and also starts a longer one waits for the timeout, Vim's timeoutlen,
     then runs. One that only leads on waits as long as it takes where
     commands are typed, while the which-key bar shows what can follow."

     So <leader> and <C-w> wait for their next key as long as it takes, and
     only g, which is vim's own command as well as the app's prefix, is on a
     clock. */
  const TIMEOUTLEN_MS = 300;
  /* How long a "no T3 equivalent" or "not mapped" message stays up. */
  const FLASH_MS = 1600;

  const NORMAL = "NORMAL", INSERT = "INSERT", VISUAL = "VISUAL", VLINE = "V-LINE";

  const WORDCH = /[A-Za-z0-9_]/;
  const WS = /\s/;
  const HWS = /[ \t]/;
  const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);

  const S = {
    on: lsGet(SWITCH) !== "off",
    mode: INSERT,
    el: null,          // the focused .composer-tiptap
    count: "",         // pending count digits
    operator: null,    // 'd' 'c' 'y' '>' '<' 'gu' 'gU' 'g~'
    opCount: "",
    pending: null,     // 'f' 'F' 't' 'T' 'r' 'g' 'z' 'reg' 'i' 'a'
    anchor: 0,         // visual anchor offset
    vpos: 0,           // visual cursor offset (vim's cursor sits ON a char)
    wantCol: null,     // sticky column across j / k
    reg: { text: "", linewise: false },
    useClip: false,    // next y/p goes through the system clipboard ("+)
    lastFind: null,    // { cmd, ch }
    dot: null,         // { run, insert, isInsert }
    rec: null,         // recording typed text for '.'
  };

  /* ---------------------------------------------------------------- model -- */

  /* Build the composer's plain text plus a map back to DOM positions.
     ProseMirror fillers are skipped so an empty paragraph is one line, not
     two, and a real <br> (HardBreak) is a newline. Non-editable node-view
     chrome (codeblock headers, inline chips) is skipped so offsets never land
     inside contenteditable="false" widgets. */
  function scan(root) {
    const segs = [];
    let text = "";
    /* UL/OL/TABLE are containers, not lines; their LI/TD children are. */
    const BLOCK = /^(P|DIV|LI|BLOCKQUOTE|PRE|H[1-6]|TD)$/;
    const hasBlockChild = (el) => {
      for (let k = el.firstChild; k; k = k.nextSibling) {
        if (k.nodeType === 1 && (BLOCK.test(k.tagName) || /^(UL|OL|TABLE)$/.test(k.tagName))) {
          return true;
        }
      }
      return false;
    };
    let started = false;
    const filler = (el) => {
      if (el.classList &&
          (el.classList.contains("ProseMirror-trailingBreak") ||
           el.classList.contains("ProseMirror-separator"))) return true;
      /* A <br> with nothing after it inside its own block is the browser's
         placeholder for an empty line, not a line break: <p><br></p> is one
         empty line, not two. ProseMirror marks its own placeholders with a
         class and always appends one after a real hard break that ends a
         block, so a bare trailing <br> is never a meaningful newline. */
      let n = el;
      while (n && n !== root) {
        if (n.nextSibling) return false;
        const up = n.parentNode;
        if (!up || up === root || BLOCK.test(up.tagName || "")) return true;
        n = up;
      }
      return true;
    };

    (function walk(node) {
      for (let c = node.firstChild; c; c = c.nextSibling) {
        if (c.nodeType === 3) {
          const v = (c.nodeValue || "").replace(/\u00a0/g, " ");
          segs.push({ node: c, start: text.length, len: v.length });
          text += v;
          if (v.length) started = true;
        } else if (c.nodeType === 1) {
          if (c.getAttribute && c.getAttribute("contenteditable") === "false") continue;
          if (c.tagName === "BR") {
            if (filler(c)) continue;
            segs.push({ node: c, start: text.length, len: 1, br: true });
            text += "\n";
            started = true;
          } else if (BLOCK.test(c.tagName)) {
            /* ProseMirror wraps list items and blockquotes around <p> children:
               <li><p>item</p></li> is one line, not a blank line before it. */
            if (hasBlockChild(c)) {
              walk(c);
            } else {
              if (started) text += "\n";
              started = true;
              segs.push({ node: c, start: text.length, len: 0, sep: true });
              walk(c);
            }
          } else {
            walk(c);
          }
        }
      }
    })(root);

    return { text, segs, root };
  }

  function posToDom(map, pos) {
    for (const s of map.segs) {
      if (!s.br && s.len > 0 && pos >= s.start && pos <= s.start + s.len) {
        return { node: s.node, offset: pos - s.start };
      }
    }
    let best = null;
    for (const s of map.segs) {
      if (s.start <= pos && (!best || s.start >= best.start)) best = s;
    }
    if (best) {
      if (best.br) {
        const p = best.node.parentNode;
        const i = Array.prototype.indexOf.call(p.childNodes, best.node);
        return { node: p, offset: pos > best.start ? i + 1 : i };
      }
      if (best.sep) return { node: best.node, offset: 0 };
      return { node: best.node, offset: Math.min(best.len, pos - best.start) };
    }
    return { node: map.root, offset: 0 };
  }

  function domToPos(map, node, offset) {
    if (!node) return 0;
    if (node.nodeType === 3) {
      for (const s of map.segs) {
        if (s.node === node) return s.start + Math.min(offset, s.len);
      }
      return 0;
    }
    const kids = node.childNodes;
    /* Look at or after `offset` first for a real segment (skipping filler <br>
       or non-editable nodes). */
    for (let i = offset; i < kids.length; i++) {
      const child = kids[i];
      for (const s of map.segs) {
        if (s.node === child || (child.contains && child.contains(s.node))) return s.start;
      }
    }
    /* Otherwise, look backward from `offset - 1` for the end of the preceding
       segment (including a real <br>, whose len is 1). */
    for (let i = Math.min(offset - 1, kids.length - 1); i >= 0; i--) {
      const child = kids[i];
      let end = -1;
      for (const s of map.segs) {
        if (s.node === child || (child.contains && child.contains(s.node))) {
          end = Math.max(end, s.start + s.len);
        }
      }
      if (end >= 0) return end;
    }
    for (const s of map.segs) {
      if (s.node === node) return s.start;
    }
    let end = 0;
    for (const s of map.segs) {
      if (node.contains && node.contains(s.node)) {
        end = Math.max(end, s.start + s.len);
      }
    }
    return end;
  }

  function here() {
    const sel = window.getSelection();
    if (!sel || sel.rangeCount === 0 || !S.el) return null;
    const map = scan(S.el);
    return {
      map,
      anchor: domToPos(map, sel.anchorNode, sel.anchorOffset),
      pos: domToPos(map, sel.focusNode, sel.focusOffset),
    };
  }

  /* Synchronously flush ProseMirror's DOMObserver.
     Browser `selectionchange` and `MutationObserver` fire asynchronously, and
     ProseMirror's keydown handler (`forceFlush`) is a no-op unless a flush was
     already scheduled. Dispatching `selectionchange` synchronously calls
     ProseMirror's `onSelectionChange -> flush()`, which drains pending
     MutationObserver records into `view.state.doc` and updates
     `view.state.selection` to match the live DOM selection before any
     synthetic keydown (`o`/`O`/`hardBreak`/`undo`/`redo`) or subsequent edit. */
  function syncPM() {
    try { document.dispatchEvent(new Event("selectionchange")); } catch { /* ignore */ }
  }

  function select(map, from, to, noSync) {
    const n = map.text.length;
    const f = clamp(from, 0, n), t = clamp(to, 0, n);
    const A = posToDom(map, f);
    const B = posToDom(map, t);
    const sel = window.getSelection();
    try { sel.setBaseAndExtent(A.node, A.offset, B.node, B.offset); }
    catch { return false; }
    if (!noSync) {
      syncPM();
      /* ProseMirror's DOMObserver has a 200 ms post-focus guard that reverts a
         collapsed selection at offset 0 back to its old state.selection (and
         clears lastFocus). If that happened, apply once more now that
         lastFocus is cleared. */
      if (f === 0 && t === 0 && S.el) {
        const c = here();
        if (c && c.pos !== 0) {
          const m2 = scan(S.el);
          const A2 = posToDom(m2, 0);
          try { sel.setBaseAndExtent(A2.node, A2.offset, A2.node, A2.offset); } catch { /* ignore */ }
          syncPM();
        }
      }
    }
    return true;
  }
  const caretTo = (map, p, noSync) => select(map, p, p, noSync);

  /* Viewport rect of the character (or collapsed caret) at offset `p` in `map`.
     Used both to keep the caret scrolled into view and to place the normal-mode
     block cursor. Chromium returns an all-zero rect for a collapsed range on an
     empty block (<p><br></p>) or directly after a <br>, so fall back to the
     child or block geometry there. */
  function caretRect(map, p) {
    const t = map.text;
    const pos = clamp(p, 0, t.length);
    try {
      const r = document.createRange();
      if (t[pos] !== undefined && t[pos] !== "\n") {
        const A = posToDom(map, pos), B = posToDom(map, pos + 1);
        r.setStart(A.node, A.offset); r.setEnd(B.node, B.offset);
        const rr = r.getBoundingClientRect();
        if (rr.width > 0 && rr.height > 0) return rr;
      }
      const A = posToDom(map, pos);
      r.setStart(A.node, A.offset); r.setEnd(A.node, A.offset);
      const rects = r.getClientRects();
      if (rects.length) {
        const rr = rects[0];
        if (rr.height > 0) {
          return { left: rr.left, top: rr.top, right: rr.left + 7.5, bottom: rr.bottom, width: 7.5, height: rr.height };
        }
      }
      if (A.node.nodeType === 1) {
        const child = A.node.childNodes[A.offset];
        if (child && child.nodeType === 1) {
          const cr = child.getBoundingClientRect();
          if (cr.height > 0) {
            return { left: cr.left, top: cr.top, right: cr.left + 7.5, bottom: cr.bottom, width: 7.5, height: cr.height };
          }
        }
        const prev = A.offset > 0 ? A.node.childNodes[A.offset - 1] : null;
        if (prev && prev.tagName === "BR") {
          const pr = prev.getBoundingClientRect();
          const nr = A.node.getBoundingClientRect();
          if (pr.height > 0) {
            return {
              left: nr.left, top: pr.bottom,
              right: nr.left + 7.5, bottom: pr.bottom + pr.height,
              width: 7.5, height: pr.height,
            };
          }
        }
        const nr = A.node.getBoundingClientRect();
        if (nr.height > 0) {
          const cs = getComputedStyle(A.node);
          const lh = parseFloat(cs.lineHeight) || (parseFloat(cs.fontSize) * 1.4) || 16;
          const h = Math.min(nr.height, lh);
          const atEnd = A.offset > 0 && A.offset >= A.node.childNodes.length;
          const top = atEnd ? nr.bottom - h : nr.top;
          return { left: nr.left, top, right: nr.left + 7.5, bottom: top + h, width: 7.5, height: h };
        }
      } else if (A.node.nodeType === 3 && A.node.parentElement) {
        const pr = A.node.parentElement.getBoundingClientRect();
        if (pr.height > 0) {
          const cs = getComputedStyle(A.node.parentElement);
          const lh = parseFloat(cs.lineHeight) || (parseFloat(cs.fontSize) * 1.4) || 16;
          const h = Math.min(pr.height, lh);
          return { left: pr.left, top: pr.top, right: pr.left + 7.5, bottom: pr.top + h, width: 7.5, height: h };
        }
      }
    } catch { /* fall through */ }
    return null;
  }

  /* Programmatic Selection.setBaseAndExtent does not scroll an overflowing
     contenteditable, so vim motions (gg, G, j, k, visual selection, o/O, etc.)
     can leave the caret off-screen. Scroll the composer and any overflowing
     ancestor just enough to keep the caret in view. */
  function scrollCaretIntoView(map, pos) {
    if (!S.el || !S.el.isConnected) return;
    const m = map || scan(S.el);
    let p = pos;
    if (p == null) {
      const c = here();
      if (!c) return;
      p = (S.mode === VISUAL || S.mode === VLINE) ? S.vpos
        : S.mode === NORMAL ? clampNormal(m, c.pos) : c.pos;
    }
    for (let sc = S.el; sc && sc !== document.body && sc !== document.documentElement; sc = sc.parentElement) {
      const cs = getComputedStyle(sc);
      const scrollY = sc.scrollHeight > sc.clientHeight + 1 && /auto|scroll/.test(cs.overflowY);
      const scrollX = sc.scrollWidth > sc.clientWidth + 1 && /auto|scroll/.test(cs.overflowX);
      if (!scrollY && !scrollX) continue;
      const rect = caretRect(m, p);
      if (!rect) return;
      const box = sc.getBoundingClientRect();
      let nextTop = sc.scrollTop;
      let nextLeft = sc.scrollLeft;

      if (scrollY) {
        const viewTop = box.top + sc.clientTop;
        const viewBottom = viewTop + sc.clientHeight;
        const pad = Math.min(8, Math.floor(sc.clientHeight / 4));
        const maxTop = Math.max(0, sc.scrollHeight - sc.clientHeight);
        if (rect.top < viewTop + pad) {
          const contentTop = sc.scrollTop + rect.top - viewTop;
          nextTop = contentTop < rect.height * 1.5 ? 0 : clamp(contentTop - pad, 0, maxTop);
        } else if (rect.bottom > viewBottom - pad) {
          const contentBottom = sc.scrollTop + rect.bottom - viewTop;
          nextTop = sc.scrollHeight - contentBottom < rect.height * 1.5
            ? maxTop
            : clamp(contentBottom - sc.clientHeight + pad, 0, maxTop);
        }
      }

      if (scrollX) {
        const viewLeft = box.left + sc.clientLeft;
        const viewRight = viewLeft + sc.clientWidth;
        const pad = Math.min(8, Math.floor(sc.clientWidth / 4));
        const maxLeft = Math.max(0, sc.scrollWidth - sc.clientWidth);
        if (rect.left < viewLeft + pad) {
          nextLeft = clamp(sc.scrollLeft - (viewLeft + pad - rect.left), 0, maxLeft);
        } else if (rect.right > viewRight - pad) {
          nextLeft = clamp(sc.scrollLeft + (rect.right - (viewRight - pad)), 0, maxLeft);
        }
      }

      if (nextTop !== sc.scrollTop || nextLeft !== sc.scrollLeft) {
        const smooth = cs.scrollBehavior === "smooth";
        const was = smooth ? sc.style.scrollBehavior : "";
        if (smooth) sc.style.scrollBehavior = "auto";
        sc.scrollTop = nextTop;
        sc.scrollLeft = nextLeft;
        if (smooth) sc.style.scrollBehavior = was;
      }
    }
  }

  /* ------------------------------------------------------------ primitives - */

  const SYNTH_META = {
    Enter: { code: "Enter", keyCode: 13 },
    z: { code: "KeyZ", keyCode: 90 },
    Z: { code: "KeyZ", keyCode: 90 },
  };
  function synth(key, mods) {
    if (!S.el) return;
    const meta = SYNTH_META[key] || {};
    S.el.dispatchEvent(new KeyboardEvent("keydown", {
      key,
      code: meta.code || "",
      keyCode: meta.keyCode || 0,
      which: meta.keyCode || 0,
      bubbles: false,
      cancelable: true,
      ctrlKey: !!(mods && mods.ctrl),
      shiftKey: !!(mods && mods.shift),
      altKey: !!(mods && mods.alt),
      metaKey: !!(mods && mods.meta),
    }));
  }
  const undo = () => { syncPM(); synth("z", { ctrl: true }); };
  const redo = () => { syncPM(); synth("z", { ctrl: true, shift: true }); };
  const hardBreak = () => { syncPM(); synth("Enter", { shift: true }); };
  const delSel = () => { try { document.execCommand("delete"); } catch { /* ignore */ } };
  /* Delete text[a, b).

     Not one execCommand over the whole range. A selection that crosses a
     block boundary is handled by the browser's own rules, and Chromium's
     differ from vim's: deleting [0,4) of "one\n\ntwo" (what `d}` asks for)
     takes the empty paragraph with it and leaves "two" instead of "\ntwo".

     So the range is taken apart instead: the text runs between newlines are
     deleted back to front, which never crosses a boundary and keeps the
     earlier offsets valid; then the bare newlines left behind are joined with
     a forward delete, which is the primitive that actually merges two blocks
     in both the browser and ProseMirror. A collapsed range is never deleted
     through, since that is a backspace. */
  function cut(map, a, b) {
    if (b <= a) return false;
    const text = map.text;
    const want = text.slice(0, a) + text.slice(b);

    const breaks = [];
    for (let i = a; i < b; i++) if (text[i] === "\n") breaks.push(i);

    const runs = [];
    let from = a;
    for (const i of breaks) { if (i > from) runs.push([from, i]); from = i + 1; }
    if (b > from) runs.push([from, b]);

    for (let i = runs.length - 1; i >= 0; i--) {
      const m = scan(S.el);
      if (select(m, runs[i][0], runs[i][1], true)) delSel();
    }
    /* Join the blocks the runs left behind. Convergent, not one per newline:
       emptying a paragraph sometimes removes it outright, and then there is
       one fewer seam to close than there were newlines. Stops as soon as the
       text matches, is short enough, or an attempt fails to shorten it, so it
       cannot run away. */
    for (let i = 0, cap = breaks.length + 3; i < cap; i++) {
      const m = scan(S.el);
      if (m.text === want || m.text.length <= want.length) break;
      caretTo(m, Math.min(a, m.text.length), true);
      try { document.execCommand("forwardDelete"); } catch { break; }
      if (scan(S.el).text.length >= m.text.length) break;
    }
    syncPM();
    return true;
  }
  const insRaw = (s) => { if (s) { try { document.execCommand("insertText", false, s); } catch { /* ignore */ } } };

  /* Insert `str` at the caret. All the text goes in first, then the breaks,
     back to front. Chromium canonicalises a caret sitting just after a
     trailing <br> to the position in front of it, so inserting a break and
     then typing after it silently puts the text on the wrong side. Going
     back to front means every break lands with text already after it. */
  function insText(str) {
    const parts = String(str).split("\n");
    if (parts.length === 1) { insRaw(parts[0]); syncPM(); return; }
    const c0 = here();
    if (!c0) {
      for (let i = 0; i < parts.length; i++) { if (i) hardBreak(); if (parts[i]) { insRaw(parts[i]); syncPM(); } }
      return;
    }
    const at = c0.pos;
    insRaw(parts.join(""));
    syncPM();
    const stops = [];
    let off = at;
    for (let i = 0; i < parts.length - 1; i++) { off += parts[i].length; stops.push(off); }
    for (let i = stops.length - 1; i >= 0; i--) {
      caretTo(scan(S.el), stops[i]);
      hardBreak();
    }
  }

  /* Vim's three erasers while typing: <C-h> a character, <C-w> a word, <C-u>
     back to the start of the line. Graphide's own line editor has the same
     three (ui/src/line.rs: "Deletes the word before the cursor and the
     blanks after it (<C-w>)"), and T3 has none of them - it binds mod+w to
     closing a pane, mod+h to the pane ring and mod+u to the usage page, so
     all three fired the app instead of editing the text. */
  function eraseBack(what) {
    const c = here();
    if (!c) return false;
    const m = c.map, p = c.pos;
    if (p <= 0) return true;
    let to = what === "word" ? wordBack(m.text, p, false)
      : what === "line" ? lineStart(m.text, p)
      : p - 1;
    /* <C-u> at the start of a line has nothing to take: vim does not reach
       back over the break for it, and taking a character instead would join
       two lines on a key that only ever shortens one. */
    if (to >= p) { if (what === "line") return true; to = p - 1; }
    cut(m, to, p);
    const n = scan(S.el);
    const at = clamp(to, 0, n.text.length);
    S.wantCol = null;
    caretTo(n, at);
    scrollCaretIntoView(n, at);
    return true;
  }

  /* --------------------------------------------------------------- motions - */

  const lineStart = (t, p) => { if (p <= 0) return 0; const i = t.lastIndexOf("\n", p - 1); return i < 0 ? 0 : i + 1; };
  const lineEnd = (t, p) => { const i = t.indexOf("\n", p); return i < 0 ? t.length : i; };
  function firstNonBlank(t, p) {
    let i = lineStart(t, p); const e = lineEnd(t, p);
    while (i < e && HWS.test(t[i])) i++;
    return i;
  }
  function lastNonBlank(t, p) {
    const s = lineStart(t, p);
    let e = lineEnd(t, p);
    if (e === s) return s;
    e--;
    while (e > s && HWS.test(t[e])) e--;
    return e;
  }
  const cls = (ch) => (ch === undefined ? 0 : WS.test(ch) ? 0 : WORDCH.test(ch) ? 1 : 2);

  function downLine(t, p, n, wantCol) {
    const col = wantCol != null ? wantCol : p - lineStart(t, p);
    let q = p;
    for (let i = 0; i < n; i++) { const e = lineEnd(t, q); if (e >= t.length) break; q = e + 1; }
    const s = lineStart(t, q), e = lineEnd(t, q);
    return Math.min(s + col, Math.max(s, e));
  }
  function upLine(t, p, n, wantCol) {
    const col = wantCol != null ? wantCol : p - lineStart(t, p);
    let q = p;
    for (let i = 0; i < n; i++) { const s = lineStart(t, q); if (s === 0) break; q = s - 1; }
    const s = lineStart(t, q), e = lineEnd(t, q);
    return Math.min(s + col, Math.max(s, e));
  }

  function wordFwd(t, p, big, forOp) {
    const n = t.length;
    if (p >= n) return n;
    const le = lineEnd(t, p);
    if (t[p] === "\n") {
      if (forOp) return p;
      let i = p + 1;
      while (i < n && HWS.test(t[i])) i++;
      return i;
    }
    const c0 = big ? (WS.test(t[p]) ? 0 : 1) : cls(t[p]);
    let i = p;
    if (c0 !== 0) {
      while (i < n && (big ? !WS.test(t[i]) : cls(t[i]) === c0)) i++;
    }
    if (forOp) {
      /* dw/yw on the last word of a line never crosses the newline into the
         next line (vim's `:help word` operator-pending rule). */
      while (i < le && HWS.test(t[i])) i++;
      return i;
    }
    while (i < n && WS.test(t[i])) {
      if (t[i] === "\n" && i + 1 < n && t[i + 1] === "\n") return i + 1;
      i++;
    }
    return i;
  }
  function wordBack(t, p, big) {
    let i = p - 1;
    if (i < 0) return 0;
    while (i > 0 && WS.test(t[i])) {
      if (t[i] === "\n" && t[i - 1] === "\n") return i;
      i--;
    }
    if (i <= 0) return 0;
    if (t[i] === "\n") return i;
    const c = big ? 1 : cls(t[i]);
    while (i > 0 && (big ? !WS.test(t[i - 1]) : cls(t[i - 1]) === c)) i--;
    return Math.max(0, i);
  }
  function wordEnd(t, p, big) {
    const n = t.length;
    let i = p + 1;
    while (i < n && WS.test(t[i])) i++;
    if (i >= n) return Math.max(0, n - 1);
    const c = big ? 1 : cls(t[i]);
    while (i + 1 < n && (big ? !WS.test(t[i + 1]) : cls(t[i + 1]) === c)) i++;
    return i;
  }
  /* End of the current word starting at `p` (used for cw/cW so a 1-char word
     or standing on the last char of a word does not devour the next word). */
  function wordEndCur(t, p, big) {
    const n = t.length;
    if (p >= n) return p;
    const c = big ? (WS.test(t[p]) ? 0 : 1) : cls(t[p]);
    if (c === 0) return p;
    let i = p;
    while (i + 1 < n && (big ? !WS.test(t[i + 1]) : cls(t[i + 1]) === c)) i++;
    return i;
  }
  /* ge / gE: end of the previous word / WORD. */
  function wordEndBack(t, p, big) {
    if (p <= 0) return 0;
    let i = p;
    const c0 = big ? (WS.test(t[i]) ? 0 : 1) : cls(t[i]);
    if (c0 !== 0) {
      while (i > 0 && (big ? !WS.test(t[i - 1]) : cls(t[i - 1]) === c0)) i--;
    }
    i--;
    while (i > 0 && WS.test(t[i])) i--;
    return Math.max(0, i);
  }

  /* f F t T, line-local as in vim.
     Only repeats (`;` / `,`) skip an immediately adjacent match on t/T; a
     fresh `t<ch>` or `dt<ch>` must stop on the match at p + 1. */
  function findChar(t, p, cmd, ch, count, isRepeat) {
    const ls = lineStart(t, p), le = lineEnd(t, p);
    let i = p;
    for (let k = 0; k < count; k++) {
      if (cmd === "f" || cmd === "t") {
        let start = i + 1;
        if (isRepeat && cmd === "t" && k === 0 && start < le && t[start] === ch) start++;
        if (start >= le) return null;
        const j = t.indexOf(ch, start);
        if (j < 0 || j >= le) return null;
        i = j;
      } else {
        let start = i - 1;
        if (isRepeat && cmd === "T" && k === 0 && start >= ls && t[start] === ch) start--;
        if (start < ls) return null;
        const j = t.lastIndexOf(ch, start);
        if (j < 0 || j < ls) return null;
        i = j;
      }
    }
    if (cmd === "t") return i - 1;
    if (cmd === "T") return i + 1;
    return i;
  }

  const OPENERS = { ")": "(", "]": "[", "}": "{" };
  const CLOSERS = { "(": ")", "[": "]", "{": "}" };

  function matchPair(t, p) {
    const le = lineEnd(t, p);
    let i = p;
    while (i < le && !CLOSERS[t[i]] && !OPENERS[t[i]]) i++;
    if (i >= le) return null;
    const ch = t[i];
    if (CLOSERS[ch]) {
      let depth = 0;
      for (let j = i; j < t.length; j++) {
        if (t[j] === ch) depth++;
        else if (t[j] === CLOSERS[ch]) { depth--; if (depth === 0) return j; }
      }
    } else {
      const open = OPENERS[ch];
      let depth = 0;
      for (let j = i; j >= 0; j--) {
        if (t[j] === ch) depth++;
        else if (t[j] === open) { depth--; if (depth === 0) return j; }
      }
    }
    return null;
  }

  const isBlankLine = (t, s) => t.slice(s, lineEnd(t, s)).trim() === "";

  function paraFwd(t, p, count) {
    let cur = lineStart(t, p);
    for (let k = 0; k < (count || 1); k++) {
      /* Skip leading blank lines, then non-blank lines, landing on the next
         blank line (or end of buffer), matching Vim's `}`. */
      let seenNonBlank = !isBlankLine(t, cur);
      let e = lineEnd(t, cur);
      while (e < t.length) {
        const s = e + 1;
        const blank = isBlankLine(t, s);
        if (seenNonBlank && blank) { cur = s; break; }
        if (!blank) seenNonBlank = true;
        e = lineEnd(t, s);
        if (e >= t.length) { cur = t.length; break; }
      }
      if (e >= t.length) return t.length;
    }
    return cur;
  }
  function paraBack(t, p, count) {
    let cur = lineStart(t, p);
    for (let k = 0; k < (count || 1); k++) {
      if (cur === 0) return 0;
      let seenNonBlank = false;
      let s = cur;
      while (s > 0) {
        const prevEnd = s - 1;
        const prevStart = lineStart(t, prevEnd);
        const blank = isBlankLine(t, prevStart);
        if (seenNonBlank && blank) { cur = prevStart; break; }
        if (!blank) seenNonBlank = true;
        s = prevStart;
        if (s === 0) { cur = 0; break; }
      }
    }
    return cur;
  }

  /* --------------------------------------------------------- text objects - */

  const QUOTES = /["'`]/;

  function textObject(t, p, kind, which) {
    if (which === "w" || which === "W") {
      const big = which === "W";
      const ls = lineStart(t, p), le = lineEnd(t, p);
      if (ls === le) return null;
      const ch = t[p];
      if (ch === undefined || ch === "\n") return null;
      if (HWS.test(ch)) {
        let a = p, b = p;
        while (a > ls && HWS.test(t[a - 1])) a--;
        while (b < le && HWS.test(t[b])) b++;
        if (kind === "a" && b < le) {
          const c2 = big ? 1 : cls(t[b]);
          while (b < le && (big ? !WS.test(t[b]) : cls(t[b]) === c2)) b++;
        }
        return { from: a, to: b };
      }
      const c = big ? 1 : cls(ch);
      let a = p, b = p;
      while (a > ls && (big ? !WS.test(t[a - 1]) : cls(t[a - 1]) === c)) a--;
      while (b < le && (big ? !WS.test(t[b]) : cls(t[b]) === c)) b++;
      if (kind === "a") {
        const b0 = b;
        while (b < le && HWS.test(t[b])) b++;
        if (b === b0) while (a > ls && HWS.test(t[a - 1])) a--;
      }
      return { from: a, to: b };
    }

    if (which === "p") {
      const ls = lineStart(t, p);
      const blank = isBlankLine(t, ls);
      let a = ls;
      while (a > 0) {
        const ps = lineStart(t, a - 1);
        if (isBlankLine(t, ps) !== blank) break;
        a = ps;
      }
      let b = lineEnd(t, ls);
      while (b < t.length) {
        const ns = b + 1;
        if (isBlankLine(t, ns) !== blank) break;
        b = lineEnd(t, ns);
      }
      if (kind === "a") {
        if (!blank && b < t.length) {
          let b2 = b;
          while (b2 < t.length && isBlankLine(t, b2 + 1)) b2 = lineEnd(t, b2 + 1);
          if (b2 > b) b = b2;
          else if (a > 0) {
            while (a > 0 && isBlankLine(t, lineStart(t, a - 1))) a = lineStart(t, a - 1);
          }
        } else if (blank && b < t.length) {
          while (b < t.length && !isBlankLine(t, b + 1)) b = lineEnd(t, b + 1);
        }
      }
      return { from: a, to: b, linewise: true };
    }

    if (QUOTES.test(which)) {
      const ls = lineStart(t, p), le = lineEnd(t, p);
      let open = -1, close = -1, i = ls;
      while (i < le) {
        if (t[i] === which) {
          const j = t.indexOf(which, i + 1);
          if (j < 0 || j >= le) break;
          if (p <= j) { open = i; close = j; break; }
          i = j + 1;
        } else i++;
      }
      if (open < 0) return null;
      return kind === "i" ? { from: open + 1, to: close } : { from: open, to: close + 1 };
    }

    const map = {
      "(": "(", ")": "(", b: "(",
      "[": "[", "]": "[",
      "{": "{", "}": "{", B: "{",
      "<": "<", ">": "<",
    };
    const pairs = { "(": ")", "[": "]", "{": "}", "<": ">" };
    const open = map[which];
    if (!open) return null;
    const close = pairs[open];
    let depth = 0, a = -1;
    for (let i = p; i >= 0; i--) {
      if (t[i] === close && i !== p) depth++;
      else if (t[i] === open) { if (depth === 0) { a = i; break; } depth--; }
    }
    /* Vim also searches forward on the current line when cursor is before the
       opening delimiter (e.g. `ci(` on `f` of `foo(bar)`). */
    if (a < 0) {
      const le = lineEnd(t, p);
      const j = t.indexOf(open, p);
      if (j >= 0 && j < le) a = j;
    }
    if (a < 0) return null;
    depth = 0;
    let b = -1;
    for (let i = a; i < t.length; i++) {
      if (t[i] === open) depth++;
      else if (t[i] === close) { depth--; if (depth === 0) { b = i; break; } }
    }
    if (b < 0) return null;
    return kind === "i" ? { from: a + 1, to: b } : { from: a, to: b + 1 };
  }

  /* ------------------------------------------------------------- operators - */

  function setReg(text, linewise) {
    S.reg = { text, linewise: !!linewise };
    if (S.useClip) {
      S.useClip = false;
      try { navigator.clipboard.writeText(text); } catch { /* ignore */ }
    }
  }

  const lineAt = (t, n) => {
    let i = 0;
    for (let k = 1; k < n; k++) {
      const e = t.indexOf("\n", i);
      if (e < 0) return i;
      i = e + 1;
    }
    return i;
  };

  function indentRange(map, a, b, op) {
    const t = map.text;
    const s = lineStart(t, a), e = lineEnd(t, b);
    const out = t.slice(s, e).split("\n").map((L) =>
      op === ">" ? "\t" + L : L.startsWith("\t") ? L.slice(1) : L.replace(/^ {1,8}/, "")
    ).join("\n");
    if (cut(map, s, e)) insText(out);
    const m2 = scan(S.el);
    caretTo(m2, firstNonBlank(m2.text, Math.min(s, m2.text.length)));
    setMode(NORMAL);
  }

  function runOperator(op, from, to, linewise) {
    const map = scan(S.el);
    const t = map.text;
    let a = Math.min(from, to), b = Math.max(from, to);
    if (linewise) { a = lineStart(t, a); b = lineEnd(t, b); }
    a = clamp(a, 0, t.length); b = clamp(b, 0, t.length);
    const body = t.slice(a, b);
    S.wantCol = null;

    if (op === "y") {
      setReg(body, linewise);
      caretTo(map, a);
      setMode(NORMAL);
      return;
    }
    if (op === ">" || op === "<") { indentRange(map, a, b, op); return; }
    if (op === "gu" || op === "gU" || op === "g~") {
      const out = op === "gu" ? body.toLowerCase()
        : op === "gU" ? body.toUpperCase()
        : body.replace(/[A-Za-z]/g, (c) => (c === c.toLowerCase() ? c.toUpperCase() : c.toLowerCase()));
      if (cut(map, a, b)) insText(out);
      const m2 = scan(S.el);
      caretTo(m2, clampNormal(m2, clamp(a, 0, m2.text.length)));
      setMode(NORMAL);
      return;
    }

    setReg(body, linewise);
    let ra = a, rb = b;
    if (linewise && op === "d") {
      if (rb < t.length) rb += 1;
      else if (ra > 0) ra -= 1;
    }
    cut(map, ra, rb);
    if (op === "c") {
      const m2 = scan(S.el);
      caretTo(m2, clamp(ra, 0, m2.text.length));
      setMode(INSERT, true);
    } else {
      const m2 = scan(S.el);
      const land = linewise
        ? firstNonBlank(m2.text, clamp(ra, 0, m2.text.length))
        : clampNormal(m2, clamp(ra, 0, m2.text.length));
      caretTo(m2, land);
      setMode(NORMAL);
    }
  }

  function clampNormal(map, p) {
    const t = map.text;
    const ls = lineStart(t, p), le = lineEnd(t, p);
    if (le > ls && p >= le) return le - 1;
    return clamp(p, 0, t.length);
  }

  async function doPaste(before, count, overrideReg) {
    let reg = overrideReg || S.reg;
    if (!overrideReg && S.useClip) {
      S.useClip = false;
      try { reg = { text: await navigator.clipboard.readText(), linewise: false }; }
      catch { /* keep the internal register */ }
    }
    if (!reg || !reg.text) return;
    const map = scan(S.el);
    const t = map.text;
    const ctx = here();
    const pos = ctx ? clampNormal(map, ctx.pos) : 0;
    const reps = Math.max(1, count || 1);
    S.wantCol = null;
    if (reg.linewise) {
      const unit = reg.text.replace(/\n$/, "");
      const block = Array(reps).fill(unit).join("\n");
      const targetLineStart = before ? lineStart(t, pos) : lineEnd(t, pos) + 1;
      if (before) {
        caretTo(map, lineStart(t, pos));
        insText(block + "\n");
      } else {
        caretTo(map, lineEnd(t, pos));
        insText("\n" + block);
      }
      const m2 = scan(S.el);
      const land = firstNonBlank(m2.text, clamp(targetLineStart, 0, m2.text.length));
      caretTo(m2, land);
      scrollCaretIntoView(m2, land);
    } else {
      const body = reg.text.repeat(reps);
      const insAt = before ? pos : Math.min(lineEnd(t, pos), pos + 1);
      caretTo(map, insAt);
      insText(body);
      const m2 = scan(S.el);
      const land = clampNormal(m2, clamp(insAt + body.length - 1, 0, m2.text.length));
      caretTo(m2, land);
      scrollCaretIntoView(m2, land);
    }
    setMode(NORMAL);
    refresh();
  }

  function scrollCaretAlign(align) {
    if (!S.el || !S.el.isConnected) return;
    const m = scan(S.el), c = here();
    if (!c) return;
    const p = S.mode === NORMAL ? clampNormal(m, c.pos) : c.pos;
    for (let sc = S.el; sc && sc !== document.body && sc !== document.documentElement; sc = sc.parentElement) {
      const cs = getComputedStyle(sc);
      if (!(sc.scrollHeight > sc.clientHeight + 1 && /auto|scroll/.test(cs.overflowY))) continue;
      const rect = caretRect(m, p);
      if (!rect) return;
      const box = sc.getBoundingClientRect();
      const viewTop = box.top + sc.clientTop;
      const contentTop = sc.scrollTop + rect.top - viewTop;
      const maxTop = Math.max(0, sc.scrollHeight - sc.clientHeight);
      const next = align === "top" ? contentTop - 4
        : align === "bottom" ? contentTop + rect.height - sc.clientHeight + 4
        : contentTop + rect.height / 2 - sc.clientHeight / 2;
      sc.scrollTop = clamp(next, 0, maxTop);
      return;
    }
  }

  function halfPageComposer(dir, count) {
    if (!S.el || !S.el.isConnected) return;
    const c = here();
    if (!c) return;
    const m = c.map, t = m.text;
    const cs = getComputedStyle(S.el);
    const lh = parseFloat(cs.lineHeight) || (parseFloat(cs.fontSize) * 1.4) || 20;
    const lines = Math.max(1, Math.floor(S.el.clientHeight / lh / 2)) * Math.max(1, count || 1);
    const visual = S.mode === VISUAL || S.mode === VLINE;
    const cur = visual ? clamp(S.vpos, 0, t.length) : clampNormal(m, c.pos);
    const moved = dir > 0 ? downLine(t, cur, lines, 0) : upLine(t, cur, lines, 0);
    const to = firstNonBlank(t, moved);
    S.wantCol = null;
    if (visual) {
      S.vpos = clampNormal(m, to);
      paintVisual();
    } else {
      const land = clampNormal(m, to);
      caretTo(m, land);
      scrollCaretIntoView(m, land);
    }
    refresh();
  }

  /* --------------------------------------------------------------- motions - */

  function motionFor(k, t, pos, count, forOp) {
    const vertical = k === "j" || k === "k";
    const want = vertical ? (S.wantCol != null ? S.wantCol : pos - lineStart(t, pos)) : null;
    switch (k) {
      case "h": return { to: Math.max(lineStart(t, pos), pos - count) };
      case "l": return { to: Math.min(lineEnd(t, pos), pos + count) };
      case " ": return { to: Math.min(t.length, pos + count) };
      case "j": {
        if (forOp && lineEnd(t, pos) >= t.length) return null;
        return { to: downLine(t, pos, count, want), linewise: true, vertical: true, want };
      }
      case "k": {
        if (forOp && lineStart(t, pos) === 0) return null;
        return { to: upLine(t, pos, count, want), linewise: true, vertical: true, want };
      }
      case "+": {
        if (forOp && lineEnd(t, pos) >= t.length) return null;
        return { to: firstNonBlank(t, downLine(t, pos, count, 0)), linewise: true };
      }
      case "-": {
        if (forOp && lineStart(t, pos) === 0) return null;
        return { to: firstNonBlank(t, upLine(t, pos, count, 0)), linewise: true };
      }
      case "w": { let p = pos; for (let i = 0; i < count; i++) p = wordFwd(t, p, false, forOp && i === count - 1); return { to: p }; }
      case "W": { let p = pos; for (let i = 0; i < count; i++) p = wordFwd(t, p, true, forOp && i === count - 1); return { to: p }; }
      case "b": { let p = pos; for (let i = 0; i < count; i++) p = wordBack(t, p, false); return { to: p }; }
      case "B": { let p = pos; for (let i = 0; i < count; i++) p = wordBack(t, p, true); return { to: p }; }
      case "e": { let p = pos; for (let i = 0; i < count; i++) p = wordEnd(t, p, false); return { to: p, inclusive: true }; }
      case "E": { let p = pos; for (let i = 0; i < count; i++) p = wordEnd(t, p, true); return { to: p, inclusive: true }; }
      case "0": return { to: lineStart(t, pos) };
      case "^": return { to: firstNonBlank(t, pos) };
      case "$": { let p = pos; for (let i = 1; i < count; i++) p = downLine(t, p, 1, 0); return { to: lineEnd(t, p), inclusive: true, want: Infinity }; }
      case "G": return { to: firstNonBlank(t, lineAt(t, count > 1 ? count : Number.MAX_SAFE_INTEGER)), linewise: true };
      case "{": return { to: paraBack(t, pos, count) };
      case "}": return { to: paraFwd(t, pos, count) };
      case "%": { const m = matchPair(t, pos); return m == null ? null : { to: m, inclusive: true }; }
      case ";": case ",": {
        if (!S.lastFind) return null;
        let { cmd, ch } = S.lastFind;
        if (k === ",") cmd = { f: "F", F: "f", t: "T", T: "t" }[cmd];
        const r = findChar(t, pos, cmd, ch, count, true);
        return r == null ? null : { to: r, inclusive: cmd === "f" || cmd === "t" };
      }
      default: return null;
    }
  }

  function motionRange(m, pos, len) {
    if (m.inclusive) {
      if (m.to >= pos) return [pos, Math.min(len, m.to + 1)];
      return [m.to, Math.min(len, pos + 1)];
    }
    return [pos, m.to];
  }

  function applyMotion(m, pos, makeMotion) {
    if (!m) { reset(); refresh(); return; }
    const map = scan(S.el);
    if (S.operator) {
      const op = S.operator;
      S.operator = null;
      const [from, to] = motionRange(m, pos, map.text.length);
      if (op !== "y") {
        const repeatFn = makeMotion
          ? () => {
              const m0 = scan(S.el), c0 = here();
              if (!c0) return;
              const p0 = clampNormal(m0, c0.pos);
              const rm = makeMotion(m0.text, p0);
              if (!rm) return;
              const [rf, rt] = motionRange(rm, p0, m0.text.length);
              runOperator(op, rf, rt, !!rm.linewise);
            }
          : () => runOperator(op, from, to, !!m.linewise);
        recordDot(repeatFn, op === "c");
      }
      runOperator(op, from, to, !!m.linewise);
    } else if (S.mode === VISUAL || S.mode === VLINE) {
      S.wantCol = m.vertical ? m.want : (m.want === Infinity ? Infinity : null);
      S.vpos = clampNormal(map, m.to);
      paintVisual();
    } else {
      S.wantCol = m.vertical ? m.want : (m.want === Infinity ? Infinity : null);
      const to = clampNormal(map, m.to);
      caretTo(map, to);
      scrollCaretIntoView(map, to);
    }
    S.count = ""; S.opCount = "";
    refresh();
  }

  /* ------------------------------------------------------------------ dot -- */

  function recordDot(run, isInsert) { S.dot = { run, insert: null, isInsert: !!isInsert }; }

  /* ---------------------------------------------------------------- modes -- */

  function setMode(m, startRecording) {
    S.mode = m;
    if (m !== INSERT) S.rec = null;
    else if (startRecording) S.rec = [];
    if (S.el) {
      if (m === NORMAL) {
        const map = scan(S.el), ctx = here();
        if (ctx) {
          const to = clampNormal(map, ctx.pos);
          caretTo(map, to);
          scrollCaretIntoView(map, to);
        }
      } else if (m === INSERT) {
        scrollCaretIntoView();
      }
    }
    refresh();
  }

  function reset() {
    S.count = ""; S.opCount = ""; S.operator = null; S.pending = null; S.useClip = false;
  }

  const takeCount = () => {
    const n = parseInt(S.count || "0", 10) || 0;
    const o = parseInt(S.opCount || "0", 10) || 0;
    S.count = ""; S.opCount = "";
    const total = (n || 1) * (o || 1);
    return total < 1 ? 1 : total;
  };

  /* --------------------------------------------------------- visual paint - */

  function paintVisual() {
    if (!S.el) return;
    const m = scan(S.el), t = m.text;
    if (S.mode === VLINE) {
      const a = Math.min(S.anchor, S.vpos), b = Math.max(S.anchor, S.vpos);
      select(m, lineStart(t, a), lineEnd(t, b));
    } else {
      const a = S.anchor, b = S.vpos;
      if (b >= a) select(m, a, Math.min(t.length, b + 1));
      else select(m, Math.min(t.length, a + 1), b);
    }
    scrollCaretIntoView(m, S.vpos);
  }

  function visualRange() {
    const m = scan(S.el), t = m.text;
    const a = Math.min(S.anchor, S.vpos), b = Math.max(S.anchor, S.vpos);
    return S.mode === VLINE
      ? { from: lineStart(t, a), to: lineEnd(t, b), linewise: true }
      : { from: a, to: Math.min(t.length, b + 1), linewise: false };
  }

  function collapse() {
    const m = scan(S.el);
    caretTo(m, clampNormal(m, S.vpos));
  }

  function openLine(open) {
    const m = scan(S.el), c = here();
    if (!c) return;
    const p = clampNormal(m, c.pos);
    if (open === "o") {
      caretTo(m, lineEnd(m.text, p));
      hardBreak();
    } else {
      caretTo(m, lineStart(m.text, p));
      hardBreak();
      const m2 = scan(S.el), c2 = here();
      if (c2) caretTo(m2, Math.max(0, lineStart(m2.text, c2.pos) - 1));
    }
    S.wantCol = null;
  }

  function joinLines(count, addSpace) {
    const c0 = here();
    if (!c0) return;
    const p = clampNormal(c0.map, c0.pos);
    let joinAt = p;
    for (let i = 0; i < count - 1; i++) {
      const m = scan(S.el);
      const le = lineEnd(m.text, p);
      if (le >= m.text.length) break;
      let e = le + 1;
      if (addSpace) while (e < m.text.length && HWS.test(m.text[e])) e++;
      const prevChar = le > lineStart(m.text, p) ? m.text[le - 1] : "";
      const nextChar = e < m.text.length ? m.text[e] : "";
      const needSpace = addSpace && prevChar !== "" && !HWS.test(prevChar) && nextChar !== "" && nextChar !== "\n" && nextChar !== ")";
      joinAt = le;
      if (cut(m, le, e) && needSpace) {
        caretTo(scan(S.el), le);
        insRaw(" ");
        syncPM();
      }
    }
    const m2 = scan(S.el);
    S.wantCol = null;
    caretTo(m2, clampNormal(m2, joinAt));
  }

  /* ------------------------------------------------------------- commands -- */

  function handleKey(k) {
    const ctx = here();
    if (!ctx) return;
    const map = ctx.map, t = map.text;
    const visual = S.mode === VISUAL || S.mode === VLINE;
    const pos = visual ? clamp(S.vpos, 0, t.length) : clampNormal(map, ctx.pos);

    /* ---- pending single-character consumers ---- */
    if (S.pending === "r") {
      S.pending = null;
      if (k !== "Enter" && k.length !== 1) { reset(); refresh(); return; }
      if (visual) {
        const r = visualRange();
        const ch = k === "Enter" ? "\n" : k;
        const body = t.slice(r.from, r.to);
        const out = ch === "\n" ? "\n" : body.replace(/[^\n]/g, ch);
        if (cut(map, r.from, r.to)) insText(out);
        const m2 = scan(S.el);
        caretTo(m2, clampNormal(m2, clamp(r.from, 0, m2.text.length)));
        setMode(NORMAL);
        refresh();
        return;
      }
      const n = takeCount();
      const run = () => {
        const m = scan(S.el), c = here();
        if (!c) return;
        const p = clampNormal(m, c.pos);
        const b = Math.min(lineEnd(m.text, p), p + n);
        if (b <= p) return;
        if (k === "Enter") {
          cut(m, p, b);
          caretTo(scan(S.el), p);
          hardBreak();
          const m2 = scan(S.el);
          caretTo(m2, firstNonBlank(m2.text, Math.min(m2.text.length, p + 1)));
        } else {
          if (cut(m, p, b)) { insRaw(k.repeat(b - p)); syncPM(); }
          const m2 = scan(S.el);
          caretTo(m2, clampNormal(m2, b - 1));
        }
        S.wantCol = null;
      };
      recordDot(run, false); run(); setMode(NORMAL); refresh(); return;
    }
    if (S.pending === "z") {
      S.pending = null;
      if (k === "z") scrollCaretAlign("center");
      else if (k === "t") scrollCaretAlign("top");
      else if (k === "b") scrollCaretAlign("bottom");
      reset(); refresh(); return;
    }
    if (S.pending === "f" || S.pending === "F" || S.pending === "t" || S.pending === "T") {
      const cmd = S.pending; S.pending = null;
      if (k.length !== 1) { reset(); refresh(); return; }
      const n = takeCount();
      S.lastFind = { cmd, ch: k };
      const make = (txt, p0) => {
        const r = findChar(txt, p0, cmd, k, n, false);
        return r == null ? null : { to: r, inclusive: cmd === "f" || cmd === "t" };
      };
      applyMotion(make(t, pos), pos, make);
      return;
    }
    if (S.pending === "reg") {
      S.pending = null;
      S.useClip = (k === "+" || k === "*");
      refresh(); return;
    }
    if (S.pending === "i" || S.pending === "a") {
      const kind = S.pending; S.pending = null;
      const ob = textObject(t, pos, kind, k);
      if (!ob) { reset(); refresh(); return; }
      if (S.operator) {
        const op = S.operator; S.operator = null;
        if (op !== "y") {
          recordDot(() => {
            const m0 = scan(S.el), c0 = here();
            if (!c0) return;
            const ob0 = textObject(m0.text, clampNormal(m0, c0.pos), kind, k);
            if (ob0) runOperator(op, ob0.from, ob0.to, !!ob0.linewise);
          }, op === "c");
        }
        runOperator(op, ob.from, ob.to, !!ob.linewise);
      } else if (visual) {
        if (ob.to > ob.from) {
          S.anchor = ob.from; S.vpos = ob.to - 1;
          if (ob.linewise) S.mode = VLINE;
          paintVisual();
        }
      }
      refresh(); return;
    }
    if (S.pending === "g") {
      S.pending = null;
      if (k === "g") {
        const n = (S.count || S.opCount) ? takeCount() : 0;
        const make = (txt) => ({ to: firstNonBlank(txt, lineAt(txt, n || 1)), linewise: true });
        applyMotion(make(t), pos, make);
        return;
      }
      if (k === "u" || k === "U" || k === "~") {
        const gop = "g" + k;
        if (visual) {
          const r = visualRange();
          runOperator(gop, r.from, r.to, r.linewise);
        } else if (S.operator === gop) {
          /* gugu / gUgU / g~g~ -> linewise */
          const n = takeCount();
          S.operator = null;
          const run = () => {
            const m0 = scan(S.el), c0 = here();
            if (!c0) return;
            const p0 = clampNormal(m0, c0.pos);
            runOperator(gop, lineStart(m0.text, p0), lineEnd(m0.text, downLine(m0.text, p0, n - 1, 0)), true);
          };
          recordDot(run, false);
          run();
        } else if (!S.operator) {
          S.operator = gop;
          S.opCount = S.count; S.count = "";
        } else {
          reset();
        }
        refresh(); return;
      }
      if (k === "e" || k === "E") {
        const n = takeCount(), big = k === "E";
        const make = (txt, p0) => {
          let q = p0;
          for (let i = 0; i < n; i++) q = wordEndBack(txt, q, big);
          return { to: q, inclusive: true };
        };
        applyMotion(make(t, pos), pos, make);
        return;
      }
      if (k === "_") {
        const n = takeCount();
        const make = (txt, p0) => {
          const lineP = n > 1 ? downLine(txt, p0, n - 1, 0) : p0;
          return { to: lastNonBlank(txt, lineP), inclusive: true };
        };
        applyMotion(make(t, pos), pos, make);
        return;
      }
      if (k === "J" && !S.operator) {
        const n = Math.max(2, takeCount());
        const run = () => joinLines(n, false);
        recordDot(run, false);
        run();
        scrollCaretIntoView();
        refresh(); return;
      }
      reset(); refresh(); return;
    }

    /* ---- counts, registers ---- */
    if (/[1-9]/.test(k) || (k === "0" && S.count)) { S.count += k; refresh(); return; }
    if (k === '"' && !S.operator) { S.pending = "reg"; refresh(); return; }

    /* ---- visual-only shorthands ---- */
    if (visual) {
      if (k === "o") {
        const a = S.anchor; S.anchor = S.vpos; S.vpos = a;
        paintVisual(); refresh(); return;
      }
      if (k === "x" || k === "s" || k === "d" || k === "c" || k === "y" || k === ">" || k === "<") {
        const r = visualRange();
        const op = k === "x" ? "d" : k === "s" ? "c" : k;
        runOperator(op, r.from, r.to, r.linewise);
        refresh(); return;
      }
      if (k === "X" || k === "D" || k === "C" || k === "S" || k === "Y") {
        const r = visualRange();
        const op = (k === "X" || k === "D") ? "d" : (k === "C" || k === "S") ? "c" : "y";
        runOperator(op, r.from, r.to, true);
        refresh(); return;
      }
      if (k === "~" || k === "u" || k === "U") {
        const r = visualRange();
        const op = k === "~" ? "g~" : k === "u" ? "gu" : "gU";
        runOperator(op, r.from, r.to, r.linewise);
        refresh(); return;
      }
      if (k === "J") {
        const r = visualRange();
        const lines = t.slice(lineStart(t, r.from), lineEnd(t, Math.max(r.from, r.to - 1))).split("\n").length;
        caretTo(map, lineStart(t, r.from));
        setMode(NORMAL);
        joinLines(Math.max(2, lines), true);
        refresh(); return;
      }
      if (k === "p" || k === "P") {
        const r = visualRange();
        const savedReg = S.reg;
        const wantClip = S.useClip;
        S.useClip = false;
        const replaced = { text: t.slice(r.from, r.to), linewise: r.linewise };
        (async () => {
          let toPut = savedReg;
          if (wantClip) {
            try { toPut = { text: await navigator.clipboard.readText(), linewise: false }; }
            catch { /* keep savedReg */ }
          }
          cut(scan(S.el), r.from, r.to);
          const m2 = scan(S.el);
          caretTo(m2, clamp(r.from, 0, m2.text.length));
          if (toPut && toPut.text) {
            if (toPut.linewise && !r.linewise) {
              insText("\n" + toPut.text.replace(/\n$/, "") + "\n");
            } else {
              insText(toPut.text);
            }
          }
          if (k === "p") S.reg = replaced;
          const m3 = scan(S.el);
          caretTo(m3, clampNormal(m3, clamp(r.from, 0, m3.text.length)));
          setMode(NORMAL);
          refresh();
        })();
        return;
      }
      if (k === "r") { S.pending = "r"; refresh(); return; }
      if (k === "v") { if (S.mode === VISUAL) { setMode(NORMAL); collapse(); } else { S.mode = VISUAL; paintVisual(); } refresh(); return; }
      if (k === "V") { if (S.mode === VLINE) { setMode(NORMAL); collapse(); } else { S.mode = VLINE; paintVisual(); } refresh(); return; }
    }

    /* ---- doubled guu / gUU / g~~ ---- */
    if ((S.operator === "gu" && k === "u") || (S.operator === "gU" && k === "U") || (S.operator === "g~" && k === "~")) {
      const op = S.operator;
      const n = takeCount();
      S.operator = null;
      const run = () => {
        const m0 = scan(S.el), c0 = here();
        if (!c0) return;
        const p0 = clampNormal(m0, c0.pos);
        runOperator(op, lineStart(m0.text, p0), lineEnd(m0.text, downLine(m0.text, p0, n - 1, 0)), true);
      };
      recordDot(run, false);
      run();
      refresh(); return;
    }

    /* ---- operators ---- */
    if (k === "d" || k === "c" || k === "y" || k === ">" || k === "<") {
      if (S.operator === k) {                       /* dd cc yy >> << */
        const n = takeCount();
        S.operator = null;
        const run = () => {
          const m0 = scan(S.el), c0 = here();
          if (!c0) return;
          const p0 = clampNormal(m0, c0.pos);
          runOperator(k, lineStart(m0.text, p0), lineEnd(m0.text, downLine(m0.text, p0, n - 1, 0)), true);
        };
        if (k !== "y") recordDot(run, k === "c");
        run();
        refresh(); return;
      }
      if (S.operator) { reset(); refresh(); return; }
      S.operator = k;
      S.opCount = S.count; S.count = "";
      refresh(); return;
    }
    if (k === "g") { S.pending = "g"; refresh(); return; }
    if (k === "i" || k === "a") {
      if (S.operator || visual) { S.pending = k; refresh(); return; }
      const cmd = k;
      const run = () => {
        const m = scan(S.el), c = here();
        if (!c) return;
        const p = clampNormal(m, c.pos);
        caretTo(m, cmd === "a" ? Math.min(lineEnd(m.text, p), p + 1) : p);
        S.wantCol = null;
      };
      run();
      recordDot(run, true);
      setMode(INSERT, true);
      refresh(); return;
    }

    /* ---- operator-pending: only f/F/t/T, G, and motions are valid ---- */
    if (S.operator) {
      if (k === "f" || k === "F" || k === "t" || k === "T") { S.pending = k; refresh(); return; }
      if (k === "G") {
        const n = (S.count || S.opCount) ? takeCount() : 0;
        const make = (txt) => ({ to: firstNonBlank(txt, n ? lineAt(txt, n) : lineStart(txt, txt.length)), linewise: true });
        applyMotion(make(t), pos, make);
        return;
      }
      const n = takeCount();
      if (S.operator === "c" && (k === "w" || k === "W")) {
        const big = k === "W";
        const make = (txt, p0) => {
          if (txt[p0] === "\n" || p0 >= txt.length) return { to: p0 };
          if (HWS.test(txt[p0])) {
            /* cw on horizontal whitespace changes just the whitespace up to the
               next non-blank on the same line (or end of line). */
            let q = p0;
            const le = lineEnd(txt, p0);
            while (q < le && HWS.test(txt[q])) q++;
            if (n === 1) return { to: q };
            q = wordEndCur(txt, q, big);
            for (let i = 2; i < n; i++) q = wordEnd(txt, q, big);
            return { to: q, inclusive: true };
          }
          let q = wordEndCur(txt, p0, big);
          for (let i = 1; i < n; i++) q = wordEnd(txt, q, big);
          return { to: q, inclusive: true };
        };
        applyMotion(make(t, pos), pos, make);
        return;
      }
      const make = (txt, p0) => motionFor(k, txt, p0, n, true);
      const m = make(t, pos);
      if (m) { applyMotion(m, pos, make); return; }
      reset();
      refresh();
      return;
    }

    switch (k) {
      case "f": case "F": case "t": case "T": S.pending = k; refresh(); return;
      case "z": S.pending = "z"; refresh(); return;
      case "I": {
        const run = () => {
          const m = scan(S.el), c = here();
          if (!c) return;
          caretTo(m, firstNonBlank(m.text, clampNormal(m, c.pos)));
          S.wantCol = null;
        };
        run();
        recordDot(run, true);
        setMode(INSERT, true);
        break;
      }
      case "A": {
        const run = () => {
          const m = scan(S.el), c = here();
          if (!c) return;
          caretTo(m, lineEnd(m.text, clampNormal(m, c.pos)));
          S.wantCol = null;
        };
        run();
        recordDot(run, true);
        setMode(INSERT, true);
        break;
      }
      case "o": case "O": {
        const open = k;
        const run = () => openLine(open);
        run();
        recordDot(run, true);
        setMode(INSERT, true);
        break;
      }
      case "x": {
        const n = takeCount();
        const run = () => {
          const m = scan(S.el), c = here();
          if (!c) return;
          const p = clampNormal(m, c.pos);
          const b = Math.min(lineEnd(m.text, p), p + n);
          if (b <= p) return;
          setReg(m.text.slice(p, b), false);
          cut(m, p, b);
          const m2 = scan(S.el);
          S.wantCol = null;
          caretTo(m2, clampNormal(m2, p));
        };
        recordDot(run, false); run(); break;
      }
      case "X": {
        const n = takeCount();
        const run = () => {
          const m = scan(S.el), c = here();
          if (!c) return;
          const p = clampNormal(m, c.pos), a = Math.max(lineStart(m.text, p), p - n);
          if (p <= a) return;
          setReg(m.text.slice(a, p), false);
          cut(m, a, p);
          const m2 = scan(S.el);
          S.wantCol = null;
          caretTo(m2, clampNormal(m2, a));
        };
        recordDot(run, false); run(); break;
      }
      case "D": {
        const n = takeCount();
        const run = () => {
          const m = scan(S.el), c = here();
          if (!c) return;
          const p = clampNormal(m, c.pos);
          const endP = n > 1 ? downLine(m.text, p, n - 1, 0) : p;
          runOperator("d", p, lineEnd(m.text, endP), false);
        };
        recordDot(run, false); run(); break;
      }
      case "C": {
        const n = takeCount();
        const run = () => {
          const m = scan(S.el), c = here();
          if (!c) return;
          const p = clampNormal(m, c.pos);
          const endP = n > 1 ? downLine(m.text, p, n - 1, 0) : p;
          runOperator("c", p, lineEnd(m.text, endP), false);
        };
        recordDot(run, true); run(); break;
      }
      case "Y": { const n = takeCount(); runOperator("y", lineStart(t, pos), lineEnd(t, downLine(t, pos, n - 1, 0)), true); break; }
      case "s": {
        const n = takeCount();
        const run = () => {
          const m = scan(S.el), c = here();
          if (!c) return;
          const p = clampNormal(m, c.pos);
          runOperator("c", p, Math.min(lineEnd(m.text, p), p + n), false);
        };
        recordDot(run, true); run(); break;
      }
      case "S": {
        const n = takeCount();
        const run = () => {
          const m = scan(S.el), c = here();
          if (!c) return;
          const p = clampNormal(m, c.pos);
          runOperator("c", lineStart(m.text, p), lineEnd(m.text, downLine(m.text, p, n - 1, 0)), true);
        };
        recordDot(run, true); run(); break;
      }
      case "p": case "P": {
        const before = k === "P", n = takeCount();
        recordDot(() => { void doPaste(before, n); }, false);
        void doPaste(before, n);
        return;
      }
      case "r": S.pending = "r"; refresh(); return;
      case "~": {
        const n = takeCount();
        const run = () => {
          const m = scan(S.el), c = here();
          if (!c) return;
          const p = clampNormal(m, c.pos);
          const b = Math.min(lineEnd(m.text, p), p + n);
          if (b <= p) return;
          const body = m.text.slice(p, b).replace(/[A-Za-z]/g, (ch) => (ch === ch.toLowerCase() ? ch.toUpperCase() : ch.toLowerCase()));
          if (cut(m, p, b)) { insRaw(body); syncPM(); }
          const m2 = scan(S.el);
          S.wantCol = null;
          caretTo(m2, clampNormal(m2, b));
        };
        recordDot(run, false); run(); break;
      }
      case "J": {
        const n = Math.max(2, takeCount());
        const run = () => joinLines(n, true);
        recordDot(run, false); run(); break;
      }
      case "u": { const n = takeCount(); for (let i = 0; i < n; i++) undo(); S.wantCol = null; setMode(NORMAL); break; }
      case "v": { S.anchor = pos; S.vpos = pos; S.mode = VISUAL; paintVisual(); break; }
      case "V": { S.anchor = pos; S.vpos = pos; S.mode = VLINE; paintVisual(); break; }
      case ".": {
        if (S.dot && S.dot.run) {
          S.dot.run();
          if (S.dot.isInsert) {
            if (S.dot.insert) insText(S.dot.insert);
            const m2 = scan(S.el), c2 = here();
            if (c2) {
              const step = S.dot.insert ? 1 : 0;
              caretTo(m2, clampNormal(m2, Math.max(lineStart(m2.text, c2.pos), c2.pos - step)));
            }
            setMode(NORMAL);
          }
        }
        break;
      }
      case "G": {
        const n = parseInt(S.count || "0", 10) || 0;
        S.count = "";
        applyMotion({ to: firstNonBlank(t, n ? lineAt(t, n) : lineStart(t, t.length)), linewise: true }, pos);
        return;
      }
      default: {
        const n = takeCount();
        const m = motionFor(k, t, pos, n, false);
        if (m) { applyMotion(m, pos); return; }
        S.count = "";
        refresh();
        return;
      }
    }
    S.count = "";
    scrollCaretIntoView();
    refresh();
  }

  /* ------------------------------------------------------------ sequences -- */

  /* Graphide's key trees (gred-rs presets/gred.toml, the `gred` preset with
     editing = "vim", leader <Space>), owned here in Normal and Visual mode
     and, with nothing editable focused, everywhere in the app.

     T3's keybinding layer takes one chord per binding and no sequences, so a
     completed sequence is turned into one synthetic Ctrl+Alt+Shift chord
     dispatched at `window`, which ~/.t3/userdata/keybindings.json binds to the
     T3 command. Dispatched at window, T3's `editableFocus` context is false,
     and the event never reaches this file's own listener on `document` (and
     is untrusted besides), so it cannot feed back.

     Each row: the sequence in gred.toml notation, the chord key to dispatch
     (null where T3 has no counterpart: the sequence is still consumed, and a
     message says so), and gred.toml's which-key description. Rows are in
     gred.toml's order, which is the order the hint panel lists them in. */
  const SEQ_ROWS = [
    /* Graphide opens a fuzzy agent picker here. T3 has none: its command
       palette holds commands only, no threads, so pointing this at the
       palette put a wrong action under the key. <leader>1 to <leader>9 below
       are the switch that T3 can actually do. */
    ["<leader><leader>", null, "switch agent"],
    /* T3's thread.jump.1 to 9, which Graphide has no key for: the fast agent
       switch, under the leader so it is found beside the rest. */
    ["<leader>1", "1", "agent 1"],
    ["<leader>2", "2", "agent 2"],
    ["<leader>3", "3", "agent 3"],
    ["<leader>4", "4", "agent 4"],
    ["<leader>5", "5", "agent 5"],
    ["<leader>6", "6", "agent 6"],
    ["<leader>7", "7", "agent 7"],
    ["<leader>8", "8", "agent 8"],
    ["<leader>9", "9", "agent 9"],
    ["<leader>/", "/", "fuzzy find here"],
    ["<leader>sf", "f", "files"],
    ["<leader>sg", "g", "grep"],
    ["<leader>sw", null, "the word here"],
    ["<leader>sa", null, "agents' transcripts"],
    ["<leader>sh", null, "help"],
    ["<leader>sk", null, "keymaps"],
    ["<leader>sc", "c", "commands"],
    ["<leader>sm", null, "marks"],
    ["<leader>s.", null, "recent"],
    ["<leader>sp", ";", "recent projects"],
    ["<leader>sr", null, "resume the last search"],
    ["<leader>ss", null, "every search"],
    ["<leader>so", null, "settings"],
    ["<leader>an", "n", "new agent"],
    ["<leader>aN", "o", "new agent, the other of Claude Code and Codex"],
    ["<leader>ah", "m", "the new agent: Claude Code, Codex or a plugin's"],
    /* gred.toml binds agent.place to <C-,> as well, which keybindings.json
       sends to composer.workspace, so this is the same action by its tree key. */
    ["<leader>ai", ";", "where the new agent starts"],
    ["<leader>ad", null, "the agent definition the new agent starts as"],
    ["<leader>aL", null, "the launch script the new agent runs through"],
    ["<leader>ay", "y", "Skip permissions on or off for the new agent"],
    ["<leader>ar", "@agent.refresh", "refresh agent"],
    ["<leader>af", null, "fork the conversation"],
    ["<leader>aw", "w", "its worktree"],
    ["<leader>al", "l", "land its work"],
    ["<leader>am", "m", "its model and effort"],
    ["<leader>ae", "e", "step its effort"],
    ["<leader>aF", null, "fast mode on or off"],
    ["<leader>ak", "k", "stop"],
    ["<leader>ap", "p", "pause or resume"],
    ["<leader>aR", null, "resume agents stopped by a usage limit"],
    ["<leader>ab", null, "bump agents stopped by an API error"],
    ["<leader>ac", "h", "your other computers"],
    ["<leader>aT", "i", "pin to the top of the list, or unpin"],
    ["<leader>a!", "@attention.high", "mark important, or not"],
    ["<leader>at", "t", "its terminal, or back to its page"],
    ["<leader>av", "v", "the list over the agent, or alone"],
    ["<leader>q", null, "requests for you"],
    ["<leader>m", null, "Graph"],
    ["<leader>T", null, "tests"],
    ["<leader>hs", null, "accept the hunk"],
    ["<leader>hr", null, "reject the hunk"],
    ["<leader>hS", null, "accept the file"],
    ["<leader>hR", null, "reject the file"],
    ["<leader>hu", null, "undo the last accept"],
    ["<leader>hp", "d", "preview the hunk"],
    ["<leader>hb", null, "which agent wrote this"],
    ["<leader>tt", "a", "dark or light theme"],
    ["<leader>tp", "@attention.high", "toggle high priority"],
    ["<leader>t!", "@attention.critical", "toggle critical priority"],
    ["<leader>tb", "@attention.background", "toggle background agent"],
    ["<leader>tB", "@attention.bgView", "toggle background agents view"],
    ["<leader>tc", null, "buttons and keys in words, or neither"],
    ["<leader>tn", null, "Vim engine or Neovim"],
    ["<leader>tp", null, "frame times"],
    ["<leader>tm", null, "reduced motion"],
    ["<leader>tb", null, "agent blame"],
    ["<leader>tw", "r", "the next layout"],
    ["<leader>rn", null, "rename"],
    ["<leader>ds", null, "symbols here"],
    ["<leader>ws", null, "symbols everywhere"],
    ["<leader>D", null, "type definition"],
    ["<leader>cd", null, "the line's diagnostics"],
    ["<leader>ca", null, "code actions"],
    ["<leader>cf", null, "format the file"],

    /* The direction is worked out from where the panes are, not from T3's
       ring: see the panes section below. */
    ["<C-w>h", "@pane.left", "focus left"],
    ["<C-w>j", "@pane.down", "focus down"],
    ["<C-w>k", "@pane.up", "focus up"],
    ["<C-w>l", "@pane.right", "focus right"],
    /* Vim's own next and previous window. gred leaves them out, but a dead
       <C-w>w is worse than the ring, which is the one movement T3 has. */
    ["<C-w>w", "@pane.next", "the next pane"],
    ["<C-w>p", "@pane.prev", "the previous pane"],
    ["<C-w>s", "s", "split"],
    ["<C-w>v", "b", "split vertically"],
    ["<C-w>q", "@pane.close", "quit the pane"],
    ["<C-w>c", "@pane.close", "close the pane"],
    ["<C-w>o", "@pane.only", "close every other pane"],
    ["<C-w>=", null, "equal sizes"],
    ["<C-w>x", null, "exchange with the next pane"],
    ["<C-w>H", null, "move to the far left"],
    ["<C-w>J", null, "move to the bottom"],
    ["<C-w>K", null, "move to the top"],
    ["<C-w>L", null, "move to the far right"],
    ["<C-w>>", null, "wider"],
    ["<C-w><lt>", null, "narrower"],
    ["<C-w>+", null, "taller"],
    ["<C-w>-", null, "shorter"],
    ["<C-w>T", "u", "into a new tab"],

    /* g is shared with the vim layer: only these second keys are the app's.
       Any other key after g (g u U ~ e E _) is replayed into vim's own g. */
    ["gt", ".", "next tab"],
    ["gT", ",", "previous tab"],
    ["ga", "j", "add to the composer's context"],
    ["gd", null, "definition"],
    ["gD", null, "declaration"],
    ["grr", null, "references"],
    ["gri", null, "implementations"],
    ["grt", null, "type definition"],
    ["grn", null, "rename"],
    ["gra", null, "code actions"],

    ["]q", null, "next request for you"],
    ["[q", null, "previous request for you"],
    ["]a", ".", "next running agent"],
    ["[a", ",", "previous running agent"],
    ["]d", null, "next diagnostic"],
    ["[d", null, "previous diagnostic"],
  ];

  /* gred.toml [groups], the which-key names of the prefixes. */
  const SEQ_GROUPS = {
    "<leader>": "Leader",
    "<leader>s": "[S]earch",
    "<leader>a": "[A]gents",
    "<leader>h": "Git [H]unk",
    "<leader>t": "[T]oggle",
    "<leader>r": "[R]ename",
    "<leader>d": "[D]ocument",
    "<leader>w": "[W]orkspace",
    "<leader>c": "[C]ode",
    "<C-w>": "Windows",
    "]": "Next",
    "[": "Previous",
    "g": "Go to",
    "gr": "Code",
  };

  /* gred notation -> the e.key values pressed. <C-w> stays one token. */
  function seqTokens(str) {
    const out = [];
    let s = String(str);
    while (s.length) {
      const m = /^<(leader|Space|C-w|lt|Esc)>/i.exec(s);
      if (m) {
        const w = m[1].toLowerCase();
        out.push(w === "leader" || w === "space" ? " " : w === "c-w" ? "<C-w>" : w === "lt" ? "<" : "Escape");
        s = s.slice(m[0].length);
      } else { out.push(s[0]); s = s.slice(1); }
    }
    return out;
  }
  const seqName = (toks) => toks.map((k) => (k === " " ? "<leader>" : k === "<" ? "<lt>" : k)).join("");

  /* The trie. A node is { kids: Map(key -> node), leaf: {chord, desc}|null,
     name: the sequence so far, group: its which-key name }. */
  const SEQ_ROOT = { kids: new Map(), leaf: null, name: "", group: "" };
  for (const [seq, to, desc] of SEQ_ROWS) {
    const toks = seqTokens(seq);
    let n = SEQ_ROOT;
    for (let i = 0; i < toks.length; i++) {
      let c = n.kids.get(toks[i]);
      if (!c) {
        const name = seqName(toks.slice(0, i + 1));
        c = { kids: new Map(), leaf: null, name, group: SEQ_GROUPS[name] || "" };
        n.kids.set(toks[i], c);
      }
      n = c;
    }
    /* A row points at a T3 command by its chord, or at one of this file's own
       acts by @name (the panes), or at nothing T3 has. */
    n.leaf = to && to[0] === "@" ? { chord: null, act: to.slice(1), desc } : { chord: to, act: null, desc };
  }
  /* Bare keys that start a tree. Nothing else bare is taken, so T3's own
     bare keys (the usage page's c, t, l) keep working. */
  const SEQ_STARTS = new Set([" ", "g", "]", "["]);

  const MOD_KEYS = /^(Shift|Control|Alt|AltGraph|Meta|OS|CapsLock|NumLock|ScrollLock|Fn|Hyper|Super)$/;

  const SEQ = {
    node: null,      // the pending trie node, null when nothing is pending
    local: false,    // started in the composer (so a bare g can go back to vim)
    timer: 0,
    flash: "",       // a short message for the hint panel
    flashTimer: 0,
    show: false,     // the hint panel has waited TIMEOUTLEN_MS and may paint
    showTimer: 0,
    sent: 0,         // chords dispatched, for the tests
  };

  function seqCancel() {
    SEQ.node = null; SEQ.local = false;
    if (SEQ.timer) { clearTimeout(SEQ.timer); SEQ.timer = 0; }
    SEQ.show = false;
    if (SEQ.showTimer) { clearTimeout(SEQ.showTimer); SEQ.showTimer = 0; }
  }

  /* The panel waits before it paints, as Graphide's which-key bar waits
     timeoutlen. <C-w>h and <leader>sf are typed faster than this, so they
     never flash a panel; a prefix you stop on still explains itself. The
     sequence itself is never delayed, only the drawing of it. */
  function seqArmHint() {
    if (SEQ.showTimer) clearTimeout(SEQ.showTimer);
    SEQ.showTimer = setTimeout(() => {
      SEQ.showTimer = 0;
      if (SEQ.node) { SEQ.show = true; refresh(); }
    }, TIMEOUTLEN_MS);
  }

  function seqFlash(msg) {
    SEQ.flash = msg;
    if (SEQ.flashTimer) clearTimeout(SEQ.flashTimer);
    SEQ.flashTimer = setTimeout(() => { SEQ.flash = ""; SEQ.flashTimer = 0; refresh(); }, FLASH_MS);
  }

  const composerVim = () => !!(S.el && S.el.isConnected && S.mode !== INSERT);

  /* Only a prefix that is also a command of its own is on a clock: g, which
     vim has as well. A prefix that only leads on waits for its next key as
     long as it takes, with the which-key bar up, as gred's resolver does. */
  function seqArm() {
    seqArmHint();
    if (SEQ.timer) { clearTimeout(SEQ.timer); SEQ.timer = 0; }
    if (!(SEQ.node && SEQ.node.name === "g" && SEQ.local && composerVim())) return;
    SEQ.timer = setTimeout(() => {
      SEQ.timer = 0;
      const n = SEQ.node, local = SEQ.local;
      seqCancel();
      /* A lone g that timed out is still vim's g: gg must not depend on
         typing speed. */
      if (n && n.name === "g" && local && composerVim()) S.pending = "g";
      refresh();
    }, TIMEOUTLEN_MS);
  }

  function seqStart(key, local) {
    SEQ.node = SEQ_ROOT.kids.get(key) || null;
    SEQ.local = !!local;
    SEQ.flash = "";
    if (SEQ.node) seqArm();
    refresh();
  }

  const CHORD_CODES = {
    "/": "Slash", ".": "Period", ",": "Comma", ";": "Semicolon",
    "-": "Minus", "=": "Equal", "[": "BracketLeft", "]": "BracketRight",
    "'": "Quote",
  };
  const chordCode = (key) =>
    CHORD_CODES[key] ||
    (/^[a-z]$/.test(key) ? "Key" + key.toUpperCase() : /^[0-9]$/.test(key) ? "Digit" + key : "");

  /* The one way this file talks to T3's command layer: a synthetic chord at
     window, which keybindings.json maps to a T3 command. */
  function dispatchChord(key) {
    SEQ.sent++;
    window.dispatchEvent(new KeyboardEvent("keydown", {
      key,
      code: chordCode(key),
      bubbles: true,
      cancelable: true,
      ctrlKey: true,
      altKey: true,
      shiftKey: true,
    }));
  }

  /* What a leaf of either tree does. */
  function seqFire(leaf, name) {
    if (leaf && leaf.row) return listRun1(listFocused(), leaf.row);
    if (leaf && leaf.act) { SEQ_ACTS[leaf.act](); return true; }
    if (leaf && leaf.chord) { dispatchChord(leaf.chord); return true; }
    seqFlash(name + " (" + (leaf ? leaf.desc : "") + "): no T3 equivalent");
    return true;
  }

  /* One key into the pending sequence. */
  function seqStep(k) {
    const at = SEQ.node, local = SEQ.local;
    const next = at && at.kids.get(k);
    if (!next) {
      seqCancel();
      if (at && at.name === "g" && local && composerVim()) {
        /* gg gu gU g~ ge gE g_: vim's g, as if the app tree were not there. */
        S.pending = "g";
        handleKey(k);
        return;
      }
      /* Nothing of the app's: the focused surface's own keys after a prefix.
         Graphide resolves these the same way round, the keymap first and the
         surface's keys after it - the list's gg, gp, ]c, and the
         conversation's gg and its ] and [ walks. */
      if (at && !local) {
        const row = listFocused();
        if (row && listSeq(at.name, k, row)) { S.count = ""; refresh(); return; }
        if (!row && pageSeq(at.name, k)) { S.count = ""; refresh(); return; }
      }
      S.count = "";
      seqFlash(seqName([...seqTokens(at ? at.name : ""), k]) + " is not mapped");
      refresh();
      return;
    }
    if (next.kids.size) { SEQ.node = next; seqArm(); refresh(); return; }
    seqCancel();
    S.count = "";
    seqFire(next.leaf, next.name);
    refresh();
  }

  /* A key while a sequence is pending. Returns "eat" when the key was taken,
     "skip" for a bare modifier (the sequence stays pending), or "pass" when
     the sequence was dropped and the key should be handled as usual. */
  function seqPendingKey(e) {
    let k = e.key;
    if (k === "Escape" || (e.ctrlKey && !e.altKey && !e.metaKey && k === "[")) {
      seqCancel(); refresh(); return "eat";
    }
    if (MOD_KEYS.test(k)) return "skip";
    /* A held key's auto-repeat must not walk the tree (a held Space would
       otherwise be <leader><leader>). */
    if (e.repeat) return "eat";
    if (e.ctrlKey || e.metaKey || e.altKey) {
      /* <C-w><C-s> is <C-w>s, as in vim. */
      const inWin = SEQ.node && SEQ.node.name.startsWith("<C-w>");
      if (!(inWin && e.ctrlKey && !e.altKey && !e.metaKey && k.length === 1)) {
        seqCancel(); refresh(); return "pass";
      }
    }
    if (k.length !== 1) { seqCancel(); refresh(); return "pass"; }
    seqStep(k);
    return "eat";
  }

  /* What the which-key bar shows: a line per key that continues the pending
     prefix. gred's Hint is {keys, label, group}, the label being the group's
     name where the keys lead to more keys and the binding's description
     where they do not. What gred says in words it says on the message line,
     not here. */
  /* Whether a leaf reaches anything here, which is what the which-key bar
     greys a key out for. */
  const seqDoes = (leaf) =>
    !!leaf && !!(leaf.chord || leaf.act || (leaf.row && leaf.row[1] !== null));

  function seqHint() {
    if (!SEQ.node || !SEQ.show) return null;
    const items = [];
    for (const [k, n] of SEQ.node.kids) {
      items.push({
        key: k === " " ? "<Space>" : k,
        desc: n.kids.size ? (n.group || "more") : n.leaf ? n.leaf.desc : "",
        group: !!n.kids.size,
        none: !n.kids.size && !seqDoes(n.leaf),
      });
    }
    return { title: SEQ.node.name, items };
  }

  /* Where every key belongs to the focused thing: anything that takes text,
     and widgets with their own key handling (menus with typeahead, listboxes,
     dialogs, the terminal). The composer is handled before this. A letter
     here is a letter, so the list keys below stand aside on it too: a thread
     being renamed is an input inside a list row. */
  const TEXT_KEYS = [
    "input", "textarea", "select", "[contenteditable]:not([contenteditable='false'])",
    "[role='textbox']", "[role='combobox']", "[role='searchbox']", "[role='spinbutton']",
    "[role='slider']", "[role='menu']", "[role='menubar']", "[role='listbox']",
    "[role='dialog']", "[role='alertdialog']", ".xterm",
  ].join(",");

  /* Space activates these, everywhere on the web. Taking the leader over them
     would break a focused button for the sake of a leader nobody presses with
     a button focused. Enter and PageDown are unaffected. */
  const ACTIVATE_KEYS = [
    "button", "summary", "[role='button']", "[role='checkbox']",
    "[role='radio']", "[role='switch']", "[role='tab']", "[role='option']",
    "[role='treeitem']", "[role='menuitem']", "[role='menuitemcheckbox']",
    "[role='menuitemradio']",
  ].join(",");

  const NATIVE_KEYS = TEXT_KEYS + "," + ACTIVATE_KEYS;

  /* ----------------------------------------------------------- panes ----- */

  /* Graphide's panes (gred/src/panes.rs), over T3's workspace areas.

     T3 marks each region of the window with `data-workspace-area` (its name)
     and `data-workspace-order` (its place in the ring workspace.focusNext
     walks): sidebar 0, conversation 1, composer 2, details 3, panel 4,
     terminal 5. That ring is a list. <C-w>h and friends are not a list: gred
     picks the pane the eye picks, and `panes.rs::nearest` says which that is
     - of the panes lying that way, the closest whose span crosses the
     focused pane's centre line, else the closest at all.

     Pointing all four at focusNext and focusPrevious, which is what this did,
     made <C-w>h and <C-w>k one key and <C-w>j and <C-w>l another: from the
     sidebar <C-w>j walked into the chat, and <C-w>k walked back out of it.
     So the direction is settled here, from the rectangles, and T3's ring is
     then stepped until the focus arrives - rather than focusing an element
     directly - so T3 keeps its own memory of where the focus stood in each
     area, and its focus-visible outline lands with it. */
  const PANE_SEL = "[data-workspace-area]";
  /* T3's own test for an area that is really there, copied from its focus
     module: each of these ancestors puts an area away, a collapsed sidebar
     among them. */
  const PANE_AWAY = [
    "[hidden]", "[inert]", "[data-closed]", '[aria-hidden="true"]',
    '[data-chat-column-maximized-away="true"]',
    '[data-slot="sidebar"][data-state="collapsed"]',
    '[data-workspace-unavailable="true"]',
  ].join(",");
  /* panes.rs: `const EPS: f32 = 0.5`, so a shared border counts as touching. */
  const PANE_EPS = 0.5;
  const PANE_WORD = { h: "to the left", j: "below", k: "above", l: "to the right" };

  function paneShows(el) {
    if (!el.isConnected || el.closest(PANE_AWAY)) return false;
    const cs = getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden") return false;
    return Array.from(el.getClientRects()).some((r) => r.width > 0 && r.height > 0);
  }

  /* The ring, as T3 walks it: the areas that show, in order. Sorted the same
     way, so an index here is an index there. */
  function panes() {
    const out = [];
    for (const el of document.querySelectorAll(PANE_SEL)) {
      if (!paneShows(el)) continue;
      out.push({
        el,
        name: el.dataset.workspaceArea || "",
        order: Number(el.dataset.workspaceOrder),
        r: el.getBoundingClientRect(),
      });
    }
    out.sort((a, b) => a.order - b.order);
    return out;
  }

  const paneOf = (el) => (el && el.closest ? el.closest(PANE_SEL) : null);
  const paneHere = (list) => {
    const el = paneOf(document.activeElement);
    return el ? list.find((p) => p.el === el) || null : null;
  };

  /* panes.rs::lies_toward. */
  function paneToward(at, r, dir) {
    if (dir === "h") return r.right <= at.left + PANE_EPS;
    if (dir === "l") return r.left >= at.right - PANE_EPS;
    if (dir === "k") return r.bottom <= at.top + PANE_EPS;
    return r.top >= at.bottom - PANE_EPS;
  }

  /* panes.rs::nearest, with its key of (does it cross the centre line, the
     gap, the distance off that line). */
  function paneNearest(list, from, dir) {
    const at = from.r;
    const cx = at.left + at.width / 2, cy = at.top + at.height / 2;
    const across = dir === "h" || dir === "l";
    const key = (r) => [
      (across ? r.top <= cy && cy <= r.bottom : r.left <= cx && cx <= r.right) ? 0 : 1,
      dir === "h" ? at.left - r.right : dir === "l" ? r.left - at.right
        : dir === "k" ? at.top - r.bottom : r.top - at.bottom,
      across ? Math.abs((r.top + r.bottom) / 2 - cy) : Math.abs((r.left + r.right) / 2 - cx),
    ];
    const under = (a, b) => a[0] < b[0] || (a[0] === b[0] && (a[1] < b[1] || (a[1] === b[1] && a[2] < b[2])));
    let best = null, mark = null;
    for (const p of list) {
      if (p === from || !paneToward(at, p.r, dir)) continue;
      const k = key(p.r);
      if (!mark || under(k, mark)) { best = p; mark = k; }
    }
    return best;
  }

  const PANE = { sent: 0 };

  /* Step T3's own ring until the focus is in `to`, the short way round. */
  function paneStepTo(list, from, to) {
    const i = list.indexOf(from), j = list.indexOf(to);
    if (i < 0 || j < 0 || i === j) return false;
    const n = list.length;
    const fwd = (j - i + n) % n;
    const next = fwd <= (i - j + n) % n;
    const steps = next ? fwd : (i - j + n) % n;
    for (let s = 0; s < steps; s++) {
      PANE.sent++;
      dispatchChord(next ? "z" : "q");
      if (paneOf(document.activeElement) === to.el) return true;
    }
    return paneOf(document.activeElement) === to.el;
  }

  function paneGo(dir) {
    const list = panes();
    const from = paneHere(list);
    /* Nothing focused in any area: the ring's own first step, which is what
       T3 does from the body. */
    if (!from) { PANE.sent++; dispatchChord(dir === "h" || dir === "k" ? "q" : "z"); return true; }
    const to = paneNearest(list, from, dir);
    if (!to) { seqFlash("no pane " + PANE_WORD[dir]); return true; }
    if (!paneStepTo(list, from, to)) {
      /* The ring would not take it there: focus the area itself, which is
         what T3 falls back to when it finds nothing better inside one. */
      try { to.el.focus({ preventScroll: true }); } catch { /* not focusable */ }
    }
    return true;
  }

  /* <C-w>w and <C-w>p: the ring itself. Vim's own keys for the next and
     previous window, and the only movement T3 has a command for. */
  const paneRing = (d) => { PANE.sent++; dispatchChord(d > 0 ? "z" : "q"); return true; };

  /* <C-w>c and <C-w>q close the focused pane. Each area is put away by its
     own T3 command, and the chat and its composer cannot be closed at all,
     so the key says so rather than closing something else. */
  const PANE_CLOSE = {
    sidebar: "[",         /* sidebar.toggle */
    terminal: "]",        /* terminal.close */
    panel: "x",           /* rightPanel.close */
    details: "v",         /* threadPanel.toggle */
  };

  function paneClose() {
    const here = paneHere(panes());
    const chord = here && PANE_CLOSE[here.name];
    if (!chord) { seqFlash("the chat cannot be closed"); return true; }
    dispatchChord(chord);
    return true;
  }

  /* <C-w>o: every pane but the focused one away. */
  function paneOnly() {
    const list = panes();
    const here = paneHere(list);
    const keep = here ? here.name : "conversation";
    let shut = 0;
    for (const p of list) {
      if (p.name === keep || !PANE_CLOSE[p.name]) continue;
      dispatchChord(PANE_CLOSE[p.name]);
      shut++;
    }
    if (!shut) seqFlash("nothing else is open");
    return true;
  }

  /* The keys the app tree calls by name. A row of SEQ_ROWS whose second
     field starts with @ runs one of these instead of dispatching a chord. */
  const SEQ_ACTS = {
    "agent.refresh": () => {
      if (window.dispatchEvent(new Event("t3code:refresh-agent", { cancelable: true }))) {
        seqFlash("Refresh agent is unavailable");
      }
    },
    "attention.high": () => {
      window.dispatchEvent(new Event("t3code:attention-high"));
    },
    "attention.critical": () => {
      window.dispatchEvent(new Event("t3code:attention-critical"));
    },
    "attention.background": () => {
      window.dispatchEvent(new Event("t3code:attention-background"));
    },
    "attention.bgView": () => {
      window.dispatchEvent(new Event("t3code:attention-bg-view"));
    },
    "pane.left": () => paneGo("h"),
    "pane.down": () => paneGo("j"),
    "pane.up": () => paneGo("k"),
    "pane.right": () => paneGo("l"),
    "pane.next": () => paneRing(1),
    "pane.prev": () => paneRing(-1),
    "pane.close": () => paneClose(),
    "pane.only": () => paneOnly(),
  };

  /* ----------------------------------------------------------- lists ----- */

  /* T3's thread lists (the sidebar, and the thread panel, which is the same
     row component) are a roving-tabindex list: each row is a
     `div role="button" tabindex="0" data-sidebar-row="..."`, and T3 listens
     on the list's container, in the capture phase, for ArrowUp, ArrowDown,
     ArrowLeft, ArrowRight, Home and End - and for ContextMenu and Shift+F10,
     which open the row's own menu. A group row carries aria-expanded, and
     ArrowRight on a closed one clicks it rather than moving.

     Every row is a button, so NATIVE_KEYS below stands the trees aside on it,
     which is right for Space: it activates the focused row. j and k are not
     Space. Where T3 already handles a key the act is translated into it
     rather than reimplemented, so collapsing a group, loading more and the
     scroll into view stay T3's own behaviour, and a release that changes the
     list changes these keys with it.

     The table below is `fleet/src/list/keys.rs`, Graphide's agents' list, in
     its own order. Every key of it is answered: the ones T3 can do, and the
     ones it cannot, which say so on the message line rather than going dead.
     That silence was most of what felt unfinished - six keys worked and
     thirty did nothing.

     The settings page's navigation is the same pattern on
     `[data-settings-section]`, with no Left or Right and no rows to act on,
     so only the movements do anything there. Those two are the only lists T3
     drives this way; its pickers and menus are listboxes behind a text
     field, where a letter has to stay a letter. */
  const LIST_SEL = "[data-sidebar-row], [data-settings-section]";
  const LIST = { sent: 0 };

  /* The key T3's own list handler is waiting for. Dispatched at the row, so
     the container's capture listener sees it with the row as its target; it
     carries no modifier, which is what that handler requires. */
  function listMove(row, key) {
    LIST.sent++;
    row.dispatchEvent(new KeyboardEvent("keydown", {
      key, code: key, bubbles: true, cancelable: true,
    }));
  }

  const listRows = (row) => {
    const box = row.closest("[data-slot='sidebar'], [data-workspace-area]") || document;
    return Array.from(box.querySelectorAll(LIST_SEL));
  };

  /* Half a list, and a list: how many rows fit, as gred's HalfDown and
     PageDown move. T3 handles no PageDown on a row, so it is that many
     arrows. */
  function listRun(row, key, n) {
    for (let i = 0; i < n; i++) {
      const at = document.activeElement;
      listMove(at && at.matches && at.matches(LIST_SEL) ? at : row, key);
    }
    return true;
  }
  function listFit(row, part) {
    const h = row.getBoundingClientRect().height || 28;
    const box = row.closest("[data-slot='sidebar-inner'], [data-slot='sidebar'], [data-workspace-area]");
    const tall = (box ? box.getBoundingClientRect().height : window.innerHeight) || 600;
    return Math.max(1, Math.round(tall / h / part));
  }

  /* A group row: aria-expanded says which way it is. gred's za zo zc zR zM. */
  const listOpen = (row) => row.getAttribute("aria-expanded");
  function listGroup(row, want) {
    const at = listOpen(row);
    if (at === null) { seqFlash("not a group"); return true; }
    if (want === "toggle" || (want === "open") === (at === "false")) row.click();
    return true;
  }
  function listGroupAll(row, open) {
    let n = 0;
    for (const r of listRows(row)) {
      if (listOpen(r) === (open ? "false" : "true")) { r.click(); n++; }
    }
    if (!n) seqFlash(open ? "every group is open" : "every group is closed");
    return true;
  }

  /* The row's own menu, which T3 opens for ContextMenu and Shift+F10: where
     archive, delete and snooze live, since T3 binds no key to any of them. */
  function listMenu(row) {
    const r = row.getBoundingClientRect();
    row.dispatchEvent(new PointerEvent("contextmenu", {
      bubbles: true, cancelable: true, button: -1, clientX: r.left, clientY: r.bottom,
    }));
    return true;
  }

  /* gred's i a r on a row write to that agent: the row is opened and the
     composer takes the keys. Opening is a navigation, so the composer may
     not be there for a frame or two. */
  function listCompose(row) {
    row.click();
    let tries = 0;
    const tryIt = () => {
      if (intoComposer("") || ++tries > 8) return;
      requestAnimationFrame(tryIt);
    };
    tryIt();
    return true;
  }

  /* `fleet/src/list/keys.rs`, in its order: the keys, what they do, and the
     word the which-key bar and the message line use. A chord string is a T3
     command through keybindings.json; @name is one of LIST_ACTS; null is a
     key Graphide has and T3 has nothing for, which answers rather than doing
     nothing at all. */
  const LIST_ROWS = [
    ["j", "@down", "the line below"],
    ["k", "@up", "the line above"],
    ["G", "@last", "the last line"],
    ["l", "@right", "into the line"],
    ["h", "@fold", "the group of the line folded"],
    ["i", "@compose", "write to the agent"],
    ["a", "@compose", "always allow what it asks, else write to it"],
    ["o", "n", "a new agent"],
    ["n", null, "no to what it asks, else the next agent that asks"],
    ["y", null, "yes to what it asks"],
    ["A", null, "always allow that, everywhere"],
    ["e", null, "edit what it asks to do"],
    ["r", "@compose", "answer it in words"],
    ["V", null, "start or end a selection of lines"],
    ["K", "v", "show or hide the details"],
    ["/", null, "filter the list"],
    ["f", null, "a label on each link of the preview"],
    ["N", null, "the agent before that asks"],
    [".", null, "do the last change again"],
    ["!", null, "mark important, or not"],
    ["L", null, "to the bottom of the queue"],
    ["x", null, "switch off the computer whose strip it is"],
    ["<C-d>", "@halfdown", "half the list down"],
    ["<C-u>", "@halfup", "half the list up"],
    ["<C-c>", "k", "stop the agent's turn"],
    ["<C-x>", null, "its page in a pane below"],
    ["<C-v>", null, "its page in a pane beside"],
    ["<C-t>", null, "its page in a new tab"],
    ["gg", "@first", "first line"],
    ["gd", null, "the file its page is at"],
    ["gp", "i", "pin to the top of the list, or unpin"],
    ["gb", null, "bring the agent on another computer back"],
    ["za", "@group", "toggle the group"],
    ["zo", "@open", "open"],
    ["zc", "@close", "close"],
    ["zR", "@openall", "open all"],
    ["zM", "@closeall", "close all"],
    ["zz", "@menu", "archive it for a while, then be reminded of it"],
    ["dd", "p", "stop and settle"],
    ["dm", "@menu", "the row's menu: archive, delete, snooze"],
    ["]c", "d", "its change"],
    ["[c", "d", "its change"],
  ];

  const LIST_ACTS = {
    down: (row) => listMove(row, "ArrowDown") || true,
    up: (row) => listMove(row, "ArrowUp") || true,
    first: (row) => listMove(row, "Home") || true,
    last: (row) => listMove(row, "End") || true,
    right: (row) => listMove(row, "ArrowRight") || true,
    fold: (row) => listMove(row, "ArrowLeft") || true,
    halfdown: (row) => listRun(row, "ArrowDown", listFit(row, 2)),
    halfup: (row) => listRun(row, "ArrowUp", listFit(row, 2)),
    group: (row) => listGroup(row, "toggle"),
    open: (row) => listGroup(row, "open"),
    close: (row) => listGroup(row, "close"),
    openall: (row) => listGroupAll(row, true),
    closeall: (row) => listGroupAll(row, false),
    menu: (row) => listMenu(row),
    compose: (row) => listCompose(row),
  };

  /* The table, split the way the keys arrive: one key, a chord, or a key
     after a prefix. A prefix the app's own tree owns (g, ] and [) reaches
     the list through seqStep's fall-through; one it does not (d and z) is
     started here. */
  const LIST_ONE = new Map();          /* "j" -> row */
  const LIST_CHORD = new Map();        /* "<C-d>" -> row */
  const LIST_TREE = new Map();         /* "d" -> Map("d" -> row) */
  for (const row of LIST_ROWS) {
    const keys = row[0];
    if (keys.length > 1 && keys[0] === "<") {
      /* A chord belongs to the platform and to T3's own table first: gred
         resolves its keymap before a surface's keys, and its app-level <C-x>
         wins over the list's for exactly this reason. So a chord the list
         has no T3 act for is left alone rather than eaten to say so - that
         would cost <C-x> its command and <C-v> its paste and buy nothing.
         A bare key is Graphide's, and those do say so. */
      if (row[1] !== null) LIST_CHORD.set(keys, row);
      continue;
    }
    if (keys.length === 1) { LIST_ONE.set(keys, row); continue; }
    if (!LIST_TREE.has(keys[0])) LIST_TREE.set(keys[0], new Map());
    LIST_TREE.get(keys[0]).set(keys[1], row);
  }
  /* The prefixes the list owns outright, which nothing in the app's tree
     starts: everything but g, ] and [. */
  const LIST_STARTS = new Set([...LIST_TREE.keys()].filter((k) => !SEQ_STARTS.has(k) && k !== "g" && k !== "]" && k !== "["));

  /* The list's own prefixes as trie nodes, so the pending key, the wait and
     the which-key bar are the app tree's and this adds no second machinery.
     The group names are gred's: `dd` lives under Vim's delete, `z` under its
     folds. */
  const LIST_GROUPS = { d: "Delete", z: "Fold" };
  const LIST_NODES = new Map();
  for (const [pre, kids] of LIST_TREE) {
    const node = { kids: new Map(), leaf: null, name: pre, group: LIST_GROUPS[pre] || "" };
    for (const [k, def] of kids) {
      node.kids.set(k, { kids: new Map(), leaf: { row: def, desc: def[2] }, name: pre + k, group: "" });
    }
    LIST_NODES.set(pre, node);
  }

  /* The list row the keys are for: the focused one, or the one the event came
     from. */
  function listFocused(target) {
    const f = document.activeElement;
    const a = f && f.closest ? f.closest(LIST_SEL) : null;
    if (a) return a;
    return target && target.closest ? target.closest(LIST_SEL) : null;
  }

  function listStart(k) {
    SEQ.node = LIST_NODES.get(k) || null;
    SEQ.local = false;
    SEQ.flash = "";
    if (SEQ.node) seqArm();
    refresh();
  }

  function listRun1(row, def) {
    if (!row) return false;
    const [keys, act, desc] = def;
    if (act === null) { seqFlash(keys + " (" + desc + "): no T3 equivalent"); refresh(); return true; }
    if (act[0] === "@") return LIST_ACTS[act.slice(1)](row);
    dispatchChord(act);
    return true;
  }

  /* A key after a list prefix, from seqStep's fall-through or from the list's
     own pending prefix. */
  function listSeq(prefix, k, row) {
    const kids = LIST_TREE.get(prefix);
    const def = kids && kids.get(k);
    if (!def) return false;
    return listRun1(row, def);
  }

  /* One key with a list row focused. True when the key was taken. */
  function listKey(e, row) {
    const k = e.key;
    if (e.ctrlKey && !e.altKey && !e.metaKey) {
      const def = LIST_CHORD.get("<C-" + k + ">");
      /* <C-c> with something selected is a copy, which the platform owes the
         user before Graphide owes them an interrupt. */
      if (!def) return false;
      if (k === "c" && String(window.getSelection() || "")) return false;
      return listRun1(row, def);
    }
    if (e.metaKey || e.altKey) return false;              /* T3's own chords */
    if (e.repeat && LIST_STARTS.has(k)) return true;      /* a held d is not dd */
    if (LIST_STARTS.has(k)) { listStart(k); return true; }
    const def = LIST_ONE.get(k);
    if (!def) return false;        /* Space, Enter, Tab, everything else: T3's */
    return listRun1(row, def);
  }

  /* ------------------------------------------------------------------- ui -- */

  /* ------------------------------------------------------------- page --- */

  /* gred's agent page: the conversation is a read-only Vim buffer and the
     composer is a field inside it (fleet/src/page/keys.rs). An Escape in the
     composer's normal mode, with nothing typed of a command, gives the keys
     back to the page (`Composer::rests`, "where an escape would leave it",
     and page.rs's `Typed::Leave`). The page then reads:

       j k            a line down, up          (agent.down, agent.up)
       gg G           the first line, the last (agent.first, agent.last)
       <C-d> <C-u>    half a screen            (agent.half_down, half_up)
       <C-f> <C-b>    a screen                 (agent.page_down, page_up)
       <C-e> <C-y>    the view a line          (agent.line_down, line_up)
       ]] [[          message, as gred's do    (agent.next_message, previous)
       ][ []          turn                     (agent.next_turn, previous)
       ]t [t          tool call                (agent.next_tool, previous)
       i a I A o      write to the agent       (agent.insert .. open_line)
       /              search the conversation  (agent.search)

     gred has a cursor line to move; T3's conversation has none, so j and k
     move the view by a line, which is what <C-e> and <C-y> do. The rest of
     the conversation's keys (folds, yank, K, the labels f puts on links) are
     surfaces T3 does not have. <C-c> is left to the platform: gred's Vim keys
     interrupt the turn with it, but here it would take copying a selection
     out of the chat, and <leader>ak stops the agent. */
  const SCROLL_SEL = ".messages-timeline-scroll";
  const CONVERSATION_SEL = '[data-workspace-area="conversation"]';
  /* What j and k move. gred's agent page walks a cursor line and lets the
     view follow, which T3's conversation has nothing to carry; read as a
     page instead, it takes the step gred's own page keys take, STEP = 60
     (page/src/keys.rs), so j in the chat and j in the preview move the same
     distance. <C-e> and <C-y> stay a line, measured from the conversation's
     own text, with this as the fallback where it cannot be. */
  const STEP = 60;
  const PAGE_LINE = 20;
  /* gred glides its view rather than jumping it: ui::motion's GLIDE, a spring
     of response 90 ms and damping 1. Written here as the exponential that
     settles in that time, so a held j reads as one movement rather than a
     stutter of jumps, and the view lands softly. */
  const GLIDE_MS = 90;

  const scrolls = (n) => !!n && n.scrollHeight > n.clientHeight + 4;

  function findScroller(root) {
    if (!root) return null;
    if (scrolls(root) && /auto|scroll/.test(getComputedStyle(root).overflowY)) return root;
    for (const n of root.querySelectorAll("div, main, section")) {
      if (scrolls(n) && /auto|scroll/.test(getComputedStyle(n).overflowY)) return n;
    }
    return null;
  }

  let scrollCache = null;
  function scroller() {
    /* When focus sits in another scrollable pane (details, right panel,
       settings, pull requests), scroll that pane rather than the timeline. */
    const focusedArea = paneOf(document.activeElement);
    if (focusedArea && focusedArea.dataset.workspaceArea !== "conversation" &&
        focusedArea.dataset.workspaceArea !== "composer") {
      const local = findScroller(focusedArea);
      if (local) return local;
    }
    if (scrolls(scrollCache) && scrollCache.isConnected) return scrollCache;
    scrollCache = null;
    const start = document.querySelector(SCROLL_SEL);
    if (scrolls(start)) { scrollCache = start; return start; }
    /* The class T3 documents names the timeline, which is not always the box
       that scrolls: the overflow can sit on a parent, and a release can move
       it. Walk out to the first ancestor that does scroll, then look inside
       the conversation. */
    for (let n = start && start.parentElement; n && n !== document.body; n = n.parentElement) {
      if (scrolls(n) && /auto|scroll/.test(getComputedStyle(n).overflowY)) { scrollCache = n; return n; }
    }
    const found = findScroller(document.querySelector(CONVERSATION_SEL))
      || findScroller(document.querySelector("[data-settings-page-scroll]"));
    if (found) { scrollCache = found; return found; }
    return null;
  }

  /* A line of the conversation, measured: j and k move by what a line of it
     actually is, so the text lands where it stood a line ago. */
  function lineStep(sc) {
    const row = sc.querySelector(".chat-markdown, [data-timeline-row-kind]") || sc;
    const cs = getComputedStyle(row);
    const line = parseFloat(cs.lineHeight);
    if (line > 6 && line < 96) return Math.round(line);
    const size = parseFloat(cs.fontSize);
    return size > 6 ? Math.round(size * 1.45) : PAGE_LINE;
  }

  const SCROLL = { el: null, to: 0, at: 0, raf: 0, last: 0 };

  /* Writes scrollTop itself rather than asking for a scroll: the app's own
     smooth scrolling would start again on every key, which is what a held
     key fought with. */
  function glide(sc, top) {
    const most = Math.max(0, sc.scrollHeight - sc.clientHeight);
    const going = SCROLL.raf && SCROLL.el === sc;
    if (SCROLL.raf && !going) {
      cancelAnimationFrame(SCROLL.raf);
      SCROLL.raf = 0;
      if (SCROLL.el) SCROLL.el.style.scrollBehavior = SCROLL.was || "";
    }
    SCROLL.el = sc;
    SCROLL.to = clamp(top, 0, most);
    if (going) return true;
    SCROLL.at = sc.scrollTop;
    SCROLL.last = performance.now();
    /* A scroller with `scroll-behavior: smooth` animates even a scrollTop
       written straight to it, so the view would never be where this put it
       and the glide would give itself up every frame. It drives the scroll
       itself for as long as it runs, and hands the behaviour back after. */
    SCROLL.was = sc.style.scrollBehavior;
    sc.style.scrollBehavior = "auto";
    const done = () => {
      SCROLL.raf = 0;
      if (SCROLL.el) SCROLL.el.style.scrollBehavior = SCROLL.was || "";
    };
    const tick = (now) => {
      const el = SCROLL.el;
      if (!el || !el.isConnected) { done(); return; }
      /* The wheel, or T3 keeping the view at the end of a turn: whoever else
         moved it wins, and the glide gives up rather than fighting it. */
      if (Math.abs(el.scrollTop - SCROLL.at) > 3) { done(); return; }
      const dt = Math.min(64, Math.max(1, now - SCROLL.last));
      SCROLL.last = now;
      SCROLL.at += (SCROLL.to - SCROLL.at) * (1 - Math.exp(-dt / (GLIDE_MS / 3)));
      if (Math.abs(SCROLL.to - SCROLL.at) < 0.5) {
        el.scrollTop = SCROLL.to;
        done();
        return;
      }
      el.scrollTop = SCROLL.at;
      SCROLL.raf = requestAnimationFrame(tick);
    };
    SCROLL.raf = requestAnimationFrame(tick);
    return true;
  }

  /* Where the view is going: the glide's target while one runs, so a held
     key adds to it instead of starting again from where the view has got to. */
  const going = (sc) => (SCROLL.raf && SCROLL.el === sc ? SCROLL.to : sc.scrollTop);

  const pageBy = (by) => { const sc = scroller(); return !!sc && glide(sc, going(sc) + by); };
  const pageLines = (n) => { const sc = scroller(); return !!sc && glide(sc, going(sc) + n * lineStep(sc)); };
  const pageEnd = (last) => {
    const sc = scroller();
    return !!sc && glide(sc, last ? sc.scrollHeight : 0);
  };

  /* The next row of its kind past the top of the view, or the one before it. */
  function pageJump(sel, back) {
    const sc = scroller();
    if (!sc) return false;
    const rows = Array.from(sc.querySelectorAll(sel));
    if (!rows.length) return false;
    const top = sc.getBoundingClientRect().top;
    let to = null;
    if (back) {
      for (let i = rows.length - 1; i >= 0; i--) {
        if (rows[i].getBoundingClientRect().top - top < -2) { to = rows[i]; break; }
      }
    } else {
      for (const row of rows) {
        if (row.getBoundingClientRect().top - top > 2) { to = row; break; }
      }
    }
    if (!to) return pageEnd(!back);
    return glide(sc, sc.scrollTop + to.getBoundingClientRect().top - top - 8);
  }

  /* Back into the composer, as gred's i a I A o write to the agent. */
  function intoComposer(where) {
    const el = document.querySelector(EDITABLE_SEL);
    if (!el) return false;
    el.focus();
    S.el = el;
    S.mode = NORMAL;
    reset();
    seqCancel();
    const m = scan(el);
    if (where === "start" || where === "lineAbove") caretTo(m, 0);
    else if (where !== "") caretTo(m, m.text.length);
    if (where === "line" && m.text !== "") { handleKey("o"); return true; }
    if (where === "lineAbove" && m.text !== "") { handleKey("O"); return true; }
    S.mode = INSERT;
    scrollCaretIntoView(m);
    refresh();
    return true;
  }

  /* Out of the composer, into the conversation. */
  function leaveComposer() {
    const el = S.el;
    S.el = null;
    S.mode = INSERT;      /* what the composer is in again when it is focused */
    reset();
    seqCancel();
    if (el) { el.classList.remove("t3vim-normal"); if (el.blur) el.blur(); }
    hideUI();
    refresh();
  }

  /* Bare <C-h> <C-j> <C-k> <C-l>: the pane that way. */
  function paneKey(e) {
    if (!e.ctrlKey || e.altKey || e.metaKey || e.shiftKey) return false;
    if (!PANE_WORD[e.key]) return false;
    return paneGo(e.key);
  }

  /* One key with the conversation reading. True when the key was taken. */
  function pageKey(e) {
    const k = e.key;
    if (e.ctrlKey && !e.altKey && !e.metaKey && !e.shiftKey) {
      const sc = scroller();
      if (!sc) return false;
      const line = lineStep(sc);
      const half = Math.max(line, Math.round(sc.clientHeight / 2));
      /* Vim keeps two lines of what you were reading when it turns a page. */
      const screen = Math.max(line, sc.clientHeight - 2 * line);
      if (k === "d") return pageBy(half);
      if (k === "u") return pageBy(-half);
      if (k === "f") return pageBy(screen);
      if (k === "b") return pageBy(-screen);
      if (k === "e") return pageLines(1);
      if (k === "y") return pageLines(-1);
      return false;
    }
    if (e.ctrlKey || e.metaKey || e.altKey) return false;
    if (k === "j") return pageBy(STEP);
    if (k === "k") return pageBy(-STEP);
    if (k === "G") return pageEnd(true);
    if (k === "i" || k === "a") return intoComposer("");
    if (k === "I") return intoComposer("start");
    if (k === "A") return intoComposer("end");
    if (k === "o") return intoComposer("line");
    if (k === "O") return intoComposer("lineAbove");
    if (k === "/") { dispatchChord("/"); return true; }
    return false;
  }

  /* What the conversation makes of a key after one of the app's prefixes,
     where the app's own tree has nothing for it: gg, and the ] and [ walks.
     gred resolves these the same way round, the keymap first and the
     surface's own keys after it. */
  function pageSeq(prefix, k) {
    if (prefix === "g") return k === "g" ? pageEnd(false) : false;
    if (prefix !== "]" && prefix !== "[") return false;
    const back = prefix === "[";
    if (k === "]") return pageJump('[data-message-role="user"]', back);
    if (k === "[") return pageJump('[data-message-role="assistant"]', back);
    if (k === "t") return pageJump('[data-timeline-row-kind="work"]', back);
    return false;
  }

  /* ------------------------------------------------------------ chrome -- */

  /* gred's own measures, from gred-rs: chrome::LINE (the statusline and the
     message line), which_key's COLUMN, ROW and RISE, control.rs's key chip
     and tag, and typography.rs's steps. The colours are the theme's roles,
     which T3 publishes as --app-theme-*; the fallbacks are Theme::ink's. */
  const LINE = 24;          // chrome::LINE: the statusline, and the message line
  const KEY_COLUMN = 220;   // chrome::which_key COLUMN
  const KEY_GAP = 16;
  const KEY_INSET = 12;
  const KEY_ROW = 22;       // its ROW
  const KEY_RISE = 10;      // its RISE: how far below its place the bar starts
  const REVEAL_MS = 160;    // ui::motion REVEAL, the fade and rise it comes up on

  /* The mode pill is ui::control's tag in Tone::Mode: gred gives the modes
     their own grounds and inks (Theme::ink's `modes`), which are not T3 roles,
     so they are written out. Ink first, Marble under :root:not(.dark). */
  const MODE_INK = {
    NORMAL: ["#4fa396", "#0a1218"],
    INSERT: ["#152336", "#bcc6cd"],
    VISUAL: ["#14251e", "#bcc6cd"],
    "V-LINE": ["#14251e", "#bcc6cd"],
  };
  const MODE_MARBLE = {
    NORMAL: ["#2a7a6e", "#ffffff"],
    INSERT: ["#c8d8ef", "#24313a"],
    VISUAL: ["#c2e2cf", "#24313a"],
    "V-LINE": ["#c2e2cf", "#24313a"],
  };
  const modeRules = (table, prefix) =>
    Object.keys(table).map((m) =>
      prefix + '.t3vim-mode[data-mode="' + m + '"]{background:' + table[m][0] + ";color:" + table[m][1] + "}");

  let footerEl = null, statusEl = null, modeEl = null, keysOfEl = null, titleEl = null;
  let blockEl = null, keysEl = null, keysShown = "", msgEl = null;
  let footerHeight = 0;

  function sizeFooter() {
    const height = footerEl.getBoundingClientRect().height;
    if (height === footerHeight) return;
    footerHeight = height;
    const root = document.documentElement;
    root.classList.toggle("t3vim-docked", height > 0);
    root.style.setProperty("--t3vim-footer-height", height + "px");
  }

  function ui() {
    if (footerEl) return;
    const css = document.createElement("style");
    css.textContent = [
      ".t3vim-footer{position:fixed;inset:auto var(--desktop-window-right-resize-inset,0px) 0 0;",
      "z-index:10;pointer-events:none;",
      'font-family:"Inter Variable","Inter",ui-sans-serif,system-ui,sans-serif;}',
      ".t3vim-status,.t3vim-keys,.t3vim-msg{box-sizing:border-box}",
      ".t3vim-status,.t3vim-keys{background:var(--app-theme-chrome,#070d12);",
      "border-top:1px solid var(--app-theme-border,#ffffff14)}",

      /* T3's sidebar wrapper fills the viewport and its desktop sidebar is
         independently fixed. Give both the same bottom edge as the app. */
      "html.t3vim-docked #root{height:calc(100% - var(--t3vim-footer-height))}",
      "html.t3vim-docked #root [data-slot=sidebar-wrapper]{",
      "max-height:calc(100dvh - env(safe-area-inset-top) - var(--t3vim-footer-height));min-height:0}",
      "html.t3vim-docked #root [data-slot=sidebar-inset]{max-height:100%}",
      "html.t3vim-docked #root [data-slot=sidebar-container]{bottom:var(--t3vim-footer-height);height:auto}",
      "html.t3vim-docked [data-slot=toast-viewport][data-position*=bottom]{",
      "bottom:calc(var(--toast-inset) + var(--t3vim-footer-height))}",

      /* The statusline: chrome::LINE tall, the mode pill at its left end, the
         keys held beside it, then what gred puts there, the buffer's name. */
      ".t3vim-status{display:none;height:" + LINE + "px;align-items:center;",
      "gap:8px;padding:0 8px;white-space:nowrap;overflow:hidden}",
      ".t3vim-status.on{display:flex}",
      /* ui::control tag: height 18, radius 4, pad 7, caption 11/1.3, weight 600. */
      ".t3vim-mode{flex:none;height:18px;border-radius:4px;padding:0 7px;",
      "display:inline-flex;align-items:center;font-size:11px;line-height:1.3;",
      "font-weight:600;letter-spacing:.01em}",
      /* The keys held, as gred writes them with chrome = minimal: Vim notation. */
      ".t3vim-status-keys{min-width:0;overflow:hidden;text-overflow:ellipsis;",
      "font-family:var(--font-mono,ui-monospace),monospace;",
      "font-size:11px;line-height:1.35;color:var(--app-theme-accent,#4fa396)}",
      ".t3vim-status-keys:empty,.t3vim-status-title:empty{display:none}",
      ".t3vim-status-title{min-width:0;overflow:hidden;text-overflow:ellipsis;",
      "font-size:12px;line-height:1.4;color:var(--app-theme-text-muted,#75838b)}",
      modeRules(MODE_INK, "").join(""),
      modeRules(MODE_MARBLE, ":root:not(.dark) ").join(""),

      /* Keep the hint panel scrollable when a narrow window needs more rows
         than can comfortably fit alongside the conversation. */
      ".t3vim-keys{display:none;max-height:40dvh;padding:8px " + KEY_INSET + "px;",
      "overflow:auto;overscroll-behavior:contain;scrollbar-gutter:stable;pointer-events:auto}",
      ".t3vim-keys.on{display:block}",
      ".t3vim-keys:focus-visible{outline:1px solid var(--app-theme-accent,#4fa396);outline-offset:-1px}",
      ".t3vim-keys-grid{display:grid;grid-auto-flow:column;",
      "align-content:start;column-gap:" + KEY_GAP + "px}",
      ".t3vim-keys-row{display:flex;align-items:flex-start;gap:8px;min-width:0;padding:2px 0}",
      /* ui::control key chip: height 18, radius 4, pad 5, mono-small 11/1.35,
         the sunken ground and the hairline edge. */
      ".t3vim-keys-row b{flex:none;height:18px;box-sizing:border-box;padding:0 5px;",
      "display:inline-flex;align-items:center;border-radius:4px;font-weight:400;",
      "font-family:var(--font-mono,ui-monospace),monospace;font-size:11px;line-height:1.35;",
      "background:var(--app-theme-muted,#0d161c);color:var(--app-theme-text,#bcc6cd);",
      "border:1px solid var(--app-theme-border,#ffffff14)}",
      /* Type::Small for the label; a group, which leads to more keys, in the
         accent, as gred paints one. */
      ".t3vim-keys-row i{min-width:0;overflow-wrap:anywhere;font-style:normal;",
      "font-size:12px;line-height:1.4;color:var(--app-theme-text,#bcc6cd)}",
      ".t3vim-keys-row.group i{color:var(--app-theme-accent,#4fa396)}",
      ".t3vim-keys-row.none{opacity:.45}",
      /* It comes up from below as it fades in: ui::motion REVEAL. */
      ".t3vim-rise{transform:translateY(" + KEY_RISE + "px);opacity:0;",
      "transition:transform " + REVEAL_MS + "ms ease-out," + "opacity " + REVEAL_MS + "ms ease-out}",
      ".t3vim-rise.up{transform:none;opacity:1}",
      "@media (prefers-reduced-motion:reduce){.t3vim-rise{transition:none}}",

      /* The message line: gred puts the last message under the statusline, on
         the page itself, in the colour of its level. */
      ".t3vim-msg{display:none;height:" + LINE + "px;",
      "padding:0 10px;font-size:12px;line-height:" + LINE + "px;white-space:nowrap;overflow:hidden;",
      "text-overflow:ellipsis;background:var(--app-theme-canvas,#0a1218);",
      "color:var(--app-theme-text,#bcc6cd)}",
      ".t3vim-msg.on{display:block}",

      /* The caret gred draws over the character in normal mode: the
         composer's `caret color` (the accent) filled, with the character it
         covers set in its `caret ink` (Role::OnAccent) over it. */
      ".t3vim-block{position:fixed;z-index:2147482999;pointer-events:none;border-radius:1px;",
      "overflow:hidden;white-space:pre;text-align:center;",
      "background:var(--app-theme-accent,#4fa396);",
      "color:var(--app-theme-accent-foreground,#04120f)}",
      ".t3vim-normal{caret-color:transparent !important}",
    ].join("");
    document.head.appendChild(css);

    statusEl = document.createElement("div");
    statusEl.className = "t3vim-status";
    modeEl = document.createElement("span");
    modeEl.className = "t3vim-mode";
    keysOfEl = document.createElement("span");
    keysOfEl.className = "t3vim-status-keys";
    titleEl = document.createElement("span");
    titleEl.className = "t3vim-status-title";
    statusEl.append(modeEl, keysOfEl, titleEl);

    blockEl = document.createElement("div");
    blockEl.className = "t3vim-block";
    keysEl = document.createElement("div");
    keysEl.className = "t3vim-keys";
    keysEl.tabIndex = 0;
    keysEl.setAttribute("role", "region");
    keysEl.setAttribute("aria-label", "Vim shortcuts");
    msgEl = document.createElement("div");
    msgEl.className = "t3vim-msg";
    footerEl = document.createElement("div");
    footerEl.className = "t3vim-footer";
    footerEl.append(keysEl, statusEl, msgEl);
    document.body.append(blockEl, footerEl);
    new ResizeObserver(sizeFooter).observe(footerEl);
  }

  function hideUI() {
    if (blockEl) blockEl.style.display = "none";
    document.querySelectorAll(".t3vim-normal").forEach((n) => n.classList.remove("t3vim-normal"));
  }

  function paintUI() {
    paintStatus();
    paintMsg();
    paintKeys();
    if (footerEl) sizeFooter();
    paint();
  }

  let pending = false;
  function refresh() {
    if (pending) return;
    pending = true;
    requestAnimationFrame(() => {
      pending = false;
      try { paintUI(); } catch { /* never let the UI break editing */ }
    });
  }

  /* gred's words for a mode, from gred/src/segments.rs. */
  const MODE_WORD = { NORMAL: "Normal", INSERT: "Insert", VISUAL: "Visual", "V-LINE": "V-Line" };

  /* What the statusline says it is. A composer in normal or visual mode says
     so; with nothing editable focused the app's trees are live, which is
     Normal; inside anything that takes text it is Insert, as typing into a
     field is in gred. */
  function statusMode() {
    if (S.el && S.el === activeEditable()) return S.mode;
    const f = document.activeElement;
    return f && f.closest && f.closest(TEXT_KEYS) ? INSERT : NORMAL;
  }

  /* The title gred's statusline carries beside the pill is the buffer's. T3
     keeps the open thread's name in the window title. */
  function statusTitle() {
    return document.title.trim().replace(/(?:^|\s*[-|]\s*)T3 Code(?: \(Beta\))?$/i, "");
  }

  /* The statusline: gred's, as far as this can know it. It stands wherever
     the app has a composer, which is wherever these keys do anything. */
  function paintStatus() {
    const live = S.on && (SEQ.node || (S.el && S.el.isConnected) || document.querySelector(FORM_SEL));
    if (!live) { if (statusEl) statusEl.classList.remove("on"); return; }
    ui();
    const mode = statusMode();
    modeEl.dataset.mode = mode;
    modeEl.textContent = MODE_WORD[mode] || mode;
    keysOfEl.textContent = (SEQ.node ? SEQ.node.name : "")
      + (S.operator ? " " + S.operator : "")
      + (S.useClip ? ' "+' : "")
      + ((S.opCount + S.count) ? " " + (S.opCount + S.count) : "");
    titleEl.textContent = statusTitle();
    statusEl.classList.add("on");
  }

  /* The message line, under the statusline: the last thing said, on the page
     itself, in the colour of its level (gred's chrome::message_line). */
  function paintMsg() {
    const say = S.on && SEQ.flash ? SEQ.flash : "";
    if (!say) { if (msgEl) { msgEl.classList.remove("on"); msgEl.textContent = ""; } return; }
    ui();
    msgEl.textContent = say;
    msgEl.classList.add("on");
  }

  /* Fill each column from top to bottom. Shared grid tracks grow with their
     labels, so a wrapping description never enters the next row. */
  function paintKeys() {
    const h = S.on ? seqHint() : null;
    if (!h || !h.items.length) {
      if (keysEl) keysEl.classList.remove("on");
      keysShown = "";
      return;
    }
    ui();
    keysEl.classList.add("on");
    if (h.title !== keysShown) {
      keysShown = h.title;
      keysEl.textContent = "";
      const grid = document.createElement("div");
      grid.className = "t3vim-keys-grid t3vim-rise";
      for (const it of h.items) {
        const row = document.createElement("div");
        row.className = "t3vim-keys-row" + (it.none ? " none" : "") + (it.group ? " group" : "");
        const b = document.createElement("b");
        b.textContent = it.key;
        const i = document.createElement("i");
        i.textContent = it.desc;
        row.append(b, i);
        grid.appendChild(row);
      }
      keysEl.appendChild(grid);
      keysEl.scrollTop = 0;
      requestAnimationFrame(() => grid.classList.add("up"));
    }
    const grid = keysEl.firstChild;
    const available = keysEl.clientWidth - 2 * KEY_INSET;
    const columns = Math.min(h.items.length, Math.max(1, Math.floor((available + KEY_GAP) / KEY_COLUMN)));
    const rows = Math.ceil(h.items.length / columns);
    grid.style.gridTemplateColumns = "repeat(" + columns + ",minmax(0," + (KEY_COLUMN - KEY_GAP) + "px))";
    grid.style.gridTemplateRows = "repeat(" + rows + ",minmax(" + KEY_ROW + "px,auto))";
  }

  /* The caret. What mode it is and what is pending are the statusline's, as
     in gred; here only the block over the character is drawn. */
  function paint() {
    if (!S.on || !S.el || S.el !== activeEditable()) { hideUI(); return; }
    ui();

    if (S.mode === INSERT) {
      S.el.classList.remove("t3vim-normal");
      blockEl.style.display = "none";
      return;
    }
    S.el.classList.add("t3vim-normal");

    const ctx = here();
    if (!ctx) { blockEl.style.display = "none"; return; }
    const p = S.mode === NORMAL ? clampNormal(ctx.map, ctx.pos) : S.vpos;
    const t = ctx.map.text;
    const rect = caretRect(ctx.map, p);
    if (!rect) { blockEl.style.display = "none"; return; }

    const er = S.el.getBoundingClientRect();
    const bottom = footerEl.getBoundingClientRect().top;
    if (rect.top < er.top - 2 || rect.top + rect.height > Math.min(er.bottom + 2, bottom)) {
      blockEl.style.display = "none";
      return;
    }
    blockEl.style.display = "block";
    blockEl.style.left = rect.left + "px";
    blockEl.style.top = rect.top + "px";
    blockEl.style.width = Math.max(2, rect.width) + "px";
    blockEl.style.height = rect.height + "px";
    /* The block caret carries the character it covers, in the colour the
       composer's `caret ink` slot gives it (Role::OnAccent), so the block is
       solid as gred's is rather than a wash over the text. */
    const under = t[p] !== undefined && t[p] !== "\n" && t[p] !== " " ? t[p] : "";
    if (blockEl.textContent !== under) blockEl.textContent = under;
    if (under) {
      const cs = getComputedStyle(S.el);
      blockEl.style.font = cs.fontStyle + " " + cs.fontWeight + " " + cs.fontSize + "/"
        + rect.height + "px " + cs.fontFamily;
      blockEl.style.letterSpacing = cs.letterSpacing;
    }
  }

  /* -------------------------------------------------------------- wiring -- */

  const activeEditable = () => {
    const a = document.activeElement;
    if (!a) return null;
    if (a.classList && a.classList.contains("composer-tiptap")) return a;
    return a.closest ? a.closest(EDITABLE_SEL) : null;
  };

  const eat = (e) => { e.preventDefault(); e.stopPropagation(); e.stopImmediatePropagation(); };

  /* Keys with no composer focused: the sequence engine and the list keys run,
     and only where the focused thing does not want the keys itself. Space is
     taken as the leader even inside a scrollable area, so it no longer pages
     one; PageDown still does. */
  function onGlobalKey(e) {
    if (e.defaultPrevented) return;
    const t = e.target && e.target.nodeType === 1 ? e.target : document.activeElement;
    const f = document.activeElement;
    /* Anything taking text keeps every key; a focused list row reads
       Graphide's list table. */
    const takesText = (t && t.closest && t.closest(TEXT_KEYS)) || (f && f.closest && f.closest(TEXT_KEYS));
    const row = takesText ? null : listFocused(t);
    /* A pending sequence sees the key before the focused control does, so
       long as nothing is taking text. The list's own keys are sequences -
       dd, za, gg - and <C-w> may start on a sidebar row or button, which the
       NATIVE_KEYS bail below would otherwise cancel them for. */
    if (SEQ.node && !takesText) {
      const r = seqPendingKey(e);
      if (r === "eat") { eat(e); return; }
      if (r === "skip") return;
    }
    if (!SEQ.node && row && listKey(e, row)) { eat(e); return; }
    /* A prefix the app's tree owns, pressed on a row: it starts there, and
       the list gets its second key through seqStep's fall-through, which is
       how gg, gp and ]c reach the list. Not the leader: Space activates a
       focused row, here as everywhere on the web, and taking it would break
       the row for the sake of a leader nobody presses with one focused. */
    if (!SEQ.node && row && !e.ctrlKey && !e.metaKey && !e.altKey &&
        e.key !== " " && SEQ_STARTS.has(e.key)) {
      eat(e); seqStart(e.key, false); return;
    }
    /* The panes, from anywhere but a text box and the terminal: gred binds
       bare <C-h> <C-j> <C-k> <C-l> to the four directions in Normal and
       Visual mode (presets/gred.toml), beside the <C-w> tree. Inside the
       terminal they stay the shell's, and <C-w> then a direction is the way
       out, as it is in tmux. */
    if (!SEQ.node && !takesText && paneKey(e)) { eat(e); return; }
    /* <C-w> is the window prefix from anywhere outside text inputs and the
       terminal, including sidebar rows and focused controls (which have no use
       for <C-w>). */
    if (!SEQ.node && !takesText && e.ctrlKey && !e.altKey && !e.metaKey && !e.shiftKey && e.key === "w") {
      eat(e); seqStart("<C-w>", false); return;
    }
    /* The conversation reads its keys wherever the composer (or a list row)
       does not have them, which is gred's rule: a control keeps Space and
       Enter, and the keys it has no use for are the page's. */
    if (!SEQ.node && !takesText && !row && pageKey(e)) { eat(e); return; }
    if ((t && t.closest && t.closest(NATIVE_KEYS)) || (f && f.closest && f.closest(NATIVE_KEYS))) {
      if (SEQ.node) { seqCancel(); refresh(); }
      return;
    }
    const k = e.key;
    if (SEQ.node) {
      const r = seqPendingKey(e);
      if (r === "eat") eat(e);
      return;
    }
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (SEQ_STARTS.has(k)) { eat(e); seqStart(k, false); }
  }

  function onKeyDown(e) {
    if (!S.on || !e.isTrusted) return;
    if (keysEl?.classList.contains("on") &&
        (e.key === "Tab" || (document.activeElement === keysEl &&
          /^(ArrowUp|ArrowDown|PageUp|PageDown|Home|End| )$/.test(e.key)))) return;
    const el = activeEditable();
    if (!el) {
      if (S.el) { S.el = null; hideUI(); }
      onGlobalKey(e);
      return;
    }
    if (S.el !== el) { S.el = el; S.mode = INSERT; reset(); seqCancel(); }

    const k = e.key;
    const ctrlOnly = e.ctrlKey && !e.altKey && !e.metaKey;

    /* A pending sequence sees the key before anything else, Escape included. */
    if (SEQ.node && S.mode !== INSERT) {
      const r = seqPendingKey(e);
      if (r === "eat") { eat(e); return; }
      if (r === "skip") return;
    }

    if (k === "Escape" || (ctrlOnly && k === "[")) {
      if (S.mode === INSERT) {
        if (S.rec && S.dot && S.dot.isInsert) S.dot.insert = S.rec.join("");
        const m = scan(S.el), c = here();
        S.mode = NORMAL; S.rec = null; S.wantCol = null;
        if (c) {
          const to = clampNormal(m, Math.max(lineStart(m.text, c.pos), c.pos - 1));
          caretTo(m, to);
          scrollCaretIntoView(m, to);
        }
        refresh(); eat(e); return;
      }
      if (S.mode === VISUAL || S.mode === VLINE) { setMode(NORMAL); collapse(); refresh(); eat(e); return; }
      if (S.count || S.opCount || S.operator || S.pending) { reset(); refresh(); eat(e); return; }
      /* Normal mode with nothing typed of a command: an escape leaves, and
         the conversation takes the keys. gred's `Composer::rests` is the
         same test, and its page answers with `Typed::Leave`. */
      leaveComposer(); eat(e); return;
    }

    if (S.mode === INSERT) {
      /* The three erasers are vim's while typing, and T3's keybindings had
         all three: <C-w> closed the right panel, <C-u> opened the usage page
         and <C-h> stepped the pane ring. */
      if (ctrlOnly && !e.shiftKey && (k === "w" || k === "h" || k === "u")) {
        eat(e);
        eraseBack(k === "w" ? "word" : k === "h" ? "char" : "line");
        S.rec = null;                       /* what was typed is no longer what . repeats */
        refresh();
        return;
      }
      if (S.rec && !e.ctrlKey && !e.metaKey && !e.altKey) {
        if (k.length === 1) S.rec.push(k);
        else if (k === "Backspace") S.rec.pop();
        else if (k === "Enter" && e.shiftKey) S.rec.push("\n");
        else if (k === "Enter") S.rec = null;
      }
      return;                               /* insert mode behaves as T3 intends */
    }

    if (ctrlOnly && (k === "r" || k === "R")) {
      const n = takeCount();
      for (let i = 0; i < n; i++) redo();
      S.wantCol = null;
      setMode(NORMAL); refresh(); eat(e); return;
    }
    const free = !S.operator && !S.pending;  /* not mid-command: f<Space>, r], di[ stay vim's */
    if (ctrlOnly && !e.shiftKey && (k === "d" || k === "u") && free) {
      eat(e); halfPageComposer(k === "d" ? 1 : -1, takeCount()); return;
    }
    if (ctrlOnly && !e.shiftKey && k === "w" && free) { eat(e); seqStart("<C-w>", true); return; }
    /* The four directions from the composer too, as gred has them in Normal
       and Visual mode: the composer is a pane like any other. */
    if (ctrlOnly && !e.shiftKey && PANE_WORD[k] && free) { eat(e); paneGo(k); return; }
    if (e.ctrlKey || e.metaKey || e.altKey) return;   /* T3's own keybindings */
    if (k === "Enter") {
      if (S.pending === "r") { eat(e); handleKey("Enter"); return; }
      reset(); setMode(INSERT); return;   /* let T3 send */
    }
    if (k === "Tab") return;

    if (k.length !== 1) {
      if (k === "Backspace") {
        eat(e);
        if (S.pending) { reset(); refresh(); }
        else handleKey("h");
        return;
      }
      return;                               /* arrows, Home/End, F-keys: native */
    }

    eat(e);
    if (free && SEQ_STARTS.has(k)) { seqStart(k, true); return; }
    /* Graphide's `:` command line. T3's own `:` binding is guarded
       !editableFocus, which the focused composer fails, so send the command
       palette's chord from here, where editableFocus reads false. */
    if (free && k === ":") { S.count = ""; dispatchChord("c"); refresh(); return; }
    /* dd with nothing to delete settles the thread, which is what Graphide's
       composer does with it: "gred's own composer sends dd as the agents'
       list does, and archives" (fleet/src/composer.rs). */
    if (k === "d" && S.operator === "d" && scan(S.el).text === "") {
      reset(); refresh(); dispatchChord("p"); return;
    }
    try { handleKey(k); } catch { reset(); refresh(); }
  }

  /* On window, capture phase: this script runs before T3's module bundle, so
     it is registered ahead of T3's own window-capture key handlers and a key
     it eats mid-sequence (the t of <leader>tt) never reaches them. The
     synthetic chords it dispatches at window come back through here
     untrusted, and the isTrusted check drops them. */
  window.addEventListener("keydown", onKeyDown, true);
  document.addEventListener("focusin", () => {
    const el = activeEditable();
    if (el) { if (S.el !== el) { S.el = el; S.mode = INSERT; reset(); seqCancel(); } }
    else { S.el = null; hideUI(); }
    refresh();
  }, true);
  document.addEventListener("focusout", refresh, true);
  document.addEventListener("selectionchange", () => { if (S.el && S.mode !== INSERT) refresh(); });
  /* The statusline carries the thread's name, which T3 keeps in the window
     title: follow it, since switching thread presses no key here. */
  try {
    const title = document.querySelector("title");
    if (title) new MutationObserver(refresh).observe(title, { childList: true, characterData: true, subtree: true });
  } catch { /* a title that cannot be watched simply goes stale */ }
  window.addEventListener("resize", refresh, { passive: true });
  window.addEventListener("scroll", refresh, { passive: true, capture: true });

  function watchComposer() {
    const root = document.getElementById("root");
    if (root) {
      const hasForm = (nodes) => Array.from(nodes).some((node) => node.nodeType === Node.ELEMENT_NODE &&
        (node.matches(FORM_SEL) || node.querySelector(FORM_SEL)));
      new MutationObserver((records) => {
        if (S.on && records.some((record) => hasForm(record.addedNodes) || hasForm(record.removedNodes))) refresh();
      }).observe(root, { childList: true, subtree: true });
    }
    refresh();
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", watchComposer, { once: true });
  else watchComposer();

  window.__t3vim = {
    get state() { return { on: S.on, mode: S.mode, count: S.count, operator: S.operator, pending: S.pending, seq: SEQ.node ? SEQ.node.name : "" }; },

    /* Drive the handler without a real keypress. Used by the test page in
       this directory, and handy in devtools. */
    feed(key, mods) {
      const m = mods || {};
      onKeyDown({
        isTrusted: true,
        target: document.activeElement,
        defaultPrevented: false,
        key,
        ctrlKey: !!m.ctrl, shiftKey: !!m.shift, altKey: !!m.alt, metaKey: !!m.meta,
        repeat: !!m.repeat,
        preventDefault() {}, stopPropagation() {}, stopImmediatePropagation() {},
      });
      return this.debug();
    },
    feedKeys(str) {
      for (const ch of String(str)) this.feed(ch);
      return this.debug();
    },
    /* Feed a sequence in gred.toml notation: "<leader>sf", "<C-w>s", "gt". */
    feedSeq(str) {
      for (const k of seqTokens(str)) {
        if (k === "<C-w>") this.feed("w", { ctrl: true });
        else this.feed(k, k.length === 1 && k !== k.toLowerCase() ? { shift: true } : undefined);
      }
      return this.debug();
    },
    hint() { return seqHint(); },
    /* The last thing said on the message line, as gred's `:messages` holds
       it: what a key with no T3 counterpart answered with. */
    said() { return SEQ.flash; },
    paintNow() { paintUI(); },
    /* Fire the hint panel's TIMEOUTLEN_MS wait at once, so a test can check
       the panel without sleeping for it. */
    showHintNow() {
      if (SEQ.showTimer) { clearTimeout(SEQ.showTimer); SEQ.showTimer = 0; }
      if (SEQ.node) { SEQ.show = true; refresh(); }
      return seqHint();
    },
    get sent() { return SEQ.sent; },
    get listSent() { return LIST.sent; },
    /* The panes as this file sees them, and where a direction would go, so a
       test can check the walk without a focus to move. */
    panes() { return panes().map((p) => ({ name: p.name, order: p.order })); },
    paneToward(dir) {
      const list = panes();
      const from = paneHere(list);
      if (!from) return null;
      const to = paneNearest(list, from, dir);
      return to ? to.name : null;
    },
    get paneSent() { return PANE.sent; },
    /* Graphide's list keys and what each reaches here, for the table in
       GRAPHIDE-PARITY.md and the test that keeps it honest. */
    listKeys() { return LIST_ROWS.map(([keys, act, desc]) => ({ keys, act, desc })); },
    /* Land the view where the glide is taking it, at once: a test should not
       have to wait for frames, and headless Chromium serves few of them. */
    scrollNow() {
      if (SCROLL.raf) {
        cancelAnimationFrame(SCROLL.raf);
        SCROLL.raf = 0;
        if (SCROLL.el) {
          SCROLL.el.scrollTop = SCROLL.to;
          SCROLL.el.style.scrollBehavior = SCROLL.was || "";
        }
      }
      return SCROLL.el ? SCROLL.el.scrollTop : 0;
    },
    timeoutlenMs: TIMEOUTLEN_MS,
    step: STEP,
    debug() {
      const c = here();
      if (!c) return { mode: S.mode, seq: SEQ.node ? SEQ.node.name : "", count: S.count, pending: S.pending };
      return {
        text: c.map.text,
        pos: S.mode === NORMAL ? clampNormal(c.map, c.pos) : c.pos,
        mode: S.mode, vpos: S.vpos, anchor: S.anchor,
        reg: S.reg, count: S.count, operator: S.operator, pending: S.pending,
        seq: SEQ.node ? SEQ.node.name : "",
      };
    },
    setCaret(p) { const m = scan(S.el); caretTo(m, p); S.mode = NORMAL; refresh(); return this.debug(); },
    attach(el) { S.el = el; S.mode = NORMAL; reset(); seqCancel(); return this.debug(); },
    enable() { S.on = true; lsSet(SWITCH, "on"); refresh(); return "vim mode on"; },
    disable() { S.on = false; lsSet(SWITCH, "off"); S.mode = INSERT; hideUI(); refresh(); return "vim mode off, composer is a plain text box again"; },
    version: 2,
  };
})();
