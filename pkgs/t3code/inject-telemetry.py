#!/usr/bin/env python3
"""Inline the zero-keylogging telemetry hook into T3 Code's renderer HTML inside app.asar."""

from __future__ import annotations

import importlib.util
import sys


MARKER = "t3code-telemetry-hook"
TARGET = ("apps", "server", "dist", "client", "index.html")
ANCHOR = '<script type="module"'


def die(msg: str) -> None:
    sys.stderr.write(f"inject-telemetry: {msg}\n")
    raise SystemExit(1)


def load_asar_helpers(inject_vim_path: str):
    spec = importlib.util.spec_from_file_location("inject_vim", inject_vim_path)
    if spec is None or spec.loader is None:
        die(f"cannot load {inject_vim_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    if len(sys.argv) != 4:
        die("usage: inject-telemetry.py <app.asar> <telemetry-hook.js> <inject-vim.py>")
    asar_path, hook_path, helper_path = sys.argv[1], sys.argv[2], sys.argv[3]
    helpers = load_asar_helpers(helper_path)

    with open(hook_path, "rb") as fh:
        plugin = fh.read().decode("utf-8")
    if "</script" in plugin:
        die("telemetry-hook.js contains a closing script tag and cannot be inlined")

    with open(asar_path, "rb") as fh:
        buf = fh.read()

    header, _, payload_start = helpers.read_header(buf)
    item = helpers.entry(header, TARGET)
    if "offset" not in item or "size" not in item:
        die("index.html entry has no offset/size")

    off = payload_start + int(item["offset"])
    size = int(item["size"])
    html = buf[off:off + size].decode("utf-8")

    if MARKER in html:
        die("app.asar already has telemetry hook")
    if ANCHOR not in html:
        die(f"renderer html has no {ANCHOR!r} anchor")

    tag = (
        f'<script id="{MARKER}">\n'
        f"/* injected by nixos/pkgs/t3code */\n"
        f"{plugin}\n"
        f"</script>\n    "
    )
    patched = html.replace(ANCHOR, tag + ANCHOR, 1).encode("utf-8")
    payload = helpers.patch(
        buf,
        payload_start,
        item,
        patched,
        f"telemetry hook inlined ({len(plugin)} bytes of js, html {size} -> {len(patched)})",
    )
    out = helpers.write_header(header) + payload
    with open(asar_path, "wb") as fh:
        fh.write(out)

    header2, _, start2 = helpers.read_header(out)
    it2 = helpers.entry(header2, TARGET)
    got = out[start2 + int(it2["offset"]):start2 + int(it2["offset"]) + int(it2["size"])]
    if got != patched or MARKER not in got.decode("utf-8"):
        die("verification failed: patched entry does not read back cleanly")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
