#!/usr/bin/env python3
"""Unified Thread Attention sidebar patch for T3 Code (replaces separate
patch-idle-only-sidebar.py + patch-kpi-gate-sidebar.py on main-*.js).

Wires thin React hooks in main-*.js into `window.__t3Attention` (inlined by
inject-attention.py from thread-attention.js):

  1. Unified partition ladder in RU:
       Critical (above Pinned) -> Pinned -> Active (High FIFO, Normal FIFO) ->
       Working (High floated) -> Snoozed / Settled / When clear / After KPI
       + dedicated Background Agents tab (Alt+Shift, Alt+Z..M).
  2. Context menus (single-thread + multi-select):
       High Priority, Critical Priority / Clear Critical, Background Agent,
       Only show when clear, Allow during KPI / Defer until KPI.
  3. Sidebar UI:
       - Background Agents view toggle bar at top (with red pulse when any
         background thread is critical) and Z..M jump labels on slots 1..7.
       - Critical Priority section above Pinned with 1-click Mute (when ringing)
         and per-thread reason + Clear button (restores previous priority).
       - Collapsed "When clear" shelf and "After KPI" shelf (with Check-In
         progress, timed pause menu, and Resume banner).
  4. Navigation bridge for Alt+Z..M, Alt+I, Alt+Shift+I, Alt+A, and desktop
     notification clicks.
  5. Notification suppression guard (allows Critical; silences quiet Background
     agents and KPI-gated threads while KPI is incomplete).

Fails loudly if any anchor is missing or ambiguous.
"""

import hashlib
import json
import re
import struct
import sys

MARKER = "t3code-attention-sidebar"
ASSETS_DIR = ("apps", "server", "dist", "client", "assets")
ID = r"[A-Za-z_$][\w$]*"

# 1. Menu disabled-check allowlist (_R).
ALLOWLIST_RE = re.compile(
    rf"function (?P<fn>{ID})\((?P<arg>{ID})\)\{{"
    r"return!\[(?P<items>`find`,[^\]]+)\]\.includes\((?P=arg)\)\}"
)

# 2. Single-thread context menu builder (yR).
YR_SIG_RE = re.compile(
    rf"function (?P<fn>{ID})\((?P<opts>{ID}),{ID}=[^)]+\)\{{let {ID}=\["
)

# 3. Shelf header component (cU).
SHELF_HEADER_RE = re.compile(
    rf"=\(0,(?P<jsx>{ID})\.jsx\)\((?P<btn>{ID}),\{{"
    r'"data-sidebar-row":' + rf"{ID},"
    rf"onClick:{ID}\.toggle\.onToggle,"
    rf"expanded:{ID}\.toggle\.expanded,"
    rf"tone:{ID},"
    r'"data-testid":' + rf"{ID},"
    rf"accessory:{ID},children:{ID}\.label\}}\)"
)

# 4. Sidebar thread partitioning function (RU, stock v0.1.12).
PARTITION_RE = re.compile(
    rf"(?P<head>function (?P<fn>{ID})\((?P<arg>{ID})\)\{{"
    rf"let\{{threads:{ID},scopedProjectKeys:{ID},delegatedUnderParent:{ID},"
    rf"serverConfigs:{ID},optimisticDrop:(?P<drop>{ID}),"
    rf"workingShelfEnabled:(?P<ws>{ID}),sortActiveBySend:(?P<sbs>{ID})\}}=(?P=arg),)"
    rf"(?P<body>.*?)"
    rf"(?P<obs>{ID})={ID}\.observe\((?P=ws)\?{ID}:null\),"
    rf"(?P<mid>.*?)"
    rf"let (?P<pinSorted>{ID})={ID}\({ID}\),(?P<actSorted>{ID})=(?P=sbs)\?{ID}\({ID}\):(?P=ws)\?{ID}\({ID},(?P=obs)\.returnedAt\):{ID}\({ID}\);"
    rf"return\{{pinnedThreads:(?P<pinExpr>.*?),"
    rf"(?P<dragKeys>draggableThreadKeys:{ID},activeReorderableThreadKeys:{ID},)"
    rf"activeThreads:(?P<actExpr>.*?),"
    rf"workingThreads:(?P<workExpr>{ID}\({ID}\)),"
    rf"snoozedThreads:(?P<snzExpr>{ID}\.toSorted\(.*?\)),"
    rf"settledThreads:(?P<setExpr>{ID}\({ID}\)),"
    rf"visibleThreads:(?P<visVar>{ID}),snoozeNow:(?P<snzNow>{ID})\}}\}}"
)

# 5. TU hook anchors.
TU_SUB_RE = re.compile(
    rf"(?P<h>{ID})=\(0,(?P<react>{ID})\.useSyncExternalStore\)\((?P<store>{ID})\.subscribe,(?P=store)\.getSnapshot\),"
)
TU_CLOCK_RE = re.compile(
    rf"(?P<res>{ID})=(?P<partFn>{ID})\(\{{threads:(?P<thr>{ID}),scopedProjectKeys:{ID},"
    rf"delegatedUnderParent:{ID},serverConfigs:{ID},connectedEnvironmentIds:{ID},"
    rf"optimisticDrop:{ID},workingShelfEnabled:{ID},sortActiveBySend:{ID}!==null,"
    rf"clockKey:`(?P<ck>[^`]+)`\}}\),"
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

# 6. Sidebar destructure + refs + auto-advance.
SIDEBAR_DESTRUCT_RE = re.compile(
    rf"visibleWorkingThreads:(?P<dr>{ID}),orderedThreadKeys:(?P<fr>{ID}),"
    rf"threadByKey:(?P<pr>{ID}),settledThreadKeys:(?P<mr>{ID}),"
    rf"snoozedThreadKeys:(?P<hr>{ID}),sectionByThreadKey:(?P<gr>{ID}),"
)
AUTO_ADVANCE_RE = re.compile(
    rf"(?P<adv>{ID})\((?P<k>{ID}),(?P<opts>{ID})\.coSettlingKeys\)"
)

# 7. Multi-select context menu.
MULTI_MENU_SHOW_RE = re.compile(
    rf"(?P<sel>{ID})={ID}\.filter\({ID}=>{ID}\.current\.has\({ID}\)\);if\((?P=sel)\.length===0\)return;let (?P<cnt>{ID})=(?P=sel)\.length,"
    rf"(?P<mid>.*?)"
    rf"\{{id:`snooze:custom`,label:(?P<trFn>{ID})\(`Custom…`\),separatorBefore:{ID}\.length>0,disabled:!{ID}\({ID},!0\)\}}\]\}}\]:\[\],"
)
MULTI_MENU_HANDLE_RE = re.compile(
    rf"if\((?P<res>{ID})\._tag===`Failure`\|\|(?P=res)\.value===null\)return;"
)
MULTI_MENU_CLEAR_SEL_RE = re.compile(
    rf"if\((?P<res>{ID})\.value===`mark-unread`\)\{{for\(let {ID} of (?P<sel>{ID})\)\{{let (?P<thVar>{ID})=(?P<mapRef>{ID})\.current\.get\({ID}\);(?P=thVar)&&{ID}\({ID}\((?P=thVar)\.environmentId,(?P=thVar)\.id\)\)\}}(?P<clearSel>{ID})\(\);return\}}"
)

# 8. Single-thread context menu.
SINGLE_MENU_CALL_RE = re.compile(
    rf"let (?P<key>{ID})=(?P<keyFn>{ID})\((?P<ref>{ID})\),(?P<sel>{ID})={ID}\.getState\(\);"
    rf"(?P<mid>.*?)"
    rf"isPinned:(?P<pin>{ID}),isSettled:(?P<set>{ID}),"
)
SINGLE_MENU_SWITCH_RE = re.compile(
    rf"case`pin`:(?P<pinFn>{ID})\((?P<ref>{ID})\);return;case`unpin`:(?P<unpinFn>{ID})\((?P=ref)\);return;"
)

# 9. Sidebar <ul> row helper + nav bridge + UL end.
ROW_HELPER_RE = re.compile(
    rf"children:\[\(\(\)=>\{{"
    rf"let (?P<rowFn>{ID})=\((?P<thr>{ID}),(?P<sec>{ID}),(?P<par>{ID})\)=>\{{let (?P<rk>{ID})=(?P<keyFn>{ID})\((?P<refFn>{ID})\((?P=thr)\.environmentId,(?P=thr)\.id\)\),"
    rf"(?P<vr>{ID})=(?P=par)\?{ID}\?`folder-multiline`:`folder`:(?P=sec)===`active`\|\|(?P=sec)===`pinned`\|\|(?P=sec)===`working`\?`card`:`slim`;"
    rf"return\(0,(?P<jsx>{ID})\.jsx\)\((?P<rowComp>{ID}),\{{sortableId:(?P=rk),contextDrag:{ID},"
    rf"sortableDisabled:(?P<sdis>[^,]+),thread:(?P=thr),variant:(?P=vr),"
    rf"navigationParent:(?P=par)\?\?\((?P<navCond>[^?]+)\?`shelf:\$\{{(?P=sec)\}}`:void 0\),"
)
ROW_JUMP_RE = re.compile(
    rf"isRouteThread:(?P<routeKey>{ID})===(?P<rkVar>{ID}),(?P<mid>.*?)jumpLabel:(?P<jumpExpr>[^,]+),(?P<tail>.*?)onThreadActivate:(?P<actFn>{ID}),"
)
UL_END_RE = re.compile(
    rf"return (?P<arr>{ID})\}}\)\(\),"
    rf"(?P<showMore>{ID}&&{ID}>0\?\(0,(?P<jsx>{ID})\.jsx\)\(`li`,\{{className:`list-none`,"
    rf"children:\(0,(?P=jsx)\.jsxs\)\(`button`,\{{type:`button`,\"data-sidebar-row\":`settled:more`,"
    rf"\"data-sidebar-parent\":`shelf:settled`.*?\}}\)\}}\):null)\]\}}\)"
)

# 10. Completion notification / toast / chime handler.
NOTIFY_GUARD_RE = re.compile(
    rf"if\((?P<atom>{ID}\.get\({ID}\.hiddenThreadKeysAtom\)\.has\({ID}\(\{{environmentId:(?P<env>{ID}),threadId:(?P<thr>{ID})\.id\}}\)\))\)return;"
    rf"let\{{notificationMode:{ID},inAppNotificationsEnabled:{ID}\}}={ID}\(\),"
)


def die(msg):
    sys.stderr.write("patch-attention-sidebar: %s\n" % msg)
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
    raw = buf[16 : 16 + str_len]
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
            die("asar has no directory %r" % part)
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
        die("expected 1 asset matching %s*.js, found %d" % (prefix, len(matches)))
    return matches[0]


def match_one(pattern, src, desc):
    matches = list(pattern.finditer(src))
    if len(matches) != 1:
        die("expected 1 match for %s, found %d" % (desc, len(matches)))
    return matches[0]


def sub_one(pattern, repl_fn, src, desc):
    m = match_one(pattern, src, desc)
    return src[: m.start()] + repl_fn(m) + src[m.end() :]


def patch_main(src):
    if MARKER in src:
        die("main bundle is already patched")

    m_shelf = match_one(SHELF_HEADER_RE, src, "shelf header button component")
    shelf_jsx, shelf_btn = m_shelf.group("jsx", "btn")

    m_dest = match_one(SIDEBAR_DESTRUCT_RE, src, "Sidebar TU destructure")
    fr_name, pr_name, mr_name, hr_name, gr_name = m_dest.group("fr", "pr", "mr", "hr", "gr")

    refs_re = re.compile(
        rf"(?P<ordRef>{ID})\.current={re.escape(fr_name)},"
        rf"(?P<mapRef>{ID})\.current={re.escape(pr_name)},"
        rf"{ID}\.current={re.escape(mr_name)},"
        rf"{ID}\.current={re.escape(hr_name)},"
        rf"(?P<secRef>{ID})\.current={re.escape(gr_name)}"
    )
    m_refs = match_one(refs_re, src, "Sidebar ref sync")
    sec_ref = m_refs.group("secRef")
    sidebar_map_ref = m_refs.group("mapRef")

    m_adv = match_one(AUTO_ADVANCE_RE, src, "auto-advance helper")
    adv_fn = m_adv.group("adv")

    # 1. Allow all attention / KPI / idle-only menu items even on read-only/disconnected envs.
    def repl_allowlist(m):
        fn, arg, items = m.group("fn", "arg", "items")
        extra = (
            "`attn:high:on`,`attn:high:off`,`attn:crit:on`,`attn:crit:clear`,"
            "`attn:bg:on`,`attn:bg:off`,`idle-only:on`,`idle-only:off`,"
            "`kpi-gate:allow`,`kpi-gate:defer`"
        )
        return f"function {fn}({arg}){{return![{items},{extra}].includes({arg})}}"

    src = sub_one(ALLOWLIST_RE, repl_allowlist, src, "menu allowlist (_R)")

    # 2. Single-thread context menu (yR): insert priority, background, idle-only, and KPI items before `rename`.
    m_yr = match_one(YR_SIG_RE, src, "single-thread menu signature (yR)")
    yr_opts = m_yr.group("opts")
    rename_anchor = "{id:`rename`,"
    idx_rename = src.find(rename_anchor, m_yr.end())
    if idx_rename < 0 or idx_rename - m_yr.end() > 4000:
        die("could not find rename item inside single-thread menu (yR)")
    menu_inject = (
        f"...(typeof __t3Attention<`u`&&!__t3Attention.isDisabled()?["
        f"{yr_opts}.attnPriority===`high`?"
        "{id:`attn:high:off`,label:`Remove High Priority`,icon:`flame`}:"
        "{id:`attn:high:on`,label:`Mark High Priority`,icon:`flame`},"
        f"{yr_opts}.attnPriority===`critical`?"
        "{id:`attn:crit:clear`,label:`Clear Critical Priority`,icon:`bell-off`}:"
        "{id:`attn:crit:on`,label:`Mark Critical Priority`,icon:`alert-triangle`},"
        f"{yr_opts}.attnBackground?"
        "{id:`attn:bg:off`,label:`Move to Main Threads`,icon:`bot`}:"
        "{id:`attn:bg:on`,label:`Move to Background Agents`,icon:`bot`},"
        f"...(!__t3Attention.isIdleDisabled()?[{yr_opts}.isIdleOnly?"
        "{id:`idle-only:off`,label:`Show normally`,icon:`eye`}:"
        "{id:`idle-only:on`,label:`Only show when clear`,icon:`eye-off`}]:[]),"
        f"...(!__t3Attention.isKpiDisabled()?[{yr_opts}.isKpiGated?"
        "{id:`kpi-gate:allow`,label:`Allow during KPI (Urgent / KPI)`,icon:`flame`}:"
        "{id:`kpi-gate:defer`,label:`Defer until KPI`,icon:`clock`}]:[])"
        "]:[]),"
    )
    src = src[:idx_rename] + menu_inject + src[idx_rename:]

    # 3. Partition RU: delegate unified attention partitioning to window.__t3Attention.partition(...).
    def repl_partition(m):
        ws = m.group("ws")
        obs = m.group("obs")
        pin_expr = m.group("pinExpr")
        drag_keys = m.group("dragKeys")
        act_expr = m.group("actExpr")
        work_expr = m.group("workExpr")
        snz_expr = m.group("snzExpr")
        set_expr = m.group("setExpr")
        vis_var = m.group("visVar")
        snz_now = m.group("snzNow")
        orig = m.group(0)
        ret_idx = orig.index("return{pinnedThreads:")
        bridge_js = (
            f"/* {MARKER} */"
            f"let __t3Base={{pinnedThreads:{pin_expr},activeThreads:{act_expr},"
            f"workingThreads:{work_expr},snoozedThreads:{snz_expr},settledThreads:{set_expr},"
            f"visibleThreads:{vis_var},isWorkingFn:__t=>Boolean({ws}&&{obs}.isWorking(__t))}};"
            "let __t3P=typeof __t3Attention<`u`?__t3Attention.partition(__t3Base):"
            "{...__t3Base,criticalThreads:[],backgroundThreads:[],idleDeferredThreads:[],kpiDeferredThreads:[],hasCriticalBackground:!1};"
            f"return{{criticalThreads:__t3P.criticalThreads,backgroundThreads:__t3P.backgroundThreads,"
            f"hasCriticalBackground:__t3P.hasCriticalBackground,"
            f"pinnedThreads:__t3P.pinnedThreads,{drag_keys}activeThreads:__t3P.activeThreads,"
            f"workingThreads:__t3P.workingThreads,snoozedThreads:__t3P.snoozedThreads,"
            f"settledThreads:__t3P.settledThreads,idleDeferredThreads:__t3P.idleDeferredThreads,"
            f"kpiDeferredThreads:__t3P.kpiDeferredThreads,visibleThreads:{vis_var},snoozeNow:{snz_now}}}}}"
        )
        return orig[:ret_idx] + bridge_js

    src = sub_one(PARTITION_RE, repl_partition, src, "sidebar partition (RU)")

    # 4. Wire __t3Attention subscription, clockKey, shelves, searchableThreads, threadByKey, sectionByThreadKey in TU.
    def repl_tu_sub(m):
        react = m.group("react")
        return (
            m.group(0)
            + f"__t3AttnVer=(0,{react}.useSyncExternalStore)("
            + "typeof __t3Attention<`u`?__t3Attention.subscribe:()=>()=>{},"
            + "typeof __t3Attention<`u`?__t3Attention.getSnapshot:()=>0),"
        )

    src = sub_one(TU_SUB_RE, repl_tu_sub, src, "TU external store subscription")

    def repl_tu_clock(m):
        res, ck = m.group("res", "ck")
        orig = m.group(0)
        orig = orig.replace(f"clockKey:`{ck}`", f"clockKey:`{ck}:${{__t3AttnVer}}`", 1)
        return (
            orig
            + f"__t3Crit={res}.criticalThreads??[],"
            + f"__t3Bg={res}.backgroundThreads??[],"
            + f"__t3HasCritBg=Boolean({res}.hasCriticalBackground),"
            + f"__t3IdleDef={res}.idleDeferredThreads??[],"
            + f"__t3KpiDef={res}.kpiDeferredThreads??[],"
        )

    src = sub_one(TU_CLOCK_RE, repl_tu_clock, src, "TU clockKey and attention buckets")

    def repl_tu_vis(m):
        wU, p = m.group("wU", "p")
        return (
            m.group(0)
            + "__t3IdleExp=typeof __t3Attention<`u`&&__t3Attention.getIdleExpanded(),"
            + f"__t3VisIdle=__t3IdleExp?__t3IdleDef:{wU}(__t3IdleDef,{p}),"
            + "__t3KpiExp=typeof __t3Attention<`u`&&__t3Attention.getExpanded(),"
            + f"__t3VisKpi=__t3KpiExp?__t3KpiDef:{wU}(__t3KpiDef,{p}),"
        )

    src = sub_one(TU_VIS_RE, repl_tu_vis, src, "TU visible deferred shelves")

    def repl_tu_w(m):
        re_map, xU, j_var, u_var = m.group("re", "xU", "j", "U")
        orig = m.group(0)
        orig = orig.replace(f"[...{j_var},", f"[...__t3Crit,...{j_var},", 1)
        orig = orig.replace(f",...{u_var}],", f",...{u_var},...__t3VisIdle,...__t3VisKpi],", 1)
        return (
            orig
            + f"for(let __ct of __t3Crit){re_map}.set({xU}(__ct),`critical`);"
            + f"for(let __bt of __t3Bg)if(!{re_map}.has({xU}(__bt))){re_map}.set({xU}(__bt),`background`);"
            + f"for(let __it of __t3IdleDef){re_map}.set({xU}(__it),`deferred`);"
            + f"for(let __kt of __t3KpiDef){re_map}.set({xU}(__kt),`kpi-deferred`);"
        )

    src = sub_one(TU_W_RE, repl_tu_w, src, "TU ordered list and section map")

    def repl_tu_ret(m):
        j_var, F_var, W_var, kU = m.group("j", "F", "W", "kU")
        orig = m.group(0)
        orig = orig.replace(
            f"searchableThreads:[...{j_var},",
            f"searchableThreads:[...__t3Crit,...__t3Bg,...{j_var},",
            1,
        )
        orig = orig.replace(
            f",...{F_var}],",
            f",...{F_var},...__t3IdleDef,...__t3KpiDef],",
            1,
        )
        orig = orig.replace(
            f"threadByKey:new Map({W_var}.map({kU})),",
            f"threadByKey:new Map([...{W_var},...__t3Bg,...__t3IdleDef,...__t3KpiDef].map({kU})),"
            "criticalThreads:__t3Crit,backgroundThreads:__t3Bg,hasCriticalBackground:__t3HasCritBg,"
            "idleDeferredThreads:__t3IdleDef,visibleIdleDeferredThreads:__t3VisIdle,"
            "idleShelfExpanded:__t3IdleExp,toggleIdleShelf:()=>typeof __t3Attention<`u`&&__t3Attention.toggleIdleExpanded(),"
            "kpiDeferredThreads:__t3KpiDef,visibleKpiDeferredThreads:__t3VisKpi,"
            "kpiShelfExpanded:__t3KpiExp,toggleKpiShelf:()=>typeof __t3Attention<`u`&&__t3Attention.toggleExpanded(),",
            1,
        )
        return orig

    src = sub_one(TU_RET_RE, repl_tu_ret, src, "TU return object")

    # 5. Destructure unified attention state in Sidebar.
    def repl_sidebar_destruct(m):
        return (
            "criticalThreads:__t3Crit,backgroundThreads:__t3Bg,hasCriticalBackground:__t3HasCritBg,"
            "idleDeferredThreads:__t3IdleDef,visibleIdleDeferredThreads:__t3VisIdle,"
            "idleShelfExpanded:__t3IdleExp,toggleIdleShelf:__t3ToggleIdle,"
            "kpiDeferredThreads:__t3KpiDef,visibleKpiDeferredThreads:__t3VisKpi,"
            "kpiShelfExpanded:__t3KpiExp,toggleKpiShelf:__t3ToggleKpi,"
            + m.group(0)
        )

    src = sub_one(SIDEBAR_DESTRUCT_RE, repl_sidebar_destruct, src, "Sidebar TU destructure")

    # 6. Multi-select context menu items + handlers.
    m_multi_clear = match_one(MULTI_MENU_CLEAR_SEL_RE, src, "multi-select clear selection")
    multi_sel_var = m_multi_clear.group("sel")
    multi_map_ref = m_multi_clear.group("mapRef")
    multi_clear_fn = m_multi_clear.group("clearSel")

    def repl_multi_show(m):
        sel, cnt = m.group("sel", "cnt")
        return (
            m.group(0)
            + f"...(typeof __t3Attention<`u`&&!__t3Attention.isDisabled()?["
            + f"{sel}.every(__k=>{{let __t={multi_map_ref}.current.get(__k);return __t&&__t3Attention.isHigh(__t.id)}})?"
            + f"{{id:`attn:high:off`,label:`Remove High Priority (${{{cnt}}})`,icon:`flame`}}:"
            + f"{{id:`attn:high:on`,label:`Mark High Priority (${{{cnt}}})`,icon:`flame`}},"
            + f"{sel}.every(__k=>{{let __t={multi_map_ref}.current.get(__k);return __t&&__t3Attention.isBackground(__t.id)}})?"
            + f"{{id:`attn:bg:off`,label:`Move to Main Threads (${{{cnt}}})`,icon:`bot`}}:"
            + f"{{id:`attn:bg:on`,label:`Move to Background Agents (${{{cnt}}})`,icon:`bot`}},"
            + f"...(!__t3Attention.isIdleDisabled()?[{sel}.every(__k=>{{let __t={multi_map_ref}.current.get(__k);return __t&&__t3Attention.isIdleOnly(__t.id)}})?"
            + f"{{id:`idle-only:off`,label:`Show normally (${{{cnt}}})`,icon:`eye`}}:"
            + f"{{id:`idle-only:on`,label:`Only show when clear (${{{cnt}}})`,icon:`eye-off`}}]:[]),"
            + f"...(!__t3Attention.isKpiDisabled()?[{sel}.every(__k=>{{let __t={multi_map_ref}.current.get(__k);return __t&&__t3Attention.isThreadGated(__t.id)}})?"
            + f"{{id:`kpi-gate:allow`,label:`Allow during KPI (${{{cnt}}})`,icon:`flame`}}:"
            + f"{{id:`kpi-gate:defer`,label:`Defer until KPI (${{{cnt}}})`,icon:`clock`}}]:[])"
            + "]:[]),"
        )

    src = sub_one(MULTI_MENU_SHOW_RE, repl_multi_show, src, "multi-select menu items")

    def repl_multi_handle(m):
        res = m.group("res")
        handler = (
            f"if({res}.value===`attn:high:on`||{res}.value===`attn:high:off`){{"
            f"for(let __k of {multi_sel_var}){{let __t={multi_map_ref}.current.get(__k);__t&&__t3Attention.setPriority(__t.id,{res}.value===`attn:high:on`?`high`:`normal`,{{source:`manual`}})}}"
            f"{multi_clear_fn}();return}}"
            f"if({res}.value===`attn:bg:on`||{res}.value===`attn:bg:off`){{"
            f"for(let __k of {multi_sel_var}){{let __t={multi_map_ref}.current.get(__k);__t&&__t3Attention.setPriority(__t.id,void 0,{{background:{res}.value===`attn:bg:on`,source:`manual`}})}}"
            f"{multi_clear_fn}();return}}"
            f"if({res}.value===`idle-only:on`||{res}.value===`idle-only:off`){{"
            f"let __ids={multi_sel_var}.map(__k=>{multi_map_ref}.current.get(__k)?.id).filter(Boolean);"
            f"__t3Attention.setIdleOnly(__ids,{res}.value===`idle-only:on`);{multi_clear_fn}();return}}"
            f"if({res}.value===`kpi-gate:allow`||{res}.value===`kpi-gate:defer`){{"
            f"let __ids={multi_sel_var}.map(__k=>{multi_map_ref}.current.get(__k)?.id).filter(Boolean);"
            f"__t3Attention.override(__ids,{res}.value===`kpi-gate:allow`?`allow_urgent_fire`:`gate_defer`);"
            f"{multi_clear_fn}();return}}"
        )
        return m.group(0) + handler

    src = sub_one(MULTI_MENU_HANDLE_RE, repl_multi_handle, src, "multi-select menu handler")

    # 7. Single-thread context menu: pass attention state props and handle all new actions.
    m_single = match_one(SINGLE_MENU_CALL_RE, src, "single-thread menu call")
    single_key_var = m_single.group("key")
    single_ref_var = m_single.group("ref")

    def repl_single_call(m):
        ref, pin, settled = m.group("ref", "pin", "set")
        return m.group(0)[: -len(f"isPinned:{pin},isSettled:{settled},")] + (
            f"isPinned:{pin},isSettled:{settled},"
            f"attnPriority:typeof __t3Attention<`u`?__t3Attention.getPriority({ref}.threadId):`normal`,"
            f"attnBackground:typeof __t3Attention<`u`&&__t3Attention.isBackground({ref}.threadId),"
            f"isIdleOnly:typeof __t3Attention<`u`&&__t3Attention.isIdleOnly({ref}.threadId),"
            f"isKpiGated:typeof __t3Attention<`u`&&__t3Attention.isThreadGated({ref}.threadId),"
        )

    src = sub_one(SINGLE_MENU_CALL_RE, repl_single_call, src, "single-thread menu props")

    def repl_single_switch(m):
        ref = m.group("ref")
        if ref != single_ref_var:
            die("single-thread switch ref var mismatch (%s vs %s)" % (ref, single_ref_var))
        return (
            m.group(0)
            + f"case`attn:high:on`:__t3Attention.setPriority({ref}.threadId,`high`,{{source:`manual`}});return;"
            + f"case`attn:high:off`:__t3Attention.setPriority({ref}.threadId,`normal`,{{source:`manual`}});return;"
            + f"case`attn:crit:on`:__t3Attention.setPriority({ref}.threadId,`critical`,{{source:`manual`,reason:`Marked critical`,silent:!0}});return;"
            + f"case`attn:crit:clear`:__t3Attention.clearCritical({ref}.threadId);return;"
            + f"case`attn:bg:on`:__t3Attention.setPriority({ref}.threadId,void 0,{{background:!0,source:`manual`}});return;"
            + f"case`attn:bg:off`:__t3Attention.setPriority({ref}.threadId,void 0,{{background:!1,source:`manual`}});return;"
            + f"case`idle-only:off`:__t3Attention.setIdleOnly([{ref}.threadId],!1);return;"
            + "case`idle-only:on`:{"
            + f"let __wasAct={sec_ref}.current.get({single_key_var})===`active`;"
            + f"__t3Attention.setIdleOnly([{ref}.threadId],!0);"
            + f"if(__wasAct){{{adv_fn}({single_key_var},new Set([{single_key_var}]))?.()}}"
            + "return}"
            + f"case`kpi-gate:allow`:__t3Attention.override([{ref}.threadId],`allow_urgent_fire`);return;"
            + "case`kpi-gate:defer`:{"
            + f"let __wasAct={sec_ref}.current.get({single_key_var})===`active`;"
            + f"__t3Attention.override([{ref}.threadId],`gate_defer`);"
            + f"if(__wasAct&&!__t3Attention.isUnlocked()){{{adv_fn}({single_key_var},new Set([{single_key_var}]))?.()}}"
            + "return}"
        )

    src = sub_one(SINGLE_MENU_SWITCH_RE, repl_single_switch, src, "single-thread menu switch")

    # 8. Sidebar row helper + optional jump label override + nav bridge + Background/Critical/When-clear/After-KPI sections.
    m_row = match_one(ROW_HELPER_RE, src, "sidebar row helper")
    row_fn = m_row.group("rowFn")
    ref_fn = m_row.group("refFn")

    # Locate jumpLabel + onThreadActivate + isRouteThread right after ROW_HELPER_RE (optional for minimal test fixtures).
    row_tail_slice = src[m_row.end() : m_row.end() + 1800]
    m_jump = ROW_JUMP_RE.search(row_tail_slice)
    if m_jump:
        route_key_var = m_jump.group("routeKey")
        act_fn = m_jump.group("actFn")
        old_jl = f"jumpLabel:{m_jump.group('jumpExpr')},"
        new_jl = f"jumpLabel:__t3Jl??({m_jump.group('jumpExpr')}),"
        abs_start = m_row.end() + m_jump.start()
        abs_end = m_row.end() + m_jump.end()
        src = src[:abs_start] + m_jump.group(0).replace(old_jl, new_jl, 1) + src[abs_end:]
        nav_bind_js = (
            f"if(typeof __t3Attention<`u`)__t3Attention.bindNavigation({{"
            f"getActiveThreadId:()=>{{let __k={route_key_var};if(!__k)return``;let __i=__k.lastIndexOf(`:`);return __i>=0?__k.slice(__i+1):__k}},"
            f"navigateToThread:__t=>__t&&{act_fn}({ref_fn}(__t.environmentId,__t.id)),"
            f"navigateToThreadId:__id=>{{for(let __t of {sidebar_map_ref}.current.values())if(__t&&__t.id===__id){{{act_fn}({ref_fn}(__t.environmentId,__t.id));return}}}}"
            "});"
        )
    else:
        nav_bind_js = ""

    def repl_row_helper(m):
        thr, sec, par, sdis, nav_cond = m.group("thr", "sec", "par", "sdis", "navCond")
        orig = m.group(0)
        orig = orig.replace("children:[(()=>{", "children:[...(()=>{", 1)
        orig = orig.replace(
            f"({thr},{sec},{par})=>{{",
            f"({thr},{sec},{par},__t3Jl=null)=>{{",
            1,
        )
        orig = orig.replace(
            f"sortableDisabled:{sdis},",
            f"sortableDisabled:{sec}===`critical`||{sec}===`background`||{sec}===`deferred`||{sec}===`kpi-deferred`||{sdis},",
            1,
        )
        orig = orig.replace(
            f"({nav_cond}?`shelf:${{{sec}}}`:void 0)",
            f"({nav_cond}||{sec}===`deferred`||{sec}===`kpi-deferred`?`shelf:${{{sec}}}`:void 0)",
            1,
        )
        orig = orig.replace(
            f"{sec}===`active`||{sec}===`pinned`||{sec}===`working`?`card`:`slim`",
            f"{sec}===`active`||{sec}===`pinned`||{sec}===`working`||{sec}===`critical`||{sec}===`background`?`card`:`slim`",
            1,
        )
        return orig

    src = sub_one(ROW_HELPER_RE, repl_row_helper, src, "sidebar row helper")

    def make_sections_js(jsx, arr, show_more):
        return (
            nav_bind_js
            + "let __t3On=typeof __t3Attention<`u`&&!__t3Attention.isDisabled();"
            + "let __t3BgView=__t3On&&__t3Attention.getSidebarView()===`background-agents`;"
            # Background Agents header bar (always visible when there are background agents or in bg view)
            + "let __t3BgBar=__t3On&&(__t3Bg.length>0||__t3BgView)?(0," + jsx + ".jsx)(`li`,{"
            + '"data-thread-selection-safe":!0,"data-testid":`sidebar-bg-agents-bar`,'
            + "className:`list-none relative mx-0.5 mb-1`,"
            + "children:(0," + jsx + ".jsxs)(`button`,{type:`button`,"
            + "className:`flex h-7 w-full items-center justify-between gap-2 rounded-md border border-sidebar-border/70 px-2 text-xs font-medium transition-colors hover:bg-sidebar-row-hover cursor-pointer `+(__t3BgView?`bg-sidebar-row-active text-sidebar-foreground`:`text-sidebar-muted-foreground`),"
            + "title:`Toggle Background Agents (Alt+Shift)`,"
            + "onClick:e=>{e.stopPropagation();__t3Attention.toggleSidebarView()},"
            + "children:["
            + "(0," + jsx + ".jsxs)(`span`,{className:`inline-flex items-center gap-1.5 truncate`,children:["
            + "__t3HasCritBg?(0," + jsx + ".jsx)(`span`,{className:`inline-block size-2 rounded-full bg-red-500 animate-pulse`,title:`Critical background agent`}):null,"
            + "(0," + jsx + ".jsx)(`span`,{children:__t3BgView?`← Back to Threads`:`Background Agents`})]}),"
            + "(0," + jsx + ".jsxs)(`span`,{className:`inline-flex items-center gap-1.5 text-[10px] opacity-75 tabular-nums`,children:["
            + "(0," + jsx + ".jsx)(`span`,{children:__t3BgView?`Alt+Z..M`:`Alt+Shift`}),"
            + "(0," + jsx + ".jsx)(`span`,{className:`rounded bg-sidebar-border/60 px-1.5 py-0.5 font-semibold`,children:__t3Bg.length})]})]})},`sidebar-bg-agents-bar`):null;"
            # When viewing Background Agents tab, render ONLY the bar + background agent rows with Z..M jump hints
            + "if(__t3BgView){"
            + "let __t3BgRows=__t3Bg.length>0?__t3Bg.map((__bt,__bi)=>" + row_fn + "(__bt,`background`,void 0,__bi<__t3Attention.JUMP_SLOTS.length?__t3Attention.JUMP_SLOTS[__bi].label:null)):"
            + "[(0," + jsx + ".jsx)(`li`,{className:`list-none px-3 py-6 text-center text-xs text-sidebar-muted-foreground`,children:`No background agents yet. Right-click a thread or press Alt+A.`},`bg-agents-empty`)];"
            + "return[__t3BgBar,...__t3BgRows]}"
            # Critical Priority section above Pinned (main view)
            + "let __t3CritBlock=__t3On&&__t3Crit.length>0?["
            + "(0," + jsx + ".jsx)(`li`,{"
            + '"data-thread-selection-safe":!0,"data-testid":`sidebar-critical-header`,'
            + "className:`list-none relative mx-0.5 mt-0.5 mb-0.5 flex h-7 items-center justify-between gap-2 rounded-md border border-red-500/40 bg-red-500/15 px-2 text-[11px] font-semibold uppercase tracking-wide text-red-400`,"
            + "children:["
            + "(0," + jsx + ".jsx)(`span`,{children:`Critical Priority · `+__t3Crit.length}),"
            + "__t3Attention.hasAnyRinging()?(0," + jsx + ".jsx)(`button`,{type:`button`,\"data-testid\":`sidebar-critical-mute-btn`,className:`rounded border border-red-400/50 bg-red-500/20 px-1.5 py-0.5 text-[10px] font-semibold normal-case text-red-200 hover:bg-red-500/35 cursor-pointer`,onClick:e=>{e.stopPropagation();__t3Attention.silenceCritical()},children:`Mute`}):null"
            + "]},`critical-priority-header`),"
            + "...__t3Crit.flatMap(__ct=>{"
            + "let __cr=__t3Attention.getCriticalReason(__ct.id);"
            + "let __ring=__t3Attention.isRinging(__ct.id);"
            + "return[" + row_fn + "(__ct,`critical`),"
            + "(0," + jsx + ".jsx)(`li`,{"
            + '"data-thread-selection-safe":!0,'
            + "className:`list-none mx-1 mb-1 flex items-center justify-between gap-2 rounded-b-md bg-red-500/10 px-2 py-1 text-[11px] text-red-300/90`,"
            + "children:["
            + "(0," + jsx + ".jsx)(`span`,{className:`truncate`,title:__cr||`Critical alert`,children:__cr||`Critical alert`}),"
            + "(0," + jsx + ".jsxs)(`span`,{className:`inline-flex shrink-0 items-center gap-1.5`,children:["
            + "__ring?(0," + jsx + ".jsx)(`button`,{type:`button`,className:`text-[10px] underline decoration-dotted opacity-85 hover:opacity-100 cursor-pointer`,onClick:e=>{e.stopPropagation();__t3Attention.silenceCritical(__ct.id)},children:`Mute`}):null,"
            + "(0," + jsx + ".jsx)(`button`,{type:`button`,\"data-testid\":`sidebar-critical-clear-btn`,className:`text-[10px] underline decoration-dotted opacity-85 hover:opacity-100 cursor-pointer`,onClick:e=>{e.stopPropagation();__t3Attention.clearCritical(__ct.id)},children:`Clear`})"
            + "]})]},`critical-meta:`+__ct.id)]})]:null;"
            # Bottom "When clear" shelf (idle-only)
            + "let __t3d=__t3IdleDef.length>0?["
            + "(0," + jsx + ".jsx)(`li`,{"
            + '"data-thread-selection-safe":!0,"data-testid":`sidebar-deferred-header`,'
            + "className:`list-none relative mx-0.5 h-8`,"
            + "children:(0," + jsx + ".jsx)(" + shelf_btn + ",{"
            + '"data-sidebar-row":`shelf:deferred`,onClick:__t3ToggleIdle,expanded:__t3IdleExp,'
            + 'tone:`muted`,"data-testid":`sidebar-deferred-shelf-toggle`,'
            + "accessory:(0," + jsx + ".jsx)(`span`,{className:`font-normal tabular-nums`,children:__t3IdleDef.length}),"
            + "children:`When clear`"
            + "})},`deferred-shelf-header`),"
            + "...__t3VisIdle.map(__it=>" + row_fn + "(__it,`deferred`))]:null;"
            # Bottom "After KPI" shelf + override banner
            + "let __t3k=__t3KpiDef.length>0?["
            + "(0," + jsx + ".jsx)(`li`,{"
            + '"data-thread-selection-safe":!0,"data-testid":`sidebar-kpi-deferred-header`,'
            + "className:`list-none relative mx-0.5 h-8`,"
            + "children:(0," + jsx + ".jsx)(" + shelf_btn + ",{"
            + '"data-sidebar-row":`shelf:kpi-deferred`,onClick:__t3ToggleKpi,'
            + "onContextMenu:e=>{e.preventDefault();e.stopPropagation();__t3Attention.openMenu(e)},"
            + "expanded:__t3KpiExp,tone:`muted`,\"data-testid\":`sidebar-kpi-deferred-shelf-toggle`,"
            + "accessory:(0," + jsx + ".jsxs)(`span`,{className:`inline-flex items-center gap-1.5 font-normal tabular-nums`,children:["
            + "__t3Attention.progressLabel()?(0," + jsx + ".jsx)(`span`,{className:`text-[10px] opacity-70 hover:opacity-100 underline decoration-dotted cursor-pointer`,title:`Open XiaServer Check-In`,onClick:e=>{e.stopPropagation();window.open(__t3Attention.getCheckinUrl(),`_blank`,`noopener`)},children:__t3Attention.progressLabel()}):null,"
            + "(0," + jsx + ".jsx)(`span`,{role:`button`,tabIndex:0,\"data-testid\":`sidebar-kpi-override-btn`,className:`text-[10px] opacity-65 hover:opacity-100 px-1 rounded hover:bg-accent cursor-pointer`,title:`Disable After KPI temporarily`,onClick:e=>{e.stopPropagation();__t3Attention.openMenu(e)},onKeyDown:e=>{if(e.key===`Enter`||e.key===` `){e.preventDefault();e.stopPropagation();__t3Attention.openMenu(e)}},children:`Off`}),"
            + "(0," + jsx + ".jsx)(`span`,{children:__t3KpiDef.length})]}),"
            + "children:`After KPI`"
            + "})},`kpi-deferred-shelf-header`),"
            + "...__t3VisKpi.map(__kt=>" + row_fn + "(__kt,`kpi-deferred`))]:"
            + "(__t3On&&__t3Attention.hasManualOverride()?["
            + "(0," + jsx + ".jsx)(`li`,{"
            + '"data-thread-selection-safe":!0,"data-testid":`sidebar-kpi-override-banner`,'
            + "className:`list-none relative mx-0.5 h-8`,"
            + "children:(0," + jsx + ".jsxs)(`div`,{"
            + "className:`flex h-8 w-full items-center justify-between gap-2 rounded-md px-2 text-xs text-muted-foreground`,"
            + "onContextMenu:e=>{e.preventDefault();e.stopPropagation();__t3Attention.openMenu(e)},"
            + "children:["
            + "(0," + jsx + ".jsx)(`button`,{type:`button`,className:`truncate text-left opacity-75 hover:opacity-100 cursor-pointer`,title:__t3Attention.overrideTooltip(),onClick:e=>{e.stopPropagation();__t3Attention.openMenu(e)},children:`After KPI off · `+__t3Attention.overrideLabel()}),"
            + "(0," + jsx + ".jsx)(`button`,{type:`button`,\"data-testid\":`sidebar-kpi-resume-btn`,className:`shrink-0 text-[10px] opacity-75 hover:opacity-100 underline decoration-dotted cursor-pointer`,title:`Re-enable After KPI gate now`,onClick:e=>{e.stopPropagation();void __t3Attention.lock()},children:`Resume`})"
            + "]})},`kpi-deferred-override-banner`)]:null);"
            + f"return[__t3BgBar,__t3CritBlock,{arr},({show_more}),__t3d,__t3k]}})()]}})"
        )

    def repl_ul_end(m):
        arr, show_more, jsx = m.group("arr", "showMore", "jsx")
        if jsx != shelf_jsx:
            die("JSX runtime mismatch (%s vs %s)" % (jsx, shelf_jsx))
        return make_sections_js(jsx, arr, show_more)

    src = sub_one(UL_END_RE, repl_ul_end, src, "sidebar ul attention sections")

    # 9. Suppress completion chime, in-app toast, and OS desktop notification via unified guard.
    def repl_notify(m):
        atom, thr = m.group("atom", "thr")
        return m.group(0).replace(
            f"if({atom})return;",
            f"if({atom}||(typeof __t3Attention<`u`&&__t3Attention.shouldSuppressNotification({thr}.id)))return;",
            1,
        )

    src = sub_one(NOTIFY_GUARD_RE, repl_notify, src, "notification/toast/chime guard")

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
        blocks.append(hashlib.sha256(data[off : off + block_size]).hexdigest())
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
        die("usage: patch-attention-sidebar.py <app.asar>")
    asar_path = sys.argv[1]

    with open(asar_path, "rb") as fh:
        buf = fh.read()

    header, _, payload_start = read_header(buf)
    files = assets_dir(header)
    main_name, main_item = find_asset(files, "main-")

    payload = buf[payload_start:]
    m_off, m_size = int(main_item["offset"]), int(main_item["size"])
    main_src = payload[m_off : m_off + m_size].decode("utf-8")
    main_patched = patch_main(main_src).encode("utf-8")

    payload = payload_patch(payload, main_item, main_patched)
    out = write_header(header) + payload
    with open(asar_path, "wb") as fh:
        fh.write(out)

    header2, _, start2 = read_header(out)
    it2 = assets_dir(header2)[main_name]
    at = start2 + int(it2["offset"])
    got = out[at : at + int(it2["size"])]
    if got != main_patched or MARKER not in got.decode("utf-8"):
        die("verification failed for %s" % main_name)

    sys.stderr.write(
        "patch-attention-sidebar: patched %s (%d -> %d bytes)\n"
        % (main_name, m_size, len(main_patched))
    )


if __name__ == "__main__":
    main()
