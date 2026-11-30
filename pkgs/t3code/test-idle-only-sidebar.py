#!/usr/bin/env python3
"""Unit tests for patch-idle-only-sidebar.py (pattern matching + JS behavior)."""

import importlib.util
import pathlib
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
PATCHER_PATH = (
    pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "patch-idle-only-sidebar.py"
)
SPEC = importlib.util.spec_from_file_location("patch_idle_only_sidebar", PATCHER_PATH)
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)

# Synthetic bundle matching the exact shape of T3's main-*.js anchors (with
# deliberately different minified identifiers from 0.1.12 to prove the patcher
# does not hardcode mangled names).
SAMPLE_MAIN = (
    "function allowFn(e){return![`find`,`new-thread-on-branch`,`project-settings`,`mark-unread`,"
    "`share-guest`,`copy`,`copy-path`,`copy-branch`,`copy-thread`,`copy-thread-id`].includes(e)}"
    "function menuFn(e,t=x=>x){let n=[...e.supports.snooze?[e.isSnoozed?"
    "{id:`unsnooze`,label:t(J(`Wake thread`)),icon:`clock`}:"
    "{id:`snooze`,label:t(J(`Snooze`)),icon:`clock`,children:["
    "{id:`snooze:custom`,label:t(J(`Custom…`)),separatorBefore:e.snoozePresets.length>0}]}]:[],"
    "{id:`rename`,label:t(J(`Rename thread`)),icon:`pencil`}];"
    "return e.canOperate?n:n.map(t=>allowFn(t.id)?{...t,disabled:!0}:t)}"
    "function shelfHdr(e){let u=(0,J$.jsx)(BtnComp,{"
    '"data-sidebar-row":o,onClick:e.toggle.onToggle,expanded:e.toggle.expanded,'
    'tone:s,"data-testid":c,accessory:l,children:e.label});return u}'
    "function partFn(e){let{threads:t,scopedProjectKeys:n,delegatedUnderParent:r,"
    "serverConfigs:i,optimisticDrop:a,workingShelfEnabled:o,sortActiveBySend:s}=e,"
    "c=`2026-11-30T00:00:00.000Z`,l=t,"
    "u=yStore.observe(o?t:null),d=[],f=[],p=[],"
    "m=(e,t=!1)=>o&&(t?isWork(e):u.isWorking(e))?p:f,h=[],g=[],"
    "{draggableThreadKeys:_,activeReorderableThreadKeys:v}=dragFn({threads:l,serverConfigs:i,connectedEnvironmentIds:e.connectedEnvironmentIds});"
    "for(let e of l){let t=i.has(e.environmentId),n=kFn(rFn(e.environmentId,e.id));"
    "let z=e.snoozed?`snoozed`:e.settledOverride===`settled`?`settled`:e.pinnedAt!=null?`pinned`:`active`;"
    "(z===`snoozed`?h:z===`settled`?g:z===`pinned`?d:m(e)).push(e)}"
    "let y=sortPin(d),b=s?sortSend(f):o?sortAct(f,u.returnedAt):sortMan(f);"
    "return{pinnedThreads:a?.section!==`pinned`||a.order===null?y:prefFn({items:y,preferredIds:a.order,getId:e=>kFn(rFn(e.environmentId,e.id))}),"
    "draggableThreadKeys:_,activeReorderableThreadKeys:v,"
    "activeThreads:a?.section!==`active`||a.order===null?b:prefFn({items:b,preferredIds:a.order,getId:e=>kFn(rFn(e.environmentId,e.id))}),"
    "workingThreads:sortSend(p),snoozedThreads:h.toSorted((e,t)=>0),settledThreads:sortSet(g),visibleThreads:l,snoozeNow:c}}"
    "function hookFn(e){let h=(0,React.useSyncExternalStore)(yStore.subscribe,yStore.getSnapshot),"
    "A=partFn({threads:s,scopedProjectKeys:r,delegatedUnderParent:c,serverConfigs:i,"
    "connectedEnvironmentIds:a,optimisticDrop:o,workingShelfEnabled:m,sortActiveBySend:d!==null,"
    "clockKey:`${g}:${u}:${h}`}),"
    "{pinnedThreads:j,activeThreads:M,workingThreads:N,snoozedThreads:P,settledThreads:F}=A,"
    "U=v?H:pickRoute(H,p),ee=b?P:pickRoute(P,p),te=S?N:pickRoute(N,l),"
    "W=[...j,...ne===null?M:ne.flatMap(PU),...te,...ee,...U],re=new Map;"
    "for(let[e,t]of[[j,`pinned`],[M,`active`],[N,`working`],[P,`snoozed`],[F,`settled`]])"
    "for(let n of e)re.set(tKey(n),t);"
    "return{...A,searchableThreads:[...j,...M,...N,...P,...F],"
    "visibleWorkingThreads:te,orderedThreadKeys:W.map(tKey),threadByKey:new Map(W.map(toEnt)),}}"
    "function sidebarComp(){"
    "let{visibleWorkingThreads:dr,orderedThreadKeys:fr,threadByKey:pr,"
    "settledThreadKeys:mr,snoozedThreadKeys:hr,sectionByThreadKey:gr,}=hookFn();"
    "ordRef.current=fr,tRef.current=pr,sRef.current=mr,zRef.current=hr,secRef.current=gr;"
    "let settleIt=(t,n)=>{let i=advFn(t,n.coSettlingKeys);return i};"
    "let multiFn=async(e,t)=>{let a=i.filter(e=>tRef.current.has(e));if(a.length===0)return;let o=a.length,"
    "v=await P(()=>n.contextMenu.show([...d?[{id:`snooze`,children:["
    "{id:`snooze:custom`,label:tr(`Custom…`),separatorBefore:_.length>0,disabled:!JU(c,!0)}]}]:[],"
    "...m?[{...m,disabled:m.disabled}]:[]],e,t));"
    "if(v._tag===`Failure`||v.value===null)return;"
    "let y=v.value===`unpin`?h:c;"
    "if(v.value===`mark-unread`){for(let e of a){let t=tRef.current.get(e);t&&U(rFn(t.environmentId,t.id))}clearSel();return}};"
    "let singleFn=(e,t,n)=>{let o=kFn(e),s=selStore.getState();"
    "let b=menuFn({isPinned:_,isSettled:m,canOperate:!0,supports:{snooze:!0},snoozePresets:[]});"
    "switch(b.value){case`pin`:pinFn(e);return;case`unpin`:unpinFn(e);return;}};"
    "return(0,J$.jsxs)(`ul`,{children:[(()=>{let e=(e,t,n)=>{let r=kFn(rFn(e.environmentId,e.id)),"
    "i=n?me?`folder-multiline`:`folder`:t===`active`||t===`pinned`||t===`working`?`card`:`slim`;"
    "return(0,J$.jsx)(RowComp,{sortableId:r,contextDrag:ji,"
    "sortableDisabled:tt===r||!Bn.has(r)||Ve!==null,thread:e,variant:i,"
    "navigationParent:n??(t===`working`||t===`snoozed`||t===`settled`?`shelf:${t}`:void 0),},r)};"
    "let n=[];return n})(),"
    'er&&Qn>0?(0,J$.jsx)(`li`,{className:`list-none`,children:(0,J$.jsxs)(`button`,{type:`button`,"data-sidebar-row":`settled:more`,"data-sidebar-parent":`shelf:settled`,children:`more`})}):null]})}'
)


def main():
    patched = MOD.patch_main(SAMPLE_MAIN)
    assert MOD.MARKER in patched, "missing marker in patched output"

    # Double-patch must refuse cleanly.
    try:
        MOD.patch_main(patched)
    except SystemExit as exc:
        assert exc.code != 0
    else:
        raise AssertionError("double-patch should fail")

    node = shutil.which("node")
    if not node:
        sys.stdout.write("test-idle-only-sidebar: python checks passed (node unavailable)\n")
        return

    js = f"""
const assert = require('assert');
const store = new Map();
global.localStorage = {{
  getItem: k => store.has(k) ? store.get(k) : null,
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: k => store.delete(k),
}};
const J = s => s;
const kFn = r => `${{r.environmentId}}:${{r.threadId}}`;
const rFn = (environmentId, threadId) => ({{ environmentId, threadId }});
const isWork = t => Boolean(t.working);
const yStore = {{
  observe: ts => ({{ isWorking: isWork, returnedAt: () => undefined }}),
  subscribe: () => () => {{}},
  getSnapshot: () => 0,
}};
const dragFn = () => ({{ draggableThreadKeys: new Set(), activeReorderableThreadKeys: new Set() }});
const sortPin = a => [...a];
const sortSend = a => [...a];
const sortAct = a => [...a];
const sortMan = a => [...a];
const sortSet = a => [...a];
const prefFn = ({{ items }}) => items;
const J$ = {{ jsx: (t, p, k) => ({{ t, p, k }}), jsxs: (t, p, k) => ({{ t, p, k }}) }};
const BtnComp = 'BtnComp';
const RowComp = 'RowComp';

{patched}

const mk = (id, opts = {{}}) => ({{
  id,
  environmentId: 'env1',
  pinnedAt: opts.pinned ? '2026-01-01T00:00:00Z' : null,
  settledOverride: opts.settled ? 'settled' : null,
  snoozed: Boolean(opts.snoozed),
  working: Boolean(opts.working),
}});
const run = (threads, workingShelfEnabled = true) => partFn({{
  threads,
  scopedProjectKeys: null,
  delegatedUnderParent: false,
  serverConfigs: new Map([['env1', {{}}]]),
  connectedEnvironmentIds: ['env1'],
  optimisticDrop: null,
  workingShelfEnabled,
  sortActiveBySend: false,
}});

// Mark two side-project threads as idle-only.
__t3IdleOnly.set(['env1:side1', 'env1:side2'], true);
assert.deepStrictEqual(__t3IdleOnly.list().sort(), ['env1:side1', 'env1:side2']);

// 1. Busy (work1 is active) -> side1/side2 hidden in deferredThreads.
let r = run([mk('work1'), mk('side1'), mk('side2'), mk('pin1', {{ pinned: true }})]);
assert.deepStrictEqual(r.activeThreads.map(t => t.id), ['work1']);
assert.deepStrictEqual(r.deferredThreads.map(t => t.id), ['side1', 'side2']);
assert.deepStrictEqual(r.pinnedThreads.map(t => t.id), ['pin1']);

// 2. Everything else working, settled, pinned, or snoozed -> side1/side2 appear in active!
r = run([
  mk('work1', {{ working: true }}),
  mk('work2', {{ settled: true }}),
  mk('pin1', {{ pinned: true }}),
  mk('snz1', {{ snoozed: true }}),
  mk('side1'),
  mk('side2'),
]);
assert.deepStrictEqual(r.activeThreads.map(t => t.id), ['side1', 'side2']);
assert.deepStrictEqual(r.deferredThreads.map(t => t.id), []);
assert.deepStrictEqual(r.workingThreads.map(t => t.id), ['work1']);
assert.deepStrictEqual(r.settledThreads.map(t => t.id), ['work2']);
assert.deepStrictEqual(r.pinnedThreads.map(t => t.id), ['pin1']);

// 3. Even a single active non-deferred thread alongside working/settled/pinned blocks side threads.
r = run([
  mk('work1', {{ working: true }}),
  mk('work2', {{ settled: true }}),
  mk('pin1', {{ pinned: true }}),
  mk('work3'),
  mk('side1'),
]);
assert.deepStrictEqual(r.activeThreads.map(t => t.id), ['work3']);
assert.deepStrictEqual(r.deferredThreads.map(t => t.id), ['side1']);

// 4. Boring sidebar (workingShelfEnabled = false): working work1 still does NOT block!
r = run([mk('work1', {{ working: true }}), mk('pin1', {{ pinned: true }}), mk('side1')], false);
assert.deepStrictEqual(r.activeThreads.map(t => t.id), ['work1', 'side1']);
assert.deepStrictEqual(r.deferredThreads.map(t => t.id), []);

// 5. Boring sidebar with waiting work2 DOES block side1.
r = run([mk('work1', {{ working: true }}), mk('work2'), mk('side1')], false);
assert.deepStrictEqual(r.activeThreads.map(t => t.id), ['work1', 'work2']);
assert.deepStrictEqual(r.deferredThreads.map(t => t.id), ['side1']);

// 6. Idle-only thread that is working/settled/pinned stays in its own section.
r = run([
  mk('work1'),
  mk('side1', {{ working: true }}),
  mk('side2', {{ settled: true }}),
]);
assert.deepStrictEqual(r.activeThreads.map(t => t.id), ['work1']);
assert.deepStrictEqual(r.workingThreads.map(t => t.id), ['side1']);
assert.deepStrictEqual(r.settledThreads.map(t => t.id), ['side2']);
assert.deepStrictEqual(r.deferredThreads.map(t => t.id), []);

// 7. Context menu shows right label and stays enabled even when canOperate=false.
let mOff = menuFn({{ canOperate: false, isIdleOnly: false, supports: {{ snooze: true }}, snoozePresets: [] }});
let itemOff = mOff.find(x => x.id === 'idle-only:on');
assert.ok(itemOff && itemOff.label === 'Only show when clear' && !itemOff.disabled);

let mOn = menuFn({{ canOperate: false, isIdleOnly: true, supports: {{ snooze: true }}, snoozePresets: [] }});
let itemOn = mOn.find(x => x.id === 'idle-only:off');
assert.ok(itemOn && itemOn.label === 'Always show' && !itemOn.disabled);

// 8. Subscribers fire on toggle and expand.
let hits = 0;
const unsub = __t3IdleOnly.subscribe(() => hits++);
assert.strictEqual(__t3IdleOnly.getExpanded(), false);
__t3IdleOnly.toggleExpanded();
assert.strictEqual(__t3IdleOnly.getExpanded(), true);
__t3IdleOnly.toggle('env1:side1');
assert.strictEqual(__t3IdleOnly.has('env1:side1'), false);
assert.strictEqual(hits, 2);
unsub();

// 9. Runtime off-switch restores stock behavior and omits menu item.
global.localStorage.setItem('t3code:sidebar-idle-only', 'off');
r = run([mk('work1'), mk('side2')]);
assert.deepStrictEqual(r.activeThreads.map(t => t.id), ['work1', 'side2']);
assert.deepStrictEqual(r.deferredThreads.map(t => t.id), []);
let mDis = menuFn({{ canOperate: true, isIdleOnly: true, supports: {{ snooze: true }}, snoozePresets: [] }});
assert.strictEqual(mDis.some(x => x.id && x.id.startsWith('idle-only:')), false);

console.log('test-idle-only-sidebar: all JS assertions passed');
"""
    res = subprocess.run([node, "-e", js], check=True, text=True, capture_output=True)
    sys.stdout.write(res.stdout)


if __name__ == "__main__":
    main()
