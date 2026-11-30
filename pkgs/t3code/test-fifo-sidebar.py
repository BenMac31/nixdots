#!/usr/bin/env python3
"""Unit tests for patch-fifo-sidebar.py (pattern matching + JS behavior)."""

import importlib.util
import pathlib
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
PATCHER_PATH = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "patch-fifo-sidebar.py"
SPEC = importlib.util.spec_from_file_location("patch_fifo_sidebar", PATCHER_PATH)
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)

SAMPLE_SIDEBAR = (
    "function De(e,t){return z(e,new Map(e.map(e=>[e,Math.max(e.ts??0,t?.(e)??0)])))} "
    "function Oe(e){return z(e,new Map(e.map(e=>[e,e.sentAt??0])))} "
    "function z(e,t){return[...e].sort((e,n)=>t.get(n)-t.get(e)||e.id.localeCompare(n.id)||e.environmentId.localeCompare(n.environmentId))}"
)

SAMPLE_ENTITIES = (
    "function nn(e){return e.ts??0}"
    "var cn=10,ln=26**cn-1;"
    "function un(e){if(e.activeOrderKey!=null)return e.activeOrderKey;"
    "let t=ln-Math.min(Math.max(nn(e),0),ln),n=``;"
    "for(let e=0;e<cn;e+=1)n=String.fromCharCode(97+t%26)+n,t=Math.floor(t/26);"
    "return`0${n}n`}"
    "function dn(e){let t=new Map(e.map(e=>[e,un(e)]));"
    "return[...e].sort((e,n)=>{let r=t.get(e),i=t.get(n);return(r<i?-1:+(r>i))||e.id.localeCompare(n.id)})}"
)


def main():
    p_sidebar = MOD.patch_sidebar_logic(SAMPLE_SIDEBAR)
    p_entities = MOD.patch_entities(SAMPLE_ENTITIES)

    assert MOD.MARKER in p_sidebar, "missing marker in Sidebar.logic patch"
    assert MOD.MARKER in p_entities, "missing marker in entities patch"

    # Second patch must refuse cleanly.
    for fn, patched in ((MOD.patch_sidebar_logic, p_sidebar), (MOD.patch_entities, p_entities)):
        try:
            fn(patched)
        except SystemExit as exc:
            assert exc.code != 0
        else:
            raise AssertionError("double-patch should fail")

    node = shutil.which("node")
    if node:
        js = f"""
{p_sidebar}
{p_entities}
const assert = require('assert');
const threads = [
  {{ id: 'b', environmentId: 'e1', ts: 200, sentAt: 200 }},
  {{ id: 'a', environmentId: 'e1', ts: 100, sentAt: 100 }},
  {{ id: 'c', environmentId: 'e1', ts: 300, sentAt: 300 }},
  {{ id: 'a2', environmentId: 'e1', ts: 100, sentAt: 100 }},
];

// Default (no localStorage): FIFO (oldest first, tie-broken by id asc)
assert.deepStrictEqual(De(threads).map(t => t.id), ['a', 'a2', 'b', 'c']);
assert.deepStrictEqual(Oe(threads).map(t => t.id), ['a', 'a2', 'b', 'c']);
assert.deepStrictEqual(dn(threads).map(t => t.id), ['a', 'a2', 'b', 'c']);

// Returned thread gets latest timestamp -> lands at back of FIFO queue
assert.deepStrictEqual(
  De(threads, t => t.id === 'a' ? 999 : undefined).map(t => t.id),
  ['a2', 'b', 'c', 'a']
);

// Manual activeOrderKey stays respected in non-working-shelf mode
const withManual = [
  {{ id: 'old', environmentId: 'e1', ts: 100 }},
  {{ id: 'pinnedTop', environmentId: 'e1', ts: 500, activeOrderKey: '0aaaaaaaaaa' }},
  {{ id: 'new', environmentId: 'e1', ts: 300 }},
];
assert.deepStrictEqual(dn(withManual).map(t => t.id), ['pinnedTop', 'old', 'new']);

// Runtime escape hatch restores LIFO
global.localStorage = {{ getItem: k => k === 't3code:sidebar-fifo' ? 'off' : null }};
assert.deepStrictEqual(De(threads).map(t => t.id), ['c', 'b', 'a', 'a2']);
assert.deepStrictEqual(Oe(threads).map(t => t.id), ['c', 'b', 'a', 'a2']);
assert.deepStrictEqual(dn(threads).map(t => t.id), ['c', 'b', 'a', 'a2']);

console.log('test-fifo-sidebar: all JS assertions passed');
"""
        res = subprocess.run([node, "-e", js], check=True, text=True, capture_output=True)
        sys.stdout.write(res.stdout)
    else:
        sys.stdout.write("test-fifo-sidebar: python checks passed (node unavailable in sandbox)\n")


if __name__ == "__main__":
    main()
