#!/usr/bin/env python3
"""Inline thread-attention.js into T3 Code's renderer HTML inside app.asar.

Uses the exact append-and-repoint strategy as inject-vim.py / inject-telemetry.py
so app.asar.unpacked flags and every other entry stay byte-identical.
"""

import runpy
import sys

MARKER = "t3code-thread-attention"
TARGET = ("apps", "server", "dist", "client", "index.html")
ANCHOR = '<script type="module"'


def die(msg):
    sys.stderr.write("inject-attention: %s\n" % msg)
    raise SystemExit(1)


def patch_html(html, script_src):
    if MARKER in html:
        die("renderer html is already patched with %s" % MARKER)
    if ANCHOR not in html:
        die("renderer html has no %r anchor; T3's entry point changed" % ANCHOR)
    if "</script" in script_src.lower():
        die("thread-attention.js contains a literal </script> closing tag")
    tag = (
        '<script id="%s">\n'
        "/* injected by nixos/pkgs/t3code */\n"
        "%s\n"
        "</script>\n    "
    ) % (MARKER, script_src)
    return html.replace(ANCHOR, tag + ANCHOR, 1)


def main():
    if len(sys.argv) != 4:
        die("usage: inject-attention.py <app.asar> <thread-attention.js> <inject-vim.py>")
    asar_path, js_path, helpers_path = sys.argv[1:4]

    helpers = runpy.run_path(helpers_path)
    read_header = helpers["read_header"]
    write_header = helpers["write_header"]
    entry = helpers["entry"]
    patch_entry = helpers["patch"]

    with open(js_path, "r", encoding="utf-8") as fh:
        js_src = fh.read()
    with open(asar_path, "rb") as fh:
        buf = fh.read()

    header, _, payload_start = read_header(buf)
    item = entry(header, TARGET)
    at = payload_start + int(item["offset"])
    html = buf[at : at + int(item["size"])].decode("utf-8")
    patched = patch_html(html, js_src).encode("utf-8")

    payload = patch_entry(buf, payload_start, item, patched, "index.html")
    out = write_header(header) + payload
    with open(asar_path, "wb") as fh:
        fh.write(out)

    header2, _, start2 = read_header(out)
    it2 = entry(header2, TARGET)
    at2 = start2 + int(it2["offset"])
    got = out[at2 : at2 + int(it2["size"])]
    if got != patched or MARKER not in got.decode("utf-8"):
        die("verification failed after patching index.html")

    sys.stderr.write(
        "inject-attention: inlined %s (%d -> %d bytes)\n"
        % (js_path, len(html.encode("utf-8")), len(patched))
    )


if __name__ == "__main__":
    main()
