#!/usr/bin/env python3
"""Unit tests for patch-local-acp-icons.py (pattern matching + JS behavior)."""

import importlib.util
import pathlib
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
PATCHER_PATH = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "patch-local-acp-icons.py"
SPEC = importlib.util.spec_from_file_location("patch_local_acp_icons", PATCHER_PATH)
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)

SAMPLE_UTILS = (
    "function P6(e,t){"
    "let n=Object.hasOwn(t.providerInstances,e.instanceId)?t.providerInstances[e.instanceId]:void 0;"
    "if(e.driverKind!==`acpRegistry`||n===void 0)return e;"
    "let r=n.config!==null&&typeof n.config==`object`?n.config:null;"
    "if(r?.source===`local`)return{...e,acpRegistryAgentId:void 0,acpRegistryIconUrl:void 0};"
    "let i=r?.agentId,a=r?.registryIconUrl;"
    "return{...e,...typeof i==`string`&&i.trim()?{acpRegistryAgentId:i.trim()}:{},"
    "...typeof a==`string`&&a.trim()?{acpRegistryIconUrl:a.trim()}:{}}}"
)

SAMPLE_NETWORK = (
    "const LA='cdn.agentclientprotocol.com';"
    "function BA(e){if(!e)return null;try{let t=new URL(e);"
    "return t.protocol!==`https:`||t.hostname!==LA||t.port!==``||t.username!==``||t.password!==``?null:t.href}"
    "catch{return null}}"
)

SAMPLE_MAIN = (
    "const jC=(e)=>Wr(()=>AC(e).then(t=>t,()=>e));"
    "function renderImg(a,s){return{style:{filter:`url(#${a})`},decoding:`async`,referrerPolicy:`no-referrer`,src:s,onError:()=>{}}}"
)


def main():
    p_utils = MOD.patch_utils(SAMPLE_UTILS)
    p_network = MOD.patch_network(SAMPLE_NETWORK)
    p_main = MOD.patch_main(SAMPLE_MAIN)

    for label, patched in (("utils", p_utils), ("network", p_network), ("main", p_main)):
        assert MOD.MARKER in patched, f"missing marker in {label} patch"

    for fn, patched in (
        (MOD.patch_utils, p_utils),
        (MOD.patch_network, p_network),
        (MOD.patch_main, p_main),
    ):
        try:
            fn(patched)
        except SystemExit as exc:
            assert exc.code != 0
        else:
            raise AssertionError("double-patch should fail")

    node = shutil.which("node")
    if node:
        js = f"""
{p_utils}
{p_network}
const assert = require('assert');
const dataSvg = 'data:image/svg+xml;base64,PHN2Zy8+';
const cdnUrl = 'https://cdn.agentclientprotocol.com/registry/v1/latest/demo.svg';

const resLocalWithIcon = P6(
  {{ instanceId: 'custom', driverKind: 'acpRegistry' }},
  {{ providerInstances: {{ custom: {{ config: {{ source: 'local', registryIconUrl: dataSvg }} }} }} }}
);
assert.strictEqual(resLocalWithIcon.acpRegistryIconUrl, dataSvg);
assert.strictEqual(resLocalWithIcon.acpRegistryAgentId, undefined);

const resLocalNoIcon = P6(
  {{ instanceId: 'custom', driverKind: 'acpRegistry' }},
  {{ providerInstances: {{ custom: {{ config: {{ source: 'local' }} }} }} }}
);
assert.strictEqual(resLocalNoIcon.acpRegistryIconUrl, undefined);

assert.strictEqual(BA(dataSvg), dataSvg);
assert.strictEqual(BA(cdnUrl), cdnUrl);
assert.strictEqual(BA('https://evil.example/icon.svg'), null);
assert.strictEqual(BA('data:text/html,<script>alert(1)</script>'), null);

function Wr(fn) {{ return fn(); }}
async function AC() {{ throw new Error('should not fetch data URLs'); }}
{p_main}
(async () => {{
  assert.strictEqual(await jC(dataSvg), dataSvg);
  assert.strictEqual(renderImg('f1', dataSvg).style, undefined);
  assert.deepStrictEqual(renderImg('f1', 'blob:abc').style, {{ filter: 'url(#f1)' }});
}})().catch(e => {{ console.error(e); process.exit(1); }});
"""
        subprocess.run([node, "-e", js], check=True)

    print("test-local-acp-icons: OK")


if __name__ == "__main__":
    main()
