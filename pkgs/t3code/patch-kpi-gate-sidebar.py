#!/usr/bin/env python3
"""Patch T3 Code's renderer so non-KPI threads stay out of direct sight until Ben's
daily/weekly KPI on xiaserver/checkin (`free_for_day || free_for_week`) is complete.

Behavior (matched to Ben's preferences):
- Gated threads remain visible in `Working` while actively running.
- When a gated thread finishes (instead of returning to `Active`), while KPI is
  incomplete, it lands silently in a collapsed (peekable) "After KPI" shelf at the
  bottom of the sidebar.
- Completion chimes, in-app toasts, and OS notifications are suppressed for gated
  threads while KPI is incomplete.
- Right-click single-thread and multi-select menus expose "Allow during KPI" and
  "Defer until KPI", persisted via `POST http://127.0.0.1:5601/api/kpi-gate/override`.
- Automatically unlocks and returns every gated thread to `Active` the moment
  `free_for_day || free_for_week` flips true on `xiaserver/checkin`.

Runtime escape hatch: `localStorage['t3code:kpi-gate'] = 'off'` disables filtering
and notification suppression without a rebuild.

Runs on `main-*.js` inside `app.asar` (works both with and without
`patch-idle-only-sidebar.py` already applied). Fails loudly if any anchor is
missing or ambiguous.
"""

import hashlib
import json
import re
import struct
import sys

MARKER = "t3code-kpi-gate-sidebar"
ASSETS_DIR = ("apps", "server", "dist", "client", "assets")

STORE_JS = (
    "/* " + MARKER + " */"
    "var __t3KpiGate=(()=>{"
    "let BASE=`http://127.0.0.1:5601/api/kpi-gate`,"
    "O=`t3code:kpi-gate`,"
    "E=`t3code:sidebar:kpi-gate-expanded`,"
    "C=`t3code:kpi-gate:cache`,"
    "L=new Set,v=0,polling=!1,timer=null,clsTimer=null,expTimer=null,menuEl=null,menuCleanup=null,"
    "sentMeta=new Map,pendingCls=new Map;"
    "let st={kpi:{unlocked:!1,available:!1,date:``,items:[],manual_unlock:null,checkin_url:`https://xiaserver.prairiedog-galaxy.ts.net/checkin`},effective:{}};"
    "try{let raw=typeof localStorage<`u`?localStorage.getItem(C):null;"
    "if(raw){let p=JSON.parse(raw);if(p&&typeof p===`object`&&p.kpi&&p.effective)st=p}}catch{}"
    "let notify=()=>{v++;for(let f of L)try{f()}catch{}};"
    "let save=()=>{try{typeof localStorage<`u`&&localStorage.setItem(C,JSON.stringify(st))}catch{}};"
    "let off=()=>{try{return typeof localStorage<`u`&&localStorage.getItem(O)===`off`}catch{return!1}};"
    "let exp=()=>{try{return typeof localStorage<`u`&&localStorage.getItem(E)===`true`}catch{return!1}};"
    "let tExp=()=>{try{typeof localStorage<`u`&&localStorage.setItem(E,exp()?`false`:`true`)}catch{}notify()};"
    "let activeOverride=()=>{let mu=st.kpi?.manual_unlock;if(!mu)return null;"
    "if(mu.expires_at){let t=Date.parse(mu.expires_at);if(Number.isFinite(t)&&t<=Date.now())return null}"
    "return mu};"
    "let fmtRem=mu=>{if(!mu)return``;if(!mu.expires_at)return`manual`;"
    "let t=Date.parse(mu.expires_at);if(!Number.isFinite(t))return String(mu.remaining_label||mu.label||`on`);"
    "let s=Math.max(0,Math.ceil((t-Date.now())/1e3));if(s<60)return`<1m`;"
    "let m=Math.ceil(s/60);if(m<60)return m+`m`;"
    "let h=Math.floor(m/60),rm=m%60;if(h<24)return rm?`${h}h ${rm}m`:`${h}h`;"
    "let d=Math.floor(h/24),rh=h%24;return rh?`${d}d ${rh}h`:`${d}d`};"
    "let armExpiry=()=>{if(expTimer){clearTimeout(expTimer);expTimer=null}"
    "let mu=activeOverride();if(!mu||!mu.expires_at)return;"
    "let t=Date.parse(mu.expires_at);if(!Number.isFinite(t))return;"
    "let ms=Math.max(250,Math.min(t-Date.now()+200,6e4));"
    "expTimer=setTimeout(()=>{expTimer=null;notify();if(!activeOverride())void poll();else armExpiry()},ms)};"
    "let isUnlocked=()=>{if(off())return!0;let k=st.kpi||{};if(k.free_for_day||k.free_for_week)return!0;return activeOverride()!==null};"
    "let hasManualOverride=()=>!off()&&!(st.kpi?.free_for_day||st.kpi?.free_for_week)&&activeOverride()!==null;"
    "let overrideLabel=()=>fmtRem(activeOverride());"
    "let overrideTooltip=()=>{let mu=activeOverride();if(!mu)return`Disable After KPI temporarily`;"
    "return mu.expires_at_pt?`After KPI disabled until ${mu.expires_at_pt} (click to change)`:`After KPI disabled until re-enabled (click to change)`};"
    "let poll=async()=>{if(off()||polling)return;polling=!0;try{"
    "let r=await fetch(BASE+`/state`,{method:`GET`,mode:`cors`});"
    "if(r.ok){let d=await r.json();if(d&&d.kpi&&d.effective){st={kpi:d.kpi,effective:d.effective};save();armExpiry();notify()}}"
    "}catch{}finally{polling=!1}};"
    "let flushCls=async()=>{clsTimer=null;if(off()||pendingCls.size===0)return;"
    "let batch=[...pendingCls.values()];pendingCls.clear();"
    "try{let r=await fetch(BASE+`/classify`,{method:`POST`,mode:`cors`,headers:{'Content-Type':`application/json`},body:JSON.stringify({threads:batch})});"
    "if(r.ok)setTimeout(()=>void poll(),1200)}catch{}};"
    "let observe=threads=>{if(off()||!Array.isArray(threads))return;let added=!1;"
    "for(let t of threads){if(!t||!t.id)continue;"
    "let title=String(t.title||``),updated=String(t.latestRun?.completedAt||t.updatedAt||``);"
    "let sig=title+`|`+updated;"
    "if(sentMeta.get(t.id)===sig)continue;"
    "let cur=st.effective?.[t.id];"
    "if(cur&&cur.source===`override`){sentMeta.set(t.id,sig);continue}"
    "if(cur&&cur.source===`t3-title`&&sentMeta.has(t.id)){sentMeta.set(t.id,sig);continue}"
    "sentMeta.set(t.id,sig);"
    "pendingCls.set(t.id,{threadId:t.id,environmentId:String(t.environmentId||``),project:String(t.projectTitle||t.projectName||t.projectId||``),title,parentThreadId:String(t.parentThreadId||t.lineage?.rootThreadId||``)});"
    "added=!0}"
    "if(added&&!clsTimer)clsTimer=setTimeout(flushCls,900)};"
    "let override=async(ids,verdict,note=``)=>{if(!Array.isArray(ids)||ids.length===0)return;"
    "let eff={...(st.effective||{})};"
    "for(let id of ids){if(!id)continue;"
    "if(verdict===`clear`)delete eff[id];"
    "else eff[id]={verdict,gated:verdict===`gate_defer`,reason:note||`Manual override`,source:`override`,updatedAt:new Date().toISOString()}}"
    "st={...st,effective:eff};save();notify();"
    "try{let r=await fetch(BASE+`/override`,{method:`POST`,mode:`cors`,headers:{'Content-Type':`application/json`},body:JSON.stringify({threadIds:ids,verdict,note})});"
    "if(r.ok){let d=await r.json();if(d&&d.state&&d.state.kpi&&d.state.effective){st={kpi:d.state.kpi,effective:d.state.effective};save();armExpiry();notify()}}"
    "}catch{}};"
    "let unlock=async(duration,reason=``)=>{try{"
    "let r=await fetch(BASE+`/unlock`,{method:`POST`,mode:`cors`,headers:{'Content-Type':`application/json`},body:JSON.stringify({duration:String(duration||`1h`),reason:String(reason||``)})});"
    "let d=await r.json().catch(()=>({}));"
    "if(!r.ok)return{ok:!1,error:String(d.error||`Failed (${r.status})`)};"
    "if(d&&d.state&&d.state.kpi&&d.state.effective){st={kpi:d.state.kpi,effective:d.state.effective};save();armExpiry();notify()}"
    "else void poll();"
    "return{ok:!0,unlock:d.unlock||null}}catch(err){return{ok:!1,error:String(err?.message||`Offline`)}}};"
    "let lock=async()=>{let k={...(st.kpi||{})};k.manual_unlock=null;k.unlocked=Boolean(k.free_for_day||k.free_for_week);"
    "st={...st,kpi:k};save();armExpiry();notify();"
    "try{let r=await fetch(BASE+`/lock`,{method:`POST`,mode:`cors`,headers:{'Content-Type':`application/json`},body:`{}`});"
    "if(r.ok){let d=await r.json();if(d&&d.state&&d.state.kpi&&d.state.effective){st={kpi:d.state.kpi,effective:d.state.effective};save();armExpiry();notify()}}"
    "}catch{}};"
    "let closeMenu=()=>{if(menuCleanup){try{menuCleanup()}catch{}menuCleanup=null}if(menuEl){try{menuEl.remove()}catch{}menuEl=null}};"
    "let openMenu=ev=>{if(typeof document>=`u`)return;closeMenu();"
    "let rect=ev?.currentTarget?.getBoundingClientRect?.();"
    "let x=ev?.clientX||(rect?rect.left:24),y=ev?.clientY||(rect?rect.top:200);"
    "let el=document.createElement(`div`);el.id=`__t3KpiMenu`;el.setAttribute(`role`,`menu`);"
    "el.style.cssText=`position:fixed;z-index:99999;min-width:210px;padding:4px;border-radius:8px;border:1px solid var(--border,rgba(255,255,255,.14));background:var(--popover,#18181b);color:var(--popover-foreground,#f4f4f5);box-shadow:0 10px 30px rgba(0,0,0,.38);font-family:var(--font-sans,inherit);font-size:12px;line-height:1.35;user-select:none`;"
    "let mkHdr=txt=>{let h=document.createElement(`div`);h.textContent=txt;h.style.cssText=`padding:5px 8px 4px;font-size:10px;font-weight:600;letter-spacing:.04em;text-transform:uppercase;opacity:.6`;return h};"
    "let mkSep=()=>{let s=document.createElement(`div`);s.style.cssText=`height:1px;margin:4px 0;background:var(--border,rgba(255,255,255,.1))`;return s};"
    "let mkBtn=(lbl,hint,onClick,accent=!1)=>{let b=document.createElement(`button`);b.type=`button`;b.setAttribute(`role`,`menuitem`);"
    "b.style.cssText=`display:flex;width:100%;align-items:center;justify-content:space-between;gap:12px;padding:5px 8px;border:0;border-radius:5px;background:transparent;color:${accent?`var(--primary,#60a5fa)`:`inherit`};font:inherit;text-align:left;cursor:pointer`;"
    "b.onmouseenter=()=>{b.style.background=`var(--accent,rgba(255,255,255,.09))`};"
    "b.onmouseleave=()=>{b.style.background=`transparent`};"
    "let s1=document.createElement(`span`);s1.textContent=lbl;b.appendChild(s1);"
    "if(hint){let s2=document.createElement(`span`);s2.textContent=hint;s2.style.cssText=`font-size:11px;opacity:.55;font-variant-numeric:tabular-nums`;b.appendChild(s2)}"
    "b.onclick=e=>{e.stopPropagation();onClick()};return b};"
    "let mu=activeOverride();"
    "if(mu){el.appendChild(mkHdr(mu.expires_at_pt?`Off until ${mu.expires_at_pt}`:`After KPI disabled`));"
    "el.appendChild(mkBtn(`Resume After KPI`,``,()=>{closeMenu();void lock()},!0));el.appendChild(mkSep())}"
    "el.appendChild(mkHdr(mu?`Change duration`:`Disable After KPI`));"
    "for(let[dur,lbl,hint]of[[`30m`,`30 minutes`,`30m`],[`1h`,`1 hour`,`1h`],[`2h`,`2 hours`,`2h`],[`4h`,`4 hours`,`4h`],[`today`,`Rest of today`,`EOD`],[`1d`,`1 day`,`24h`],[`3d`,`3 days`,`3d`],[`1w`,`1 week`,`7d`],[`forever`,`Until re-enabled`,`manual`]])"
    "el.appendChild(mkBtn(lbl,hint,()=>{closeMenu();void unlock(dur,`T3 sidebar (${dur})`)},!1));"
    "el.appendChild(mkSep());"
    "let form=document.createElement(`form`);form.style.cssText=`display:flex;gap:4px;padding:3px 4px 2px`;"
    "let inp=document.createElement(`input`);inp.type=`text`;inp.placeholder=`Custom (90m, 2d, 5pm)`;"
    "inp.style.cssText=`flex:1;min-width:0;padding:4px 6px;border-radius:5px;border:1px solid var(--border,rgba(255,255,255,.16));background:var(--background,rgba(0,0,0,.22));color:inherit;font:inherit;font-size:11px;outline:none`;"
    "let go=document.createElement(`button`);go.type=`submit`;go.textContent=`Set`;"
    "go.style.cssText=`padding:4px 8px;border-radius:5px;border:1px solid var(--border,rgba(255,255,255,.16));background:var(--secondary,rgba(255,255,255,.08));color:inherit;font:inherit;font-size:11px;cursor:pointer`;"
    "let errEl=document.createElement(`div`);errEl.style.cssText=`display:none;padding:2px 6px 4px;font-size:10px;color:var(--destructive,#f87171)`;"
    "form.onsubmit=async e=>{e.preventDefault();let val=inp.value.trim();if(!val)return;"
    "errEl.style.display=`none`;let res=await unlock(val,`T3 sidebar (${val})`);"
    "if(res&&res.ok)closeMenu();else{errEl.textContent=res?.error||`Invalid duration`;errEl.style.display=`block`}};"
    "form.appendChild(inp);form.appendChild(go);el.appendChild(form);el.appendChild(errEl);"
    "document.body.appendChild(el);menuEl=el;"
    "let w=el.offsetWidth||215,h=el.offsetHeight||320;"
    "let vw=window.innerWidth||1200,vh=window.innerHeight||800;"
    "let lx=Math.max(8,Math.min(x,vw-w-8)),ly=y+h+8>vh?Math.max(8,y-h-6):Math.max(8,y+4);"
    "el.style.left=lx+`px`;el.style.top=ly+`px`;"
    "let onDown=e=>{if(menuEl&&!menuEl.contains(e.target))closeMenu()};"
    "let onKey=e=>{if(e.key===`Escape`)closeMenu()};"
    "setTimeout(()=>{document.addEventListener(`pointerdown`,onDown,!0);document.addEventListener(`keydown`,onKey,!0);window.addEventListener(`blur`,closeMenu)},0);"
    "menuCleanup=()=>{document.removeEventListener(`pointerdown`,onDown,!0);document.removeEventListener(`keydown`,onKey,!0);window.removeEventListener(`blur`,closeMenu)}};"
    "let progressLabel=()=>{let k=st.kpi||{};if(isUnlocked())return `Done`;"
    "let items=Array.isArray(k.items)?k.items:[];if(items.length===0)return ``;"
    "return items.map(it=>(it.value==null?`0`:String(it.value))+`/`+String(it.daily_target??`?`)).join(` · `)};"
    "let isThreadGated=tid=>{if(!tid)return!1;return Boolean(st.effective?.[tid]?.gated)};"
    "let isActiveGated=tid=>!isUnlocked()&&isThreadGated(tid);"
    "if(typeof window<`u`){"
    "window.addEventListener(`storage`,e=>{if(!e||e.key===O||e.key===E||e.key===C){try{let raw=localStorage.getItem(C);if(raw)st=JSON.parse(raw)}catch{}armExpiry();notify()}});"
    "window.addEventListener(`focus`,()=>void poll());"
    "document?.addEventListener?.(`visibilitychange`,()=>{if(document.visibilityState===`visible`)void poll()});"
    "armExpiry();void poll();timer=setInterval(()=>void poll(),5e3)}"
    "let api={"
    "subscribe:f=>(L.add(f),()=>L.delete(f)),"
    "getSnapshot:()=>v,"
    "isDisabled:off,"
    "isUnlocked,"
    "hasManualOverride,"
    "overrideLabel,"
    "overrideTooltip,"
    "isThreadGated,"
    "isActiveGated,"
    "shouldSuppressNotification:tid=>isActiveGated(tid),"
    "getExpanded:exp,"
    "toggleExpanded:tExp,"
    "observe,"
    "override,"
    "unlock,"
    "lock,"
    "openMenu,"
    "closeMenu,"
    "poll,"
    "progressLabel,"
    "getCheckinUrl:()=>String(st.kpi?.checkin_url||`https://xiaserver.prairiedog-galaxy.ts.net/checkin`),"
    "getReason:tid=>String(st.effective?.[tid]?.reason||``)"
    "};"
    "if(typeof globalThis<`u`)globalThis.__t3KpiGate=api;"
    "return api})();"
)

ID = r"[A-Za-z_$][\w$]*"

# 1. Menu disabled-check allowlist (_R).
ALLOWLIST_RE = re.compile(
    rf"function (?P<fn>{ID})\((?P<arg>{ID})\)\{{"
    r"return!\[(?P<items>`find`,[^\]]+)\]\.includes\((?P=arg)\)\}"
)

# 2. Single-thread context menu builder (yR): insert toggle right before `rename`.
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

# 4. Sidebar thread partitioning function (RU) - matches both stock and post-idle-only RU.
PARTITION_RE = re.compile(
    rf"(?P<head>function (?P<fn>{ID})\((?P<arg>{ID})\)\{{"
    rf"let\{{threads:{ID},scopedProjectKeys:{ID},delegatedUnderParent:{ID},"
    rf"serverConfigs:{ID},optimisticDrop:(?P<drop>{ID}),"
    rf"workingShelfEnabled:(?P<ws>{ID}),sortActiveBySend:(?P<sbs>{ID})\}}=(?P=arg),)"
    rf"(?P<body>.*?)"
    rf"(?P<obs>{ID})={ID}\.observe\((?P=ws)\?{ID}:null\),"
    rf"(?P<mid>.*?)"
    rf"let (?P<pinSorted>{ID})={ID}\({ID}\),(?P<actSorted>{ID})=(?P=sbs)\?{ID}\({ID}\):(?P=ws)\?{ID}\({ID},(?P=obs)\.returnedAt\):{ID}\({ID}\);"
    rf"(?P<preRet>.*?)"
    rf"return\{{pinnedThreads:(?P<retBody>.*?workingThreads:(?P<workExpr>{ID}\((?P<workArr>{ID})\)),.*?)\}}\}}"
)

# 5. TU hook: subscribe to __t3KpiGate, include version in clockKey, wire kpiDeferredThreads.
TU_SUB_RE = re.compile(
    rf"(?P<h>(?!__t3IoVer\b){ID})=\(0,(?P<react>{ID})\.useSyncExternalStore\)\((?P<store>(?!__t3IdleOnly\b){ID})\.subscribe,(?P=store)\.getSnapshot\),"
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
    rf"\.\.\.(?P<te>{ID}),\.\.\.(?P<ee>{ID}),\.\.\.(?P<U>{ID})(?P<wTail>(?:,\.\.\.{ID})*)\],"
    rf"(?P<re>{ID})=new Map;"
    rf"for\(let\[{ID},{ID}\]of\[\[(?P=j),`pinned`\],\[(?P=M),`active`\],\[{ID},`working`\],\[{ID},`snoozed`\],\[{ID},`settled`\]\]\)"
    rf"for\(let (?P<it>{ID}) of {ID}\)(?P=re)\.set\((?P<xU>{ID})\((?P=it)\),{ID}\);"
)
TU_RET_RE = re.compile(
    rf"searchableThreads:\[\.\.\.(?P<j>{ID}),\.\.\.(?P<M>{ID}),\.\.\.(?P<N>{ID}),\.\.\.(?P<P>{ID}),\.\.\.(?P<F>{ID})(?P<sTail>(?:,\.\.\.{ID})*)\],"
    rf"(?P<mid>.*?)"
    rf"visibleWorkingThreads:(?P<te>{ID}),"
    rf"orderedThreadKeys:(?P<W>{ID})\.map\((?P<xU>{ID})\),"
    rf"threadByKey:new Map\((?P<tbm>[^\)]+)\)\.map\((?P<kU>{ID})\)\),"
)
# Simpler TU_RET_RE that handles both `new Map(W.map(kU))` and `new Map([...W,...__t3Def].map(kU))`:
TU_RET_RE = re.compile(
    rf"searchableThreads:\[\.\.\.(?P<j>{ID}),\.\.\.(?P<M>{ID}),\.\.\.(?P<N>{ID}),\.\.\.(?P<P>{ID}),\.\.\.(?P<F>{ID})(?P<sTail>(?:,\.\.\.{ID})*)\],"
    rf"(?P<mid>.*?)"
    rf"visibleWorkingThreads:(?P<te>{ID}),"
    rf"orderedThreadKeys:(?P<W>{ID})\.map\((?P<xU>{ID})\),"
    rf"threadByKey:new Map\((?P<tbSrc>(?:{ID}|\[\.\.\.[^\]]+\]))\.map\((?P<kU>{ID})\)\),"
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

# 9. Sidebar row helper + UL end.
ROW_HELPER_RE = re.compile(
    rf"children:\[(?:\.\.\.)?\(\(\)=>\{{"
    rf"let (?P<rowFn>{ID})=\((?P<thr>{ID}),(?P<sec>{ID}),(?P<par>{ID})\)=>\{{let (?P<rk>{ID})={ID}\({ID}\((?P=thr)\.environmentId,(?P=thr)\.id\)\),"
    rf"(?P<vr>{ID})=(?P=par)\?{ID}\?`folder-multiline`:`folder`:(?P=sec)===`active`\|\|(?P=sec)===`pinned`\|\|(?P=sec)===`working`\?`card`:`slim`;"
    rf"return\(0,(?P<jsx>{ID})\.jsx\)\((?P<rowComp>{ID}),\{{sortableId:(?P=rk),contextDrag:{ID},"
    rf"sortableDisabled:(?P<sdis>[^,]+),thread:(?P=thr),variant:(?P=vr),"
    rf"navigationParent:(?P=par)\?\?\((?P<navCond>[^?]+)\?`shelf:\$\{{(?P=sec)\}}`:void 0\),"
)

UL_END_DEFERRED_RE = re.compile(
    rf"return\[(?P<arr>{ID}),\((?P<showMore>{ID}&&{ID}>0\?\(0,(?P<jsx>{ID})\.jsx\)\(`li`,\{{className:`list-none`,"
    rf"children:\(0,(?P=jsx)\.jsxs\)\(`button`,\{{type:`button`,\"data-sidebar-row\":`settled:more`,"
    rf"\"data-sidebar-parent\":`shelf:settled`.*?\}}\)\}}\):null)\),__t3d\]\}}\)\(\)\]\}}\)"
)
UL_END_STOCK_RE = re.compile(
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
    sys.stderr.write("patch-kpi-gate-sidebar: %s\n" % msg)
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
    return src[:m.start()] + repl_fn(m) + src[m.end():]


def patch_main(src):
    if MARKER in src:
        die("main bundle is already patched")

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

    # 1. Allow kpi-gate menu items even when environment is read-only/disconnected.
    def repl_allowlist(m):
        fn, arg, items = m.group("fn", "arg", "items")
        return f"function {fn}({arg}){{return![{items},`kpi-gate:allow`,`kpi-gate:defer`].includes({arg})}}"
    src = sub_one(ALLOWLIST_RE, repl_allowlist, src, "menu allowlist (_R)")

    # 2. Single-thread context menu (yR): add "Allow during KPI" / "Defer until KPI".
    m_yr = match_one(YR_SIG_RE, src, "single-thread menu signature (yR)")
    yr_opts = m_yr.group("opts")
    rename_anchor = "{id:`rename`,"
    idx_rename = src.find(rename_anchor, m_yr.end())
    if idx_rename < 0 or idx_rename - m_yr.end() > 4000:
        die("could not find rename item inside single-thread menu (yR)")
    menu_inject = (
        f"...!__t3KpiGate.isDisabled()?[{yr_opts}.isKpiGated?"
        "{id:`kpi-gate:allow`,label:`Allow during KPI (Urgent / KPI)`,icon:`flame`}:"
        "{id:`kpi-gate:defer`,label:`Defer until KPI`,icon:`clock`}]:[],"
    )
    src = src[:idx_rename] + menu_inject + src[idx_rename:]

    # 3. Partition RU: observe threads for fallback classification, keep workingThreads
    #    untouched, and move gated activeThreads into kpiDeferredThreads while !unlocked.
    def repl_partition(m):
        act_sorted = m.group("actSorted")
        work_arr = m.group("workArr")
        obs = m.group("obs")
        ws = m.group("ws")
        orig = m.group(0)
        ret_idx = orig.index("return{pinnedThreads:")
        filter_js = (
            "let __t3KpiDef=[];"
            "if(!__t3KpiGate.isDisabled()){"
            f"__t3KpiGate.observe([...{act_sorted},...{work_arr}]);"
            "if(!__t3KpiGate.isUnlocked()){"
            "let __t3KpiKeep=[];"
            f"for(let __kt of {act_sorted})"
            f"(__t3KpiGate.isThreadGated(__kt.id)&&!({ws}&&{obs}.isWorking(__kt))?__t3KpiDef:__t3KpiKeep).push(__kt);"
            f"if(__t3KpiDef.length>0){act_sorted}=__t3KpiKeep"
            "}}"
        )
        patched_ru = orig[:ret_idx] + filter_js + orig[ret_idx:-2] + ",kpiDeferredThreads:__t3KpiDef}}"
        return STORE_JS + patched_ru
    src = sub_one(PARTITION_RE, repl_partition, src, "sidebar partition (RU)")

    # 4. Wire __t3KpiGate subscription, clockKey, visibleKpiDeferredThreads, searchableThreads,
    #    threadByKey, and sectionByThreadKey in TU.
    def repl_tu_sub(m):
        react = m.group("react")
        return (
            m.group(0)
            + f"__t3KgVer=(0,{react}.useSyncExternalStore)(__t3KpiGate.subscribe,__t3KpiGate.getSnapshot),"
        )
    src = sub_one(TU_SUB_RE, repl_tu_sub, src, "TU external store subscription")

    def repl_tu_clock(m):
        res, ck = m.group("res", "ck")
        orig = m.group(0)
        orig = orig.replace(f"clockKey:`{ck}`", f"clockKey:`{ck}:${{__t3KgVer}}`", 1)
        return orig + f"__t3KpiDef={res}.kpiDeferredThreads??[],"
    src = sub_one(TU_CLOCK_RE, repl_tu_clock, src, "TU clockKey and kpiDeferredThreads")

    def repl_tu_vis(m):
        wU, p = m.group("wU", "p")
        return (
            m.group(0)
            + f"__t3KpiExp=__t3KpiGate.getExpanded(),"
            + f"__t3VisKpi=__t3KpiExp?__t3KpiDef:{wU}(__t3KpiDef,{p}),"
        )
    src = sub_one(TU_VIS_RE, repl_tu_vis, src, "TU visibleKpiDeferredThreads")

    def repl_tu_w(m):
        re_map, xU, u_var, w_tail = m.group("re", "xU", "U", "wTail")
        orig = m.group(0)
        orig = orig.replace(f",...{u_var}{w_tail}],", f",...{u_var}{w_tail},...__t3VisKpi],", 1)
        return orig + f"for(let __kt of __t3KpiDef){re_map}.set({xU}(__kt),`kpi-deferred`);"
    src = sub_one(TU_W_RE, repl_tu_w, src, "TU ordered list and section map")

    def repl_tu_ret(m):
        F, s_tail, tb_src, kU = m.group("F", "sTail", "tbSrc", "kU")
        orig = m.group(0)
        orig = orig.replace(f",...{F}{s_tail}],", f",...{F}{s_tail},...__t3KpiDef],", 1)
        if tb_src.startswith("["):
            new_tb = tb_src[:-1] + ",...__t3KpiDef]"
        else:
            new_tb = f"[...{tb_src},...__t3KpiDef]"
        orig = orig.replace(
            f"threadByKey:new Map({tb_src}.map({kU})),",
            f"threadByKey:new Map({new_tb}.map({kU})),"
            "kpiDeferredThreads:__t3KpiDef,visibleKpiDeferredThreads:__t3VisKpi,"
            "kpiShelfExpanded:__t3KpiExp,toggleKpiShelf:__t3KpiGate.toggleExpanded,",
            1,
        )
        return orig
    src = sub_one(TU_RET_RE, repl_tu_ret, src, "TU return object")

    # 5. Destructure kpiDeferred shelf state in Sidebar.
    def repl_sidebar_destruct(m):
        return (
            "kpiDeferredThreads:__t3KpiDef,visibleKpiDeferredThreads:__t3VisKpi,"
            "kpiShelfExpanded:__t3KpiExp,toggleKpiShelf:__t3ToggleKpi,"
            + m.group(0)
        )
    src = sub_one(SIDEBAR_DESTRUCT_RE, repl_sidebar_destruct, src, "Sidebar TU destructure")

    # 6. Multi-select context menu.
    m_multi_clear = match_one(MULTI_MENU_CLEAR_SEL_RE, src, "multi-select clear selection")
    multi_sel_var = m_multi_clear.group("sel")
    multi_map_ref = m_multi_clear.group("mapRef")
    multi_clear_fn = m_multi_clear.group("clearSel")

    def repl_multi_show(m):
        sel, cnt = m.group("sel", "cnt")
        return (
            m.group(0)
            + f"...!__t3KpiGate.isDisabled()?[{sel}.every(__k=>{{let __t={multi_map_ref}.current.get(__k);return __t&&__t3KpiGate.isThreadGated(__t.id)}})?"
            + f"{{id:`kpi-gate:allow`,label:`Allow during KPI (${{{cnt}}})`,icon:`flame`}}:"
            + f"{{id:`kpi-gate:defer`,label:`Defer until KPI (${{{cnt}}})`,icon:`clock`}}]:[],"
        )
    src = sub_one(MULTI_MENU_SHOW_RE, repl_multi_show, src, "multi-select menu items")

    def repl_multi_handle(m):
        res = m.group("res")
        handler = (
            f"if({res}.value===`kpi-gate:allow`||{res}.value===`kpi-gate:defer`){{"
            f"let __ids={multi_sel_var}.map(__k=>{multi_map_ref}.current.get(__k)?.id).filter(Boolean);"
            f"__t3KpiGate.override(__ids,{res}.value===`kpi-gate:allow`?`allow_urgent_fire`:`gate_defer`);"
            f"{multi_clear_fn}();return}}"
        )
        return m.group(0) + handler
    src = sub_one(MULTI_MENU_HANDLE_RE, repl_multi_handle, src, "multi-select menu handler")

    # 7. Single-thread context menu: pass isKpiGated and handle kpi-gate:allow/defer.
    m_single = match_one(SINGLE_MENU_CALL_RE, src, "single-thread menu call")
    single_key_var = m_single.group("key")
    single_ref_var = m_single.group("ref")

    def repl_single_call(m):
        ref, pin, settled = m.group("ref", "pin", "set")
        return m.group(0)[:-len(f"isPinned:{pin},isSettled:{settled},")] + (
            f"isPinned:{pin},isSettled:{settled},isKpiGated:__t3KpiGate.isThreadGated({ref}.threadId),"
        )
    src = sub_one(SINGLE_MENU_CALL_RE, repl_single_call, src, "single-thread menu isKpiGated prop")

    def repl_single_switch(m):
        ref = m.group("ref")
        if ref != single_ref_var:
            die("single-thread switch ref var mismatch (%s vs %s)" % (ref, single_ref_var))
        return (
            m.group(0)
            + f"case`kpi-gate:allow`:__t3KpiGate.override([{ref}.threadId],`allow_urgent_fire`);return;"
            + "case`kpi-gate:defer`:{"
            + f"let __wasAct={sec_ref}.current.get({single_key_var})===`active`;"
            + f"__t3KpiGate.override([{ref}.threadId],`gate_defer`);"
            + f"if(__wasAct&&!__t3KpiGate.isUnlocked()){{{adv_fn}({single_key_var},new Set([{single_key_var}]))?.()}}"
            + "return}"
        )
    src = sub_one(SINGLE_MENU_SWITCH_RE, repl_single_switch, src, "single-thread menu switch")

    # 8. Sidebar row helper + collapsed "After KPI" shelf (peekable on click, with KPI progress pill).
    m_row = match_one(ROW_HELPER_RE, src, "sidebar row helper")
    row_fn = m_row.group("rowFn")

    def repl_row_helper(m):
        sec, sdis, nav_cond = m.group("sec", "sdis", "navCond")
        orig = m.group(0)
        if orig.startswith("children:[(()=>{"):
            orig = orig.replace("children:[(()=>{", "children:[...(()=>{", 1)
        orig = orig.replace(
            f"sortableDisabled:{sdis},",
            f"sortableDisabled:{sec}===`kpi-deferred`||{sdis},",
            1,
        )
        orig = orig.replace(
            f"({nav_cond}?`shelf:${{{sec}}}`:void 0)",
            f"({nav_cond}||{sec}===`kpi-deferred`?`shelf:${{{sec}}}`:void 0)",
            1,
        )
        return orig
    src = sub_one(ROW_HELPER_RE, repl_row_helper, src, "sidebar row helper")

    def make_kpi_shelf_js(jsx):
        return (
            "let __t3k=__t3KpiDef.length>0?["
            f"(0,{jsx}.jsx)(`li`,{{"
            '"data-thread-selection-safe":!0,'
            '"data-testid":`sidebar-kpi-deferred-header`,'
            "className:`list-none relative mx-0.5 h-8`,"
            f"children:(0,{jsx}.jsx)({shelf_btn},{{"
            '"data-sidebar-row":`shelf:kpi-deferred`,'
            "onClick:__t3ToggleKpi,"
            "onContextMenu:e=>{e.preventDefault();e.stopPropagation();__t3KpiGate.openMenu(e)},"
            "expanded:__t3KpiExp,"
            "tone:`muted`,"
            '"data-testid":`sidebar-kpi-deferred-shelf-toggle`,'
            f"accessory:(0,{jsx}.jsxs)(`span`,{{className:`inline-flex items-center gap-1.5 font-normal tabular-nums`,children:["
            f"__t3KpiGate.progressLabel()?(0,{jsx}.jsx)(`span`,{{className:`text-[10px] opacity-70 hover:opacity-100 underline decoration-dotted cursor-pointer`,title:`Open XiaServer Check-In`,onClick:e=>{{e.stopPropagation();window.open(__t3KpiGate.getCheckinUrl(),`_blank`,`noopener`)}} ,children:__t3KpiGate.progressLabel()}}):null,"
            f"(0,{jsx}.jsx)(`span`,{{role:`button`,tabIndex:0,\"data-testid\":`sidebar-kpi-override-btn`,className:`text-[10px] opacity-65 hover:opacity-100 px-1 rounded hover:bg-accent cursor-pointer`,title:`Disable After KPI temporarily`,onClick:e=>{{e.stopPropagation();__t3KpiGate.openMenu(e)}},onKeyDown:e=>{{if(e.key===`Enter`||e.key===` `){{e.preventDefault();e.stopPropagation();__t3KpiGate.openMenu(e)}}}},children:`Off`}}),"
            f"(0,{jsx}.jsx)(`span`,{{children:__t3KpiDef.length}})]}}),"
            "children:`After KPI`"
            "})},`kpi-deferred-shelf-header`),"
            f"...__t3VisKpi.map(__kt=>{row_fn}(__kt,`kpi-deferred`))]:"
            "__t3KpiGate.hasManualOverride()?["
            f"(0,{jsx}.jsx)(`li`,{{"
            '"data-thread-selection-safe":!0,'
            '"data-testid":`sidebar-kpi-override-banner`,'
            "className:`list-none relative mx-0.5 h-8`,"
            f"children:(0,{jsx}.jsxs)(`div`,{{"
            "className:`flex h-8 w-full items-center justify-between gap-2 rounded-md px-2 text-xs text-muted-foreground`,"
            "onContextMenu:e=>{e.preventDefault();e.stopPropagation();__t3KpiGate.openMenu(e)},"
            "children:["
            f"(0,{jsx}.jsx)(`button`,{{type:`button`,className:`truncate text-left opacity-75 hover:opacity-100 cursor-pointer`,title:__t3KpiGate.overrideTooltip(),onClick:e=>{{e.stopPropagation();__t3KpiGate.openMenu(e)}},children:`After KPI off · `+__t3KpiGate.overrideLabel()}}),"
            f"(0,{jsx}.jsx)(`button`,{{type:`button`,\"data-testid\":`sidebar-kpi-resume-btn`,className:`shrink-0 text-[10px] opacity-75 hover:opacity-100 underline decoration-dotted cursor-pointer`,title:`Re-enable After KPI gate now`,onClick:e=>{{e.stopPropagation();void __t3KpiGate.lock()}},children:`Resume`}})"
            "]})"
            "},`kpi-deferred-override-banner`)]:null;"
        )

    if UL_END_DEFERRED_RE.search(src):
        def repl_ul_deferred(m):
            arr, show_more, jsx = m.group("arr", "showMore", "jsx")
            if jsx != shelf_jsx:
                die("JSX runtime mismatch (%s vs %s)" % (jsx, shelf_jsx))
            return f"{make_kpi_shelf_js(jsx)}return[{arr},({show_more}),__t3k,__t3d]}})()]}})"
        src = sub_one(UL_END_DEFERRED_RE, repl_ul_deferred, src, "sidebar ul kpi shelf (post-idle-only)")
    else:
        def repl_ul_stock(m):
            arr, show_more, jsx = m.group("arr", "showMore", "jsx")
            if jsx != shelf_jsx:
                die("JSX runtime mismatch (%s vs %s)" % (jsx, shelf_jsx))
            return f"{make_kpi_shelf_js(jsx)}return[{arr},({show_more}),__t3k]}})()]}})"
        src = sub_one(UL_END_STOCK_RE, repl_ul_stock, src, "sidebar ul kpi shelf (stock)")

    # 9. Suppress completion chime, in-app toast, and OS desktop notification for gated threads.
    def repl_notify(m):
        atom, thr = m.group("atom", "thr")
        return m.group(0).replace(
            f"if({atom})return;",
            f"if({atom}||__t3KpiGate.shouldSuppressNotification({thr}.id))return;",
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
        die("usage: patch-kpi-gate-sidebar.py <app.asar>")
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

    header2, _, start2 = read_header(out)
    it2 = assets_dir(header2)[main_name]
    at = start2 + int(it2["offset"])
    got = out[at:at + int(it2["size"])]
    if got != main_patched or MARKER not in got.decode("utf-8"):
        die("verification failed for %s" % main_name)

    sys.stderr.write(
        "patch-kpi-gate-sidebar: patched %s (%d -> %d bytes)\n"
        % (main_name, m_size, len(main_patched))
    )


if __name__ == "__main__":
    main()
