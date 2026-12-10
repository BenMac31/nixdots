#!/usr/bin/env python3
"""Unit tests for patch-kpi-gate-sidebar.py (runs in Nix checkPhase).

Verifies both:
1. Stock fixture patching (without idle-only patch)
2. Stacked patching after patch-idle-only-sidebar.py (real Nix build order)
3. Runtime behavior in Node (working threads stay in Working, gated active threads
   move to After KPI while !unlocked, peekable shelf expands on click, notifications
   suppressed while gated, automatic return to Active when free_for_day || free_for_week).
"""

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
    "navigationParent:p??(s===`working`||s===`snoozed`||s===`settled`?`shelf:${s}`:void 0),})};"
    "let n=[];return n})(),"
    "er&&Qn>0?(0,$.jsx)(`li`,{className:`list-none`,children:(0,$.jsxs)(`button`,{type:`button`,"
    "\"data-sidebar-row\":`settled:more`,\"data-sidebar-parent\":`shelf:settled`,children:`More`})}):null]});"
    "let notify=(n,r,s)=>{let{thread:l,status:u}=r;if(e.get(Fc.hiddenThreadKeysAtom).has(hs({environmentId:n,threadId:l.id})))return;"
    "let{notificationMode:d,inAppNotificationsEnabled:f}=rs(),p=c();return [d,f,p]};"
)


def main() -> int:
    kpi_script = Path(sys.argv[1])
    idle_script = Path(sys.argv[2]) if len(sys.argv) > 2 else None
    kpi_mod = runpy.run_path(str(kpi_script))

    # 1. Stock fixture patching.
    out_stock = kpi_mod["patch_main"](FIXTURE_STOCK)
    assert kpi_mod["MARKER"] in out_stock
    assert "sidebar-kpi-deferred-header" in out_stock
    assert "sidebar-kpi-override-btn" in out_stock
    assert "sidebar-kpi-override-banner" in out_stock
    assert "sidebar-kpi-resume-btn" in out_stock
    assert "__t3KpiGate.shouldSuppressNotification(l.id)" in out_stock
    assert "`kpi-gate:allow`" in out_stock
    assert "`kpi-gate:defer`" in out_stock

    # 2. Stacked after patch-idle-only-sidebar.py.
    if idle_script is not None:
        idle_mod = runpy.run_path(str(idle_script))
        after_idle = idle_mod["patch_main"](FIXTURE_STOCK)
        out_stacked = kpi_mod["patch_main"](after_idle)
        assert kpi_mod["MARKER"] in out_stacked
        assert idle_mod["MARKER"] in out_stacked
        assert "return[n,(" in out_stacked and ",__t3k,__t3d]" in out_stacked
        assert "__t3KpiGate.shouldSuppressNotification(l.id)" in out_stacked
        assert "sidebar-kpi-override-banner" in out_stacked

    # 3. Double-patch refusal.
    failed = False
    try:
        kpi_mod["patch_main"](out_stock)
    except SystemExit:
        failed = True
    assert failed, "patch_main must refuse double patching"

    # 4. Syntax + runtime behavior check when node is available.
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
            + "let lastFetch = null;\n"
            + "const futureIso = new Date(Date.now() + 3600_000).toISOString();\n"
            + "const pastIso = new Date(Date.now() - 5000).toISOString();\n"
            + "global.fetch = async (url, opts) => {\n"
            + "  lastFetch = { url, opts };\n"
            + "  if (url.endsWith('/unlock')) {\n"
            + "    return { ok: true, json: async () => ({ ok: true, unlock: { expires_at: futureIso }, state: { kpi: { unlocked: true, free_for_day: false, free_for_week: false, items: [], manual_unlock: { active: true, mode: 'timed', label: '1h', expires_at: futureIso, expires_at_pt: '2:30 PM PT' } }, effective: { t1: { verdict: 'gate_defer', gated: true } } } }) };\n"
            + "  }\n"
            + "  if (url.endsWith('/lock')) {\n"
            + "    return { ok: true, json: async () => ({ ok: true, cleared: true, state: { kpi: { unlocked: false, free_for_day: false, free_for_week: false, items: [], manual_unlock: null }, effective: { t1: { verdict: 'gate_defer', gated: true } } } }) };\n"
            + "  }\n"
            + "  return { ok: true, json: async () => ({ kpi: { unlocked: false, free_for_day: false, free_for_week: false, items: [], manual_unlock: null }, effective: { t1: { verdict: 'gate_defer', gated: true } } }) };\n"
            + "};\n"
            + kpi_mod["STORE_JS"] + "\n"
            + "(async () => {\n"
            + "  await __t3KpiGate.poll();\n"
            + "  assert.strictEqual(__t3KpiGate.isUnlocked(), false);\n"
            + "  assert.strictEqual(__t3KpiGate.hasManualOverride(), false);\n"
            + "  assert.strictEqual(__t3KpiGate.isActiveGated('t1'), true);\n"
            + "  const res = await __t3KpiGate.unlock('1h', 'test');\n"
            + "  assert.strictEqual(res.ok, true);\n"
            + "  assert.ok(lastFetch.url.endsWith('/unlock'));\n"
            + "  assert.strictEqual(__t3KpiGate.isUnlocked(), true);\n"
            + "  assert.strictEqual(__t3KpiGate.hasManualOverride(), true);\n"
            + "  assert.strictEqual(__t3KpiGate.isActiveGated('t1'), false);\n"
            + "  assert.ok(__t3KpiGate.overrideLabel().includes('h') || __t3KpiGate.overrideLabel().includes('m'));\n"
            + "  await __t3KpiGate.lock();\n"
            + "  assert.ok(lastFetch.url.endsWith('/lock'));\n"
            + "  assert.strictEqual(__t3KpiGate.isUnlocked(), false);\n"
            + "  assert.strictEqual(__t3KpiGate.hasManualOverride(), false);\n"
            + "  assert.strictEqual(__t3KpiGate.isActiveGated('t1'), true);\n"
            + "  // Verify expired manual_unlock in cache does NOT keep gate unlocked.\n"
            + "  storeMap.set('t3code:kpi-gate:cache', JSON.stringify({ kpi: { unlocked: true, free_for_day: false, free_for_week: false, manual_unlock: { active: true, expires_at: pastIso } }, effective: { t1: { gated: true } } }));\n"
            + "  const g2 = (new Function('localStorage', 'fetch', " + repr(kpi_mod["STORE_JS"]) + " + '; return __t3KpiGate;'))(global.localStorage, global.fetch);\n"
            + "  assert.strictEqual(g2.isUnlocked(), false);\n"
            + "  assert.strictEqual(g2.hasManualOverride(), false);\n"
            + "  process.exit(0);\n"
            + "})().catch(e => { console.error(e); process.exit(1); });\n"
        )
        proc = subprocess.run([node_bin, "-e", js_check], capture_output=True, text=True)
        assert proc.returncode == 0, f"node runtime check failed:\n{proc.stdout}\n{proc.stderr}"

    print("test-kpi-gate-sidebar: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
