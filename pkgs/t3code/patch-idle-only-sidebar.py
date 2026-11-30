#!/usr/bin/env python3
"""Patch T3 Code so marked threads only appear when everything else is working or settled.

Marks individual threads (via the thread right-click menu or multi-select menu)
as "Only show when clear". While any other non-marked, non-pinned, non-snoozed
thread is active (needs attention rather than working or settled), marked
threads stay out of the Active inbox and tuck into a collapsed "When clear"
shelf at the bottom of the sidebar. The moment every other non-pinned thread is
working, settled, or snoozed, the marked threads automatically appear in Active.

Patches only main-*.js inside app.asar using the same append-and-repoint
strategy as patch-fifo-sidebar.py, keeping app.asar.unpacked flags and every
other entry byte-identical.

Runtime escape hatch: localStorage['t3code:sidebar-idle-only'] = 'off' disables
filtering and hides the menu item without a rebuild.

Fails loudly if any anchor pattern is missing or ambiguous, so an upstream T3
release that rewrites the sidebar stops the build instead of shipping a
half-patched bundle.
"""

import hashlib
import json
import re
import struct
import sys

MARKER = "t3code-idle-only-sidebar"
ASSETS_DIR = ("apps", "server", "dist", "client", "assets")

# Helper store injected right before the sidebar thread-partitioning function.
# Uses localStorage so choices persist across restarts and sync across windows.
STORE_JS = (
    "/* " + MARKER + " */"
    "var __t3IdleOnly=(()=>{"
    "let K=`t3code:sidebar-idle-only:threads`,"
    "O=`t3code:sidebar-idle-only`,"
    "E=`t3code:sidebar:idle-only-expanded`,"
    "L=new Set,v=0,cr=null,cs=new Set;"
    "let rd=()=>{try{"
    "let r=typeof localStorage<`u`?localStorage.getItem(K):null;"
    "if(r!==cr){cr=r;let a=r?JSON.parse(r):[];"
    "cs=new Set(Array.isArray(a)?a.filter(x=>typeof x===`string`):[])}"
    "}catch{cr=null;cs=new Set}return cs};"
    "let wr=s=>{let a=[...s];cs=new Set(a);"
    "try{let r=JSON.stringify(a);cr=r;"
    "typeof localStorage<`u`&&localStorage.setItem(K,r)}catch{}"
    "v++;for(let f of L)f()};"
    "let off=()=>{try{return typeof localStorage<`u`&&localStorage.getItem(O)===`off`}catch{return!1}};"
    "let exp=()=>{try{return typeof localStorage<`u`&&localStorage.getItem(E)===`true`}catch{return!1}};"
    "let tExp=()=>{try{typeof localStorage<`u`&&localStorage.setItem(E,exp()?`false`:`true`)}catch{}"
    "v++;for(let f of L)f()};"
    "if(typeof window<`u`&&typeof window.addEventListener===`function`){"
    "window.addEventListener(`storage`,e=>{"
    "if(!e||e.key===K||e.key===O||e.key===E){cr=Symbol();v++;for(let f of L)f()}})}"
    "let api={"
    "subscribe:f=>(L.add(f),()=>L.delete(f)),"
    "getSnapshot:()=>v,"
    "isDisabled:off,"
    "has:k=>rd().has(k),"
    "list:()=>[...rd()],"
    "set:(ks,on)=>{let n=new Set(rd());for(let k of ks)on?n.add(k):n.delete(k);wr(n)},"
    "toggle:k=>{let n=new Set(rd());n.has(k)?n.delete(k):n.add(k);wr(n);return n.has(k)},"
    "getExpanded:exp,"
    "toggleExpanded:tExp"
    "};"
    "if(typeof globalThis<`u`)globalThis.__t3IdleOnly=api;"
    "return api})();"
)

ID = r"[A-Za-z_$][\w$]*"

# 1. Menu disabled-check allowlist (_R) so local idle-only toggle works even when
#    an environment is read-only or disconnected.
ALLOWLIST_RE = re.compile(
    rf"function (?P<fn>{ID})\((?P<arg>{ID})\)\{{"
    r"return!\[`find`,`new-thread-on-branch`,`project-settings`,`mark-unread`,"
    r"`share-guest`,`copy`,`copy-path`,`copy-branch`,`copy-thread`,`copy-thread-id`\]\.includes\((?P=arg)\)\}"
)

# 2. Single-thread context menu builder (yR): insert toggle right after snooze.
THREAD_MENU_RE = re.compile(
    rf"\{{id:`snooze:custom`,label:(?P<trFn>{ID})\((?P<msgFn>{ID})\(`Custom…`\)\),separatorBefore:(?P<opts>{ID})\.snoozePresets\.length>0\}}\]\}}\]:\[\],"
    r"(?=\{id:`rename`,)"
)

# 3. Shelf header component (cU): capture the shelf toggle button component (rU)
#    and JSX runtime namespace ($) without hardcoding minified names.
SHELF_HEADER_RE = re.compile(
    rf"=\(0,(?P<jsx>{ID})\.jsx\)\((?P<btn>{ID}),\{{"
    r'"data-sidebar-row":' + rf"{ID},"
    rf"onClick:{ID}\.toggle\.onToggle,"
    rf"expanded:{ID}\.toggle\.expanded,"
    rf"tone:{ID},"
    r'"data-testid":' + rf"{ID},"
    rf"accessory:{ID},children:{ID}\.label\}}\)"
)

# 4. Sidebar thread partitioning function (RU): split activeThreads into
#    normal vs idle-only, hiding idle-only into deferredThreads when any normal
#    non-working thread is active.
PARTITION_RE = re.compile(
    rf"(?P<head>function (?P<fn>{ID})\((?P<arg>{ID})\)\{{"
    rf"let\{{threads:{ID},scopedProjectKeys:{ID},delegatedUnderParent:{ID},"
    rf"serverConfigs:{ID},optimisticDrop:(?P<drop>{ID}),"
    rf"workingShelfEnabled:(?P<ws>{ID}),sortActiveBySend:(?P<sbs>{ID})\}}=(?P=arg),)"
    rf"(?P<body>.*?)"
    rf"(?P<obs>{ID})={ID}\.observe\((?P=ws)\?{ID}:null\),"
    rf"(?P<mid>.*?)"
    rf"(?P<mfn>{ID})=\({ID},{ID}=!1\)=>(?P=ws)&&\({ID}\?(?P<isw>{ID})\({ID}\):(?P=obs)\.isWorking\({ID}\)\)\?{ID}:{ID},"
    rf"(?P<mid2>.*?)"
    rf"let (?P<pinSorted>{ID})={ID}\({ID}\),(?P<actSorted>{ID})=(?P=sbs)\?{ID}\({ID}\):(?P=ws)\?{ID}\({ID},(?P=obs)\.returnedAt\):{ID}\({ID}\);"
    rf"return\{{pinnedThreads:(?P=drop)\?\.section!==`pinned`\|\|(?P=drop)\.order===null\?(?P=pinSorted):{ID}\(\{{items:(?P=pinSorted),preferredIds:(?P=drop)\.order,getId:(?P<gid>{ID})=>(?P<keyFn>{ID})\((?P<refFn>{ID})\((?P=gid)\.environmentId,(?P=gid)\.id\)\)\}}\),"
    rf"(?P<retMid>draggableThreadKeys:{ID},activeReorderableThreadKeys:{ID},"
    rf"activeThreads:(?P=drop)\?\.section!==`active`\|\|(?P=drop)\.order===null\?(?P=actSorted):{ID}\(\{{items:(?P=actSorted),preferredIds:(?P=drop)\.order,getId:{ID}=>(?P=keyFn)\((?P=refFn)\({ID}\.environmentId,{ID}\.id\)\)\}}\),"
    rf"workingThreads:{ID}\({ID}\),snoozedThreads:{ID}\.toSorted\(.*?\),settledThreads:{ID}\({ID}\),visibleThreads:{ID},snoozeNow:{ID})\}}\}}"
)

# 5a. TU hook: subscribe to __t3IdleOnly, include version in clockKey,
#     destructure deferredThreads, compute visibleDeferredThreads, include in
#     searchableThreads, threadByKey, sectionByThreadKey, and return object.
TU_SUB_RE = re.compile(
    rf"(?P<h>{ID})=\(0,(?P<react>{ID})\.useSyncExternalStore\)\((?P<store>{ID})\.subscribe,(?P=store)\.getSnapshot\),"
)
TU_CLOCK_RE = re.compile(
    rf"(?P<res>{ID})=(?P<partFn>{ID})\(\{{threads:(?P<thr>{ID}),scopedProjectKeys:{ID},"
    rf"delegatedUnderParent:{ID},serverConfigs:{ID},connectedEnvironmentIds:{ID},"
    rf"optimisticDrop:{ID},workingShelfEnabled:{ID},sortActiveBySend:{ID}!==null,"
    rf"clockKey:`\$\{{(?P<g>{ID})\}}:\$\{{(?P<u>{ID})\}}:\$\{{(?P<h>{ID})\}}`\}}\),"
    rf"\{{pinnedThreads:(?P<j>{ID}),activeThreads:(?P<M>{ID}),workingThreads:(?P<N>{ID}),"
    rf"snoozedThreads:(?P<P>{ID}),settledThreads:(?P<F>{ID})\}}=(?P=res),"
)
TU_VIS_RE = re.compile(
    rf"(?P<U>{ID})=(?P<v>{ID})\?(?P<H>{ID}):(?P<wU>{ID})\((?P=H),(?P<p>{ID})\),"
    rf"(?P<ee>{ID})=(?P<b>{ID})\?(?P<P>{ID}):(?P=wU)\((?P=P),(?P=p)\),"
    rf"(?P<te>{ID})=(?P<S>{ID})\?(?P<N>{ID}):(?P=wU)\((?P=N),(?P<l>{ID})\),"
)
TU_W_RE = re.compile(
    rf"(?P<W>{ID})=\[\.\.\.(?P<j>{ID}),\.\.\.(?P<ne>{ID})===null\?(?P<M>{ID}):(?P=ne)\.flatMap\((?P<PU>{ID})\),"
    rf"\.\.\.(?P<te>{ID}),\.\.\.(?P<ee>{ID}),\.\.\.(?P<U>{ID})\],"
    rf"(?P<re>{ID})=new Map;"
    rf"for\(let\[{ID},{ID}\]of\[\[(?P=j),`pinned`\],\[(?P=M),`active`\],\[{ID},`working`\],\[{ID},`snoozed`\],\[{ID},`settled`\]\]\)"
    rf"for\(let (?P<it>{ID}) of {ID}\)(?P=re)\.set\((?P<xU>{ID})\((?P=it)\),{ID}\);"
)
TU_RET_RE = re.compile(
    rf"searchableThreads:\[\.\.\.(?P<j>{ID}),\.\.\.(?P<M>{ID}),\.\.\.(?P<N>{ID}),\.\.\.(?P<P>{ID}),\.\.\.(?P<F>{ID})\],"
    rf"(?P<mid>.*?)"
    rf"visibleWorkingThreads:(?P<te>{ID}),"
    rf"orderedThreadKeys:(?P<W>{ID})\.map\((?P<xU>{ID})\),"
    rf"threadByKey:new Map\((?P=W)\.map\((?P<kU>{ID})\)\),"
)

# 6. Sidebar component: destructure deferred shelf state from TU(...).
SIDEBAR_DESTRUCT_RE = re.compile(
    rf"visibleWorkingThreads:(?P<dr>{ID}),orderedThreadKeys:(?P<fr>{ID}),"
    rf"threadByKey:(?P<pr>{ID}),settledThreadKeys:(?P<mr>{ID}),"
    rf"snoozedThreadKeys:(?P<hr>{ID}),sectionByThreadKey:(?P<gr>{ID}),"
)

# Capture auto-advance helper (gi) for single-thread menu auto-advance.
AUTO_ADVANCE_RE = re.compile(
    rf"(?P<adv>{ID})\((?P<k>{ID}),(?P<opts>{ID})\.coSettlingKeys\)"
)

# 7. Multi-select context menu (Za): add toggle item and handler.
MULTI_MENU_SHOW_RE = re.compile(
    rf"(?P<sel>{ID})={ID}\.filter\({ID}=>{ID}\.current\.has\({ID}\)\);if\((?P=sel)\.length===0\)return;let (?P<cnt>{ID})=(?P=sel)\.length,"
    rf"(?P<mid>.*?)"
    rf"\{{id:`snooze:custom`,label:(?P<trFn>{ID})\(`Custom…`\),separatorBefore:{ID}\.length>0,disabled:!{ID}\({ID},!0\)\}}\]\}}\]:\[\],"
    rf"(?=\.\.\.{ID}\?\[\{{\.\.\.{ID},disabled:)"
)
MULTI_MENU_HANDLE_RE = re.compile(
    rf"if\((?P<res>{ID})\._tag===`Failure`\|\|(?P=res)\.value===null\)return;"
    rf"let (?P<y>{ID})=(?P=res)\.value===`unpin`\?"
)
MULTI_MENU_CLEAR_SEL_RE = re.compile(
    rf"if\((?P<res>{ID})\.value===`mark-unread`\)\{{for\(let {ID} of (?P<sel>{ID})\)\{{let {ID}={ID}\.current\.get\({ID}\);{ID}&&{ID}\({ID}\({ID}\.environmentId,{ID}\.id\)\)\}}(?P<clearSel>{ID})\(\);return\}}"
)

# 8. Single-thread context menu (to): pass isIdleOnly and handle idle-only:on/off.
SINGLE_MENU_CALL_RE = re.compile(
    rf"let (?P<key>{ID})=(?P<keyFn>{ID})\((?P<ref>{ID})\),(?P<sel>{ID})={ID}\.getState\(\);"
    rf"(?P<mid>.*?)"
    rf"isPinned:(?P<pin>{ID}),isSettled:(?P<set>{ID}),"
)
SINGLE_MENU_SWITCH_RE = re.compile(
    rf"case`pin`:(?P<pinFn>{ID})\((?P<ref>{ID})\);return;case`unpin`:(?P<unpinFn>{ID})\((?P=ref)\);return;"
)

# 9. Sidebar <ul> row renderer and bottom "When clear" shelf.
ROW_HELPER_RE = re.compile(
    rf"children:\[\(\(\)=>\{{"
    rf"let (?P<rowFn>{ID})=\((?P<thr>{ID}),(?P<sec>{ID}),(?P<par>{ID})\)=>\{{let (?P<rk>{ID})={ID}\({ID}\((?P=thr)\.environmentId,(?P=thr)\.id\)\),"
    rf"(?P<vr>{ID})=(?P=par)\?{ID}\?`folder-multiline`:`folder`:(?P=sec)===`active`\|\|(?P=sec)===`pinned`\|\|(?P=sec)===`working`\?`card`:`slim`;"
    rf"return\(0,(?P<jsx>{ID})\.jsx\)\((?P<rowComp>{ID}),\{{sortableId:(?P=rk),contextDrag:{ID},"
    rf"sortableDisabled:(?P<sdis>[^,]+),thread:(?P=thr),variant:(?P=vr),"
    rf"navigationParent:(?P=par)\?\?\((?P=sec)===`working`\|\|(?P=sec)===`snoozed`\|\|(?P=sec)===`settled`\?`shelf:\$\{{(?P=sec)\}}`:void 0\),"
)
UL_END_RE = re.compile(
    rf"return (?P<arr>{ID})\}}\)\(\),"
    rf"(?P<showMore>{ID}&&{ID}>0\?\(0,(?P<jsx>{ID})\.jsx\)\(`li`,\{{className:`list-none`,"
    rf"children:\(0,(?P=jsx)\.jsxs\)\(`button`,\{{type:`button`,\"data-sidebar-row\":`settled:more`,"
    rf"\"data-sidebar-parent\":`shelf:settled`.*?\}}\)\}}\):null)\]\}}\)"
)


def die(msg):
    sys.stderr.write("patch-idle-only-sidebar: %s\n" % msg)
    raise SystemExit(1)


def pad4(n):
    return (4 - (n % 4)) % 4


def read_header(buf):
    if len(buf) < 16:
        die("app.asar is too small to be an asar")
    (field_len,) = struct.unpack_from("<I", buf, 0)
    if field_len != 4:
        die("unexpected asar size-pickle length %d (want 4)" % field_len)
    (header_size,) = struct.unpack_from("<I", buf, 4)
    (payload_size,) = struct.unpack_from("<I", buf, 8)
    (str_len,) = struct.unpack_from("<I", buf, 12)
    if 4 + payload_size != header_size:
        die("asar header pickle is inconsistent (%d vs %d)" % (4 + payload_size, header_size))
    raw = buf[16:16 + str_len]
    try:
        header = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        die("asar header is not JSON: %s" % exc)
    return header, header_size, 8 + header_size


def write_header(header):
    raw = json.dumps(header, separators=(",", ":")).encode("utf-8")
    body = struct.pack("<I", len(raw)) + raw
    body += b"\0" * pad4(len(body))
    payload_size = len(body)
    header_size = 4 + payload_size
    return struct.pack("<II", 4, header_size) + struct.pack("<I", payload_size) + body


def assets_dir(header):
    node = header
    for part in ASSETS_DIR:
        files = node.get("files")
        if not isinstance(files, dict) or part not in files:
            die("asar has no directory %r (T3's renderer layout changed)" % part)
        node = files[part]
    files = node.get("files")
    if not isinstance(files, dict):
        die("assets node has no files map")
    return files


def find_asset(files, prefix):
    matches = [
        (name, item)
        for name, item in files.items()
        if name.startswith(prefix) and name.endswith(".js") and "files" not in item
    ]
    if len(matches) != 1:
        die("expected 1 asset matching %s*.js, found %d (%s)" % (
            prefix, len(matches), ", ".join(name for name, _ in matches)
        ))
    name, item = matches[0]
    if "offset" not in item or "size" not in item:
        die("%s has no offset/size (is it unpacked?)" % name)
    return name, item


def match_one(pattern, src, desc):
    matches = list(pattern.finditer(src))
    if len(matches) != 1:
        die("expected 1 match for %s, found %d" % (desc, len(matches)))
    return matches[0]


def sub_one(pattern, repl_fn, src, desc):
    m = match_one(pattern, src, desc)
    return src[:m.start()] + repl_fn(m) + src[m.end():]


def patch_main(src):
    if MARKER in src:
        die("main bundle is already patched")

    # Capture helper component names before mutating.
    m_shelf = match_one(SHELF_HEADER_RE, src, "shelf header button component")
    shelf_jsx, shelf_btn = m_shelf.group("jsx", "btn")

    m_dest = match_one(SIDEBAR_DESTRUCT_RE, src, "Sidebar TU destructure")
    fr_name, pr_name, mr_name, hr_name, gr_name = m_dest.group("fr", "pr", "mr", "hr", "gr")

    refs_re = re.compile(
        rf"(?P<ordRef>{ID})\.current={re.escape(fr_name)},"
        rf"{ID}\.current={re.escape(pr_name)},"
        rf"{ID}\.current={re.escape(mr_name)},"
        rf"{ID}\.current={re.escape(hr_name)},"
        rf"(?P<secRef>{ID})\.current={re.escape(gr_name)}"
    )
    m_refs = match_one(refs_re, src, "Sidebar ref sync")
    ord_ref, sec_ref = m_refs.group("ordRef", "secRef")

    m_adv = match_one(AUTO_ADVANCE_RE, src, "auto-advance helper")
    adv_fn = m_adv.group("adv")

    # 1. Allow idle-only menu actions even when an environment is read-only.
    def repl_allowlist(m):
        fn, arg = m.group("fn", "arg")
        return (
            f"function {fn}({arg}){{"
            "return![`find`,`new-thread-on-branch`,`project-settings`,`mark-unread`,"
            "`share-guest`,`copy`,`copy-path`,`copy-branch`,`copy-thread`,`copy-thread-id`,"
            f"`idle-only:on`,`idle-only:off`].includes({arg})}}"
        )
    src = sub_one(ALLOWLIST_RE, repl_allowlist, src, "menu allowlist (_R)")

    # 2. Add "Only show when clear" / "Always show" to single-thread context menu.
    def repl_thread_menu(m):
        opts = m.group("opts")
        return (
            m.group(0)
            + f"...!__t3IdleOnly.isDisabled()?[{opts}.isIdleOnly?"
            + "{id:`idle-only:off`,label:`Always show`,icon:`timer`}:"
            + "{id:`idle-only:on`,label:`Only show when clear`,icon:`timer`}]:[],"
        )
    src = sub_one(THREAD_MENU_RE, repl_thread_menu, src, "single-thread menu (yR)")

    # 3. Inject __t3IdleOnly store right before RU and partition activeThreads.
    def repl_partition(m):
        head = m.group("head")
        body = m.group("body")
        obs = m.group("obs")
        mid = m.group("mid")
        mfn = m.group("mfn")
        isw = m.group("isw")
        ws = m.group("ws")
        sbs = m.group("sbs")
        mid2 = m.group("mid2")
        pin_sorted = m.group("pinSorted")
        act_sorted = m.group("actSorted")
        key_fn = m.group("keyFn")
        ref_fn = m.group("refFn")
        ret_mid = m.group("retMid")
        orig = m.group(0)
        # Splice deferred filter right before `return{pinnedThreads:`
        ret_idx = orig.index("return{pinnedThreads:")
        filter_js = (
            "let __t3Def=[];"
            "if(!__t3IdleOnly.isDisabled()){"
            "let __t3Norm=[],__t3Idle=[];"
            f"for(let __t of {act_sorted})"
            f"(__t3IdleOnly.has({key_fn}({ref_fn}(__t.environmentId,__t.id)))?__t3Idle:__t3Norm).push(__t);"
            f"let __t3Busy=__t3Norm.some(__t=>!({ws}?{obs}.isWorking(__t):{isw}(__t)));"
            f"if(__t3Busy&&__t3Idle.length>0){{{act_sorted}=__t3Norm;__t3Def=__t3Idle}}"
            "}"
        )
        # Add deferredThreads:__t3Def to returned object
        patched_ru = orig[:ret_idx] + filter_js + orig[ret_idx:-2] + ",deferredThreads:__t3Def}}"
        return STORE_JS + patched_ru
    src = sub_one(PARTITION_RE, repl_partition, src, "sidebar partition (RU)")

    # 4. Wire __t3IdleOnly reactive subscription + deferred shelf state in TU.
    def repl_tu_sub(m):
        react = m.group("react")
        return (
            m.group(0)
            + f"__t3IoVer=(0,{react}.useSyncExternalStore)(__t3IdleOnly.subscribe,__t3IdleOnly.getSnapshot),"
        )
    src = sub_one(TU_SUB_RE, repl_tu_sub, src, "TU external store subscription")

    def repl_tu_clock(m):
        res, g, u, h = m.group("res", "g", "u", "h")
        orig = m.group(0)
        orig = orig.replace(
            f"clockKey:`${{{g}}}:${{{u}}}:${{{h}}}`",
            f"clockKey:`${{{g}}}:${{{u}}}:${{{h}}}:${{__t3IoVer}}`",
            1,
        )
        return orig + f"__t3Def={res}.deferredThreads??[],"
    src = sub_one(TU_CLOCK_RE, repl_tu_clock, src, "TU clockKey and deferredThreads")

    def repl_tu_vis(m):
        wU, p = m.group("wU", "p")
        return (
            m.group(0)
            + f"__t3DefExp=__t3IdleOnly.getExpanded(),"
            + f"__t3VisDef=__t3DefExp?__t3Def:{wU}(__t3Def,{p}),"
        )
    src = sub_one(TU_VIS_RE, repl_tu_vis, src, "TU visibleDeferredThreads")

    def repl_tu_w(m):
        W, re_map, xU = m.group("W", "re", "xU")
        orig = m.group(0)
        # Include __t3VisDef in W so keyboard nav & selection work when expanded,
        # and mark every deferred thread in sectionByThreadKey as 'deferred'.
        orig = orig.replace(
            f",...{m.group('U')}],",
            f",...{m.group('U')},...__t3VisDef],",
            1,
        )
        return orig + f"for(let __dt of __t3Def){re_map}.set({xU}(__dt),`deferred`);"
    src = sub_one(TU_W_RE, repl_tu_w, src, "TU ordered list and section map")

    def repl_tu_ret(m):
        W, kU, F = m.group("W", "kU", "F")
        orig = m.group(0)
        orig = orig.replace(f",...{F}],", f",...{F},...__t3Def],", 1)
        orig = orig.replace(
            f"threadByKey:new Map({W}.map({kU})),",
            f"threadByKey:new Map([...{W},...__t3Def].map({kU})),"
            "deferredThreads:__t3Def,visibleDeferredThreads:__t3VisDef,"
            "deferredShelfExpanded:__t3DefExp,toggleDeferredShelf:__t3IdleOnly.toggleExpanded,",
            1,
        )
        return orig
    src = sub_one(TU_RET_RE, repl_tu_ret, src, "TU return object")

    # 5. Destructure deferred shelf state in Sidebar.
    def repl_sidebar_destruct(m):
        return (
            "deferredThreads:__t3Def,visibleDeferredThreads:__t3VisDef,"
            "deferredShelfExpanded:__t3DefExp,toggleDeferredShelf:__t3ToggleDef,"
            + m.group(0)
        )
    src = sub_one(SIDEBAR_DESTRUCT_RE, repl_sidebar_destruct, src, "Sidebar TU destructure")

    # 6. Multi-select context menu: show toggle item and handle before YU guard.
    m_multi_clear = match_one(MULTI_MENU_CLEAR_SEL_RE, src, "multi-select clear selection")
    multi_sel_var = m_multi_clear.group("sel")
    multi_clear_fn = m_multi_clear.group("clearSel")

    def repl_multi_show(m):
        sel, cnt = m.group("sel", "cnt")
        return (
            m.group(0)
            + f"...!__t3IdleOnly.isDisabled()?[{sel}.every(__k=>__t3IdleOnly.has(__k))?"
            + f"{{id:`idle-only:off`,label:`Always show (${{{cnt}}})`,icon:`timer`}}:"
            + f"{{id:`idle-only:on`,label:`Only show when clear (${{{cnt}}})`,icon:`timer`}}]:[],"
        )
    src = sub_one(MULTI_MENU_SHOW_RE, repl_multi_show, src, "multi-select menu items")

    def repl_multi_handle(m):
        res = m.group("res")
        guard = f"if({res}._tag===`Failure`||{res}.value===null)return;"
        handler = (
            f"if({res}.value===`idle-only:on`||{res}.value===`idle-only:off`){{"
            f"__t3IdleOnly.set({multi_sel_var},{res}.value===`idle-only:on`);"
            f"{multi_clear_fn}();return}}"
        )
        return guard + handler + m.group(0)[len(guard):]
    src = sub_one(MULTI_MENU_HANDLE_RE, repl_multi_handle, src, "multi-select menu handler")

    # 7. Single-thread context menu: pass isIdleOnly and handle idle-only:on/off
    #    with auto-advance when hiding the currently active thread while busy.
    m_single = match_one(SINGLE_MENU_CALL_RE, src, "single-thread menu call")
    single_key_var = m_single.group("key")
    single_ref_var = m_single.group("ref")

    def repl_single_call(m):
        key = m.group("key")
        pin, settled = m.group("pin", "set")
        return m.group(0)[:-len(f"isPinned:{pin},isSettled:{settled},")] + (
            f"isPinned:{pin},isSettled:{settled},isIdleOnly:__t3IdleOnly.has({key}),"
        )
    src = sub_one(SINGLE_MENU_CALL_RE, repl_single_call, src, "single-thread menu isIdleOnly prop")

    def repl_single_switch(m):
        ref = m.group("ref")
        if ref != single_ref_var:
            die("single-thread switch ref var mismatch (%s vs %s)" % (ref, single_ref_var))
        return (
            m.group(0)
            + "case`idle-only:on`:{"
            + f"let __other={sec_ref}.current.get({single_key_var})===`active`&&{ord_ref}.current.some(__k=>__k!=={single_key_var}&&{sec_ref}.current.get(__k)===`active`&&!__t3IdleOnly.has(__k));"
            + f"__t3IdleOnly.set([{single_key_var}],!0);"
            + f"if(__other){{let __skip=new Set([{single_key_var},...__t3IdleOnly.list()]);{adv_fn}({single_key_var},__skip)?.()}}"
            + "return}"
            + f"case`idle-only:off`:__t3IdleOnly.set([{single_key_var}],!1);return;"
        )
    src = sub_one(SINGLE_MENU_SWITCH_RE, repl_single_switch, src, "single-thread menu switch")

    # 8. Render the collapsed "When clear" shelf at the bottom of the sidebar <ul>
    #    when deferred threads are currently hidden.
    m_row = match_one(ROW_HELPER_RE, src, "sidebar row helper")
    row_fn = m_row.group("rowFn")

    def repl_row_helper(m):
        sec, sdis = m.group("sec", "sdis")
        orig = m.group(0)
        orig = orig.replace("children:[(()=>{", "children:[...(()=>{", 1)
        orig = orig.replace(
            f"sortableDisabled:{sdis},",
            f"sortableDisabled:{sec}===`deferred`||{sdis},",
            1,
        )
        orig = orig.replace(
            f"{sec}===`settled`?`shelf:${{{sec}}}`:void 0)",
            f"{sec}===`settled`||{sec}===`deferred`?`shelf:${{{sec}}}`:void 0)",
            1,
        )
        return orig
    src = sub_one(ROW_HELPER_RE, repl_row_helper, src, "sidebar row helper")

    def repl_ul_end(m):
        arr, show_more, jsx = m.group("arr", "showMore", "jsx")
        if jsx != shelf_jsx:
            die("JSX runtime mismatch (%s vs %s)" % (jsx, shelf_jsx))
        deferred_shelf = (
            "let __t3d=__t3Def.length>0?["
            f"(0,{jsx}.jsx)(`li`,{{"
            '"data-thread-selection-safe":!0,'
            '"data-testid":`sidebar-deferred-header`,'
            "className:`list-none relative mx-0.5 h-8`,"
            f"children:(0,{jsx}.jsx)({shelf_btn},{{"
            '"data-sidebar-row":`shelf:deferred`,'
            "onClick:__t3ToggleDef,"
            "expanded:__t3DefExp,"
            "tone:`muted`,"
            '"data-testid":`sidebar-deferred-shelf-toggle`,'
            f"accessory:(0,{jsx}.jsx)(`span`,{{className:`font-normal tabular-nums`,children:__t3Def.length}}),"
            "children:`When clear`"
            "})},`deferred-shelf-header`),"
            f"...__t3VisDef.map(__dt=>{row_fn}(__dt,`deferred`))]:null;"
        )
        return f"{deferred_shelf}return[{arr},({show_more}),__t3d]}})()]}})"
    src = sub_one(UL_END_RE, repl_ul_end, src, "sidebar ul deferred shelf")

    return src


def update_integrity(item, data):
    integrity = item.get("integrity")
    if not isinstance(integrity, dict):
        return
    if integrity.get("algorithm") != "SHA256":
        return
    block_size = int(integrity.get("blockSize", 4194304))
    integrity["hash"] = hashlib.sha256(data).hexdigest()
    blocks = []
    for off in range(0, len(data), block_size):
        blocks.append(hashlib.sha256(data[off:off + block_size]).hexdigest())
    if not blocks:
        blocks.append(hashlib.sha256(b"").hexdigest())
    integrity["blocks"] = blocks


def payload_patch(payload, item, patched_bytes):
    item["offset"] = str(len(payload))
    item["size"] = len(patched_bytes)
    update_integrity(item, patched_bytes)
    return payload + patched_bytes


def main():
    if len(sys.argv) != 2:
        die("usage: patch-idle-only-sidebar.py <app.asar>")
    asar_path = sys.argv[1]

    with open(asar_path, "rb") as fh:
        buf = fh.read()

    header, _, payload_start = read_header(buf)
    files = assets_dir(header)
    main_name, main_item = find_asset(files, "main-")

    payload = buf[payload_start:]
    m_off, m_size = int(main_item["offset"]), int(main_item["size"])
    main_src = payload[m_off:m_off + m_size].decode("utf-8")
    main_patched = patch_main(main_src).encode("utf-8")

    payload = payload_patch(payload, main_item, main_patched)
    out = write_header(header) + payload
    with open(asar_path, "wb") as fh:
        fh.write(out)

    # Verify the patched entry reads back intact.
    header2, _, start2 = read_header(out)
    it2 = assets_dir(header2)[main_name]
    at = start2 + int(it2["offset"])
    got = out[at:at + int(it2["size"])]
    if got != main_patched:
        die("verification failed: %s does not read back" % main_name)
    if MARKER not in got.decode("utf-8"):
        die("verification failed: marker missing from %s" % main_name)

    sys.stderr.write(
        "patch-idle-only-sidebar: patched %s (%d -> %d bytes)\n"
        % (main_name, m_size, len(main_patched))
    )


if __name__ == "__main__":
    main()
