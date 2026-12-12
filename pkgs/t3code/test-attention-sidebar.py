#!/usr/bin/env python3
"""Unit tests for inject-attention.py, thread-attention.js, and patch-attention-sidebar.py."""

import runpy
import shutil
import subprocess
import sys
from pathlib import Path

FIXTURE_STOCK = (
    "function allowFn(e){return![`find`,`new-thread-on-branch`,`project-settings`,`mark-unread`,"
    "`share-guest`,`copy`,`copy-path`,`copy-branch`,`copy-thread`,`copy-thread-id`].includes(e)}"
    "function menuFn(e,t=x=>x){let n=[...e.supports.snooze?[e.isSnoozed?"
    "{id:`unsnooze`,label:t(J(`Wake thread`)),icon:`clock`}:"
    "{id:`snooze`,label:t(J(`Snooze`)),icon:`clock`,children:["
    "{id:`snooze:custom`,label:t(J(`Custom…`)),separatorBefore:e.snoozePresets.length>0}]}]:[],"
    "{id:`rename`,label:`Rename`}];return n}"
    "function shelfHdr(e){let x=(0,$.jsx)(btnComp,{\"data-sidebar-row\":rowId,"
    "onClick:e.toggle.onToggle,expanded:e.toggle.expanded,tone:tn,\"data-testid\":tid,"
    "accessory:acc,children:e.label});return x}"
    "function RU(e){let{threads:t,scopedProjectKeys:n,delegatedUnderParent:r,serverConfigs:i,"
    "optimisticDrop:a,workingShelfEnabled:o,sortActiveBySend:s}=e,c=new Date().toISOString(),"
    "l=ed(t,n,r),u=yU.observe(o?t:null),d=[],f=[],p=[],m=(e,t=!1)=>o&&(t?rd(e):u.isWorking(e))?p:f,"
    "h=[],g=[],{draggableThreadKeys:_,activeReorderableThreadKeys:v}=keys(t);"
    "for(let e of l){let z=e.snoozed?`snoozed`:e.settledOverride===`settled`?`settled`:e.pinnedAt!=null?`pinned`:`active`;"
    "(z===`snoozed`?h:z===`settled`?g:z===`pinned`?d:m(e)).push(e)}"
    "let y=sortPin(d),b=s?sortSend(f):o?sortRet(f,u.returnedAt):sortAct(f);"
    "return{pinnedThreads:a?.section!==`pinned`||a.order===null?y:od({items:y,preferredIds:a.order,getId:e=>_r(xr(e.environmentId,e.id))}),"
    "draggableThreadKeys:_,activeReorderableThreadKeys:v,"
    "activeThreads:a?.section!==`active`||a.order===null?b:od({items:b,preferredIds:a.order,getId:e=>_r(xr(e.environmentId,e.id))}),"
    "workingThreads:sortSend(p),snoozedThreads:h.toSorted((e,t)=>0),settledThreads:sortSet(g),visibleThreads:l,snoozeNow:c}}"
    "function hookFn(){let h=(0,R.useSyncExternalStore)(st.subscribe,st.getSnapshot),"
    "A=RU({threads:tr,scopedProjectKeys:sk,delegatedUnderParent:dp,serverConfigs:sc,connectedEnvironmentIds:ce,"
    "optimisticDrop:od2,workingShelfEnabled:ws,sortActiveBySend:sb!==null,clockKey:`${g}:${u}:${h}`}),"
    "{pinnedThreads:j,activeThreads:M,workingThreads:N,snoozedThreads:P,settledThreads:F}=A,"
    "U=v?H:wU(H,p),ee=b?P:wU(P,p),te=S?N:wU(N,l),"
    "W=[...j,...ne===null?M:ne.flatMap(PU),...te,...ee,...U],"
    "re=new Map;for(let[e,t]of[[j,`pinned`],[M,`active`],[N,`working`],[P,`snoozed`],[F,`settled`]])"
    "for(let n of e)re.set(xU(n),t);"
    "return{searchableThreads:[...j,...M,...N,...P,...F],visibleWorkingThreads:te,"
    "orderedThreadKeys:W.map(xU),threadByKey:new Map(W.map(kU)),}}"
    "function Sidebar(){let{visibleWorkingThreads:dr,orderedThreadKeys:fr,threadByKey:pr,"
    "settledThreadKeys:mr,snoozedThreadKeys:hr,sectionByThreadKey:gr,}=hookFn();"
    "Rr.current=fr,Pr.current=pr,Mr.current=mr,Hr.current=hr,Zi.current=gr;"
    "function adv(k,opts){return gi(k,opts.coSettlingKeys)}"
    "async function multi(){let c=s.filter(e=>mapR.current.has(e));if(c.length===0)return;let l=c.length,"
    "v=await P(()=>n.contextMenu.show([...d?[{id:`snooze`,children:["
    "{id:`snooze:custom`,label:tr(`Custom…`),separatorBefore:_.length>0,disabled:!JU(c,!0)}]}]:[],"
    "...u?[{...u,disabled:!1}]:[]]));"
    "if(v._tag===`Failure`||v.value===null)return;"
    "let y=v.value===`unpin`?1:0;"
    "if(v.value===`mark-unread`){for(let e of c){let t=mapR.current.get(e);t&&mark(mk(t.environmentId,t.id))}clr();return}}"
    "async function single(e){let o=_r(e),c=store.getState();let b=menuFn({isPinned:_,isSettled:m,});"
    "switch(b){case`pin`:na(e);return;case`unpin`:ia(e);return;}}}"
    "let ul=jsx(`ul`,{children:[(()=>{let row=(t,s,p)=>{let rk=_r(xr(t.environmentId,t.id)),"
    "vr=p?ml?`folder-multiline`:`folder`:s===`active`||s===`pinned`||s===`working`?`card`:`slim`;"
    "return(0,$.jsx)(Row,{sortableId:rk,contextDrag:cd,sortableDisabled:sd,thread:t,variant:vr,"
    "navigationParent:p??(s===`working`||s===`snoozed`||s===`settled`?`shelf:${s}`:void 0),"
    "isRouteThread:Mt===rk,readOpensPullRequestsInRightPanel:!1,jumpLabel:io?Xr.get(rk)??null:null,"
    "onThreadClick:mi,onThreadActivate:Qr,})};"
    "let n=[];return n})(),"
    "er&&Qn>0?(0,$.jsx)(`li`,{className:`list-none`,children:(0,$.jsxs)(`button`,{type:`button`,"
    "\"data-sidebar-row\":`settled:more`,\"data-sidebar-parent\":`shelf:settled`,children:`More`})}):null]});"
    "let notify=(n,r,s)=>{let{thread:l,status:u}=r;if(e.get(Fc.hiddenThreadKeysAtom).has(hs({environmentId:n,threadId:l.id})))return;"
    "let{notificationMode:d,inAppNotificationsEnabled:f}=rs(),p=c();return [d,f,p]};"
)


def main() -> int:
    patch_script = Path(sys.argv[1])
    inject_script = Path(sys.argv[2])
    js_path = Path(sys.argv[3])

    patch_mod = runpy.run_path(str(patch_script))
    inject_mod = runpy.run_path(str(inject_script))
    js_src = js_path.read_text(encoding="utf-8")

    # 1. HTML injection test + double-inject refusal.
    sample_html = '<!doctype html><html><head><script type="module" src="/assets/main.js"></script></head></html>'
    patched_html = inject_mod["patch_html"](sample_html, js_src)
    assert 'id="t3code-thread-attention"' in patched_html
    assert "window.__t3Attention = api;" in patched_html
    failed_html = False
    try:
        inject_mod["patch_html"](patched_html, js_src)
    except SystemExit:
        failed_html = True
    assert failed_html, "inject-attention must refuse double injection"

    # 2. Sidebar patching test + double-patch refusal.
    out_stock = patch_mod["patch_main"](FIXTURE_STOCK)
    assert patch_mod["MARKER"] in out_stock
    assert "sidebar-bg-agents-bar" in out_stock
    assert "sidebar-critical-header" in out_stock
    assert "sidebar-critical-clear-btn" in out_stock
    assert "sidebar-deferred-header" in out_stock
    assert "sidebar-kpi-deferred-header" in out_stock
    assert "sidebar-kpi-override-banner" in out_stock
    assert "__t3Attention.shouldSuppressNotification(l.id)" in out_stock
    assert "__t3Attention.bindNavigation(" in out_stock
    assert "`attn:high:on`" in out_stock
    assert "`attn:crit:on`" in out_stock
    assert "`attn:bg:on`" in out_stock

    failed_main = False
    try:
        patch_mod["patch_main"](out_stock)
    except SystemExit:
        failed_main = True
    assert failed_main, "patch-attention-sidebar must refuse double patching"

    # 3. Node syntax + runtime precedence verification.
    node_bin = shutil.which("node")
    if node_bin:
        js_check = (
            "const assert = require('assert');\n"
            + "new Function(" + repr(out_stock) + ");\n"
            + "const storeMap = new Map();\n"
            + "global.localStorage = {\n"
            + "  getItem: k => storeMap.has(k) ? storeMap.get(k) : null,\n"
            + "  setItem: (k, v) => storeMap.set(k, String(v)),\n"
            + "};\n"
            + "const listeners = {};\n"
            + "global.window = {\n"
            + "  location: { pathname: '/env1/t_norm', hash: '' },\n"
            + "  addEventListener: (ev, fn) => { (listeners[ev] ||= []).push(fn); },\n"
            + "  removeEventListener: () => {},\n"
            + "};\n"
            + "global.document = { visibilityState: 'visible', hasFocus: () => true, addEventListener: () => {}, querySelectorAll: () => [] };\n"
            + "const statePayload = {\n"
            + "  kpi: { unlocked: false, free_for_day: false, free_for_week: false, items: [{ value: 1, daily_target: 8 }], manual_unlock: null },\n"
            + "  effective: { t_kpi_defer: { verdict: 'gate_defer', gated: true }, t_p1_defer: { verdict: 'gate_defer', gated: true } },\n"
            + "  attention: {\n"
            + "    t_crit: { priority: 'critical', prevPriority: 'high', isBackground: true, backgroundOrder: 100, idleOnly: false, kpiGated: false, critical: { triggeredAt: '2026-12-11T20:00:00Z', reason: 'Prod alert' } },\n"
            + "    t_bg: { priority: 'normal', isBackground: true, backgroundOrder: 200, idleOnly: false, kpiGated: false },\n"
            + "    t_high: { priority: 'high', isBackground: false, backgroundOrder: null, idleOnly: false, kpiGated: false, todo: { id: 'td-1', priority: 'p0' } },\n"
            + "    t_norm: { priority: 'normal', isBackground: false, backgroundOrder: null, idleOnly: false, kpiGated: false },\n"
            + "    t_idle: { priority: 'normal', isBackground: false, backgroundOrder: null, idleOnly: true, kpiGated: false },\n"
            + "    t_kpi_defer: { priority: 'normal', isBackground: false, backgroundOrder: null, idleOnly: false, kpiGated: true },\n"
            + "    t_p1_defer: { priority: 'high', isBackground: false, backgroundOrder: null, idleOnly: false, kpiGated: true, todo: { id: 'td-2', priority: 'p1' } },\n"
            + "  },\n"
            + "  todosByThread: {},\n"
            + "};\n"
            + "global.fetch = async (url) => ({ ok: true, json: async () => statePayload });\n"
            + js_src + "\n"
            + "(async () => {\n"
            + "  await window.__t3Attention.poll();\n"
            + "  const mk = id => ({ id, environmentId: 'env1', title: id, createdAt: '2026-12-11T00:00:00Z' });\n"
            + "  const all = ['t_norm', 't_high', 't_idle', 't_kpi_defer', 't_p1_defer', 't_bg', 't_crit'].map(mk);\n"
            + "  const p = window.__t3Attention.partition({\n"
            + "    pinnedThreads: [],\n"
            + "    activeThreads: all,\n"
            + "    workingThreads: [],\n"
            + "    snoozedThreads: [],\n"
            + "    settledThreads: [],\n"
            + "    visibleThreads: all,\n"
            + "    isWorkingFn: () => false,\n"
            + "  });\n"
            + "  // Critical punches through Background + After KPI\n"
            + "  assert.deepStrictEqual(p.criticalThreads.map(t => t.id), ['t_crit']);\n"
            + "  assert.strictEqual(p.hasCriticalBackground, true);\n"
            + "  // Background Agents sorted by stable backgroundOrder\n"
            + "  assert.deepStrictEqual(p.backgroundThreads.map(t => t.id), ['t_crit', 't_bg']);\n"
            + "  // Active: High floated above Normal (preserving FIFO), idle-only tucked away while active non-empty\n"
            + "  assert.deepStrictEqual(p.activeThreads.map(t => t.id), ['t_high', 't_norm']);\n"
            + "  assert.deepStrictEqual(p.idleDeferredThreads.map(t => t.id), ['t_idle']);\n"
            + "  // After KPI: P1-high floated above normal inside After KPI\n"
            + "  assert.deepStrictEqual(p.kpiDeferredThreads.map(t => t.id), ['t_p1_defer', 't_kpi_defer']);\n"
            + "  // Notification suppression rules\n"
            + "  assert.strictEqual(window.__t3Attention.shouldSuppressNotification('t_crit'), false);\n"
            + "  assert.strictEqual(window.__t3Attention.shouldSuppressNotification('t_bg'), true);\n"
            + "  assert.strictEqual(window.__t3Attention.shouldSuppressNotification('t_kpi_defer'), true);\n"
            + "  assert.strictEqual(window.__t3Attention.shouldSuppressNotification('t_high'), false);\n"
            + "  // Telemetry metadata\n"
            + "  const meta = window.__t3Attention.metaFor('t_high');\n"
            + "  assert.strictEqual(meta.priority, 'high');\n"
            + "  assert.strictEqual(meta.todo_id, 'td-1');\n"
            + "  assert.strictEqual(meta.todo_priority, 'p0');\n"
            + "  // Verify scoped keys containing colons (e.g. envId:mcp:uuid) preserve mcp: prefix\n"
            + "  assert.strictEqual(window.__t3IdleOnly.has('env1:mcp:deadbeef'), false);\n"
            + "  const rowAttrs = {};\n"
            + "  const fakeRow = {\n"
            + "    getAttribute: k => k === 'data-sidebar-row' ? 'env1:mcp:todo-p0' : null,\n"
            + "    setAttribute: (k, v) => { rowAttrs[k] = v; },\n"
            + "    removeAttribute: k => { delete rowAttrs[k]; },\n"
            + "  };\n"
            + "  global.document.querySelectorAll = () => [fakeRow];\n"
            + "  global.requestAnimationFrame = fn => fn();\n"
            + "  statePayload.attention['mcp:todo-p0'] = { priority: 'high', isBackground: false, idleOnly: false, kpiGated: false, todo: { id: 'td-mcp', priority: 'p0' } };\n"
            + "  await window.__t3Attention.poll();\n"
            + "  assert.strictEqual(rowAttrs['data-t3-attn-priority'], 'high');\n"
            + "  assert.strictEqual(rowAttrs['data-t3-attn-todo'], 'P0');\n"
            + "  process.exit(0);\n"
            + "})().catch(err => { console.error(err); process.exit(1); });\n"
        )
        res = subprocess.run([node_bin, "-e", js_check], capture_output=True, text=True)
        if res.returncode != 0:
            sys.stderr.write("node verification failed:\n" + res.stdout + res.stderr)
            return 1

    print("test-attention-sidebar: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
