#!/usr/bin/env python3
"""Patch T3 Code's sidebar thread ordering from LIFO to FIFO inside app.asar.

Stock T3 Code sorts the active inbox (and working/boring-sidebar lists) newest
first: every thread that finishes working or returns from the Working section
jumps to the top of the inbox (LIFO), pushing older waiting threads down.

This patches the two renderer asset modules in place inside app.asar (same
append-and-repoint strategy as inject-vim.py, keeping app.asar.unpacked flags
and every other entry untouched):

  1. Sidebar.logic-*.js: flips the timestamp-map comparator used by the
     Working-shelf inbox sort and the Working/boring-sidebar sort from
     descending (newest first) to ascending (oldest first, FIFO).
  2. entities-*.js: flips the synthetic fallback activeOrderKey (used when the
     Working section is disabled and a thread has no manual drag order) from
     descending (max - ts) to ascending (ts), while preserving explicit
     activeOrderKey values from drag-and-drop.

Pinned (manual order), Snoozed (soonest waking first), and Settled (most
recently settled first) keep their stock order.

Runtime escape hatch: localStorage['t3code:sidebar-fifo'] = 'off' restores
stock LIFO ordering without a rebuild.

Fails loudly if either asset or pattern is missing or ambiguous, so an upstream
T3 release that reworks sidebar sorting stops the build instead of silently
shipping an unpatched bundle.
"""

import hashlib
import json
import re
import struct
import sys

MARKER = "t3code-fifo-sidebar"
ASSETS_DIR = ("apps", "server", "dist", "client", "assets")

SIDEBAR_SORT_RE = re.compile(
    r"function (?P<fn>[A-Za-z_$][\w$]*)\((?P<arr>[A-Za-z_$][\w$]*),(?P<map>[A-Za-z_$][\w$]*)\)\{"
    r"return\[\.\.\.(?P=arr)\]\.sort\(\((?P<a>[A-Za-z_$][\w$]*),(?P<b>[A-Za-z_$][\w$]*)\)=>"
    r"(?P=map)\.get\((?P=b)\)-(?P=map)\.get\((?P=a)\)"
    r"\|\|(?P=a)\.id\.localeCompare\((?P=b)\.id\)"
    r"\|\|(?P=a)\.environmentId\.localeCompare\((?P=b)\.environmentId\)\)\}"
)

ACTIVE_ORDER_KEY_RE = re.compile(
    r"function (?P<fn>[A-Za-z_$][\w$]*)\((?P<thrd>[A-Za-z_$][\w$]*)\)\{"
    r"if\((?P=thrd)\.activeOrderKey!=null\)return (?P=thrd)\.activeOrderKey;"
    r"let (?P<val>[A-Za-z_$][\w$]*)=(?P<max>[A-Za-z_$][\w$]*)-Math\.min\(Math\.max\((?P<ts>[A-Za-z_$][\w$]*)\((?P=thrd)\),0\),(?P=max)\),"
)


def die(msg):
    sys.stderr.write("patch-fifo-sidebar: %s\n" % msg)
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


def patch_sidebar_logic(src):
    if MARKER in src:
        die("Sidebar.logic is already patched")
    matches = list(SIDEBAR_SORT_RE.finditer(src))
    if len(matches) != 1:
        die("expected 1 sidebar sort comparator in Sidebar.logic, found %d" % len(matches))
    m = matches[0]
    fn, arr, mp, a, b = m.group("fn", "arr", "map", "a", "b")
    replacement = (
        f"/* {MARKER} */function {fn}({arr},{mp}){{"
        f"let __t3fifoOff=typeof localStorage<`u`&&localStorage.getItem(`t3code:sidebar-fifo`)===`off`;"
        f"return[...{arr}].sort(({a},{b})=>"
        f"(__t3fifoOff?{mp}.get({b})-{mp}.get({a}):{mp}.get({a})-{mp}.get({b}))"
        f"||{a}.id.localeCompare({b}.id)"
        f"||{a}.environmentId.localeCompare({b}.environmentId))}}"
    )
    return src[:m.start()] + replacement + src[m.end():]


def patch_entities(src):
    if MARKER in src:
        die("entities bundle is already patched")
    matches = list(ACTIVE_ORDER_KEY_RE.finditer(src))
    if len(matches) != 1:
        die("expected 1 activeOrderKey fallback in entities bundle, found %d" % len(matches))
    m = matches[0]
    fn, thrd, val, mx, ts = m.group("fn", "thrd", "val", "max", "ts")
    replacement = (
        f"/* {MARKER} */function {fn}({thrd}){{"
        f"if({thrd}.activeOrderKey!=null)return {thrd}.activeOrderKey;"
        f"let __t3ts=Math.min(Math.max({ts}({thrd}),0),{mx}),"
        f"{val}=typeof localStorage<`u`&&localStorage.getItem(`t3code:sidebar-fifo`)===`off`?{mx}-__t3ts:__t3ts,"
    )
    return src[:m.start()] + replacement + src[m.end():]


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
        die("usage: patch-fifo-sidebar.py <app.asar>")
    asar_path = sys.argv[1]

    with open(asar_path, "rb") as fh:
        buf = fh.read()

    header, _, payload_start = read_header(buf)
    files = assets_dir(header)
    sidebar_name, sidebar_item = find_asset(files, "Sidebar.logic-")
    entities_name, entities_item = find_asset(files, "entities-")

    payload = buf[payload_start:]

    s_off, s_size = int(sidebar_item["offset"]), int(sidebar_item["size"])
    sidebar_src = payload[s_off:s_off + s_size].decode("utf-8")
    sidebar_patched = patch_sidebar_logic(sidebar_src).encode("utf-8")

    e_off, e_size = int(entities_item["offset"]), int(entities_item["size"])
    entities_src = payload[e_off:e_off + e_size].decode("utf-8")
    entities_patched = patch_entities(entities_src).encode("utf-8")

    payload = payload_patch(payload, sidebar_item, sidebar_patched)
    payload = payload_patch(payload, entities_item, entities_patched)

    out = write_header(header) + payload
    with open(asar_path, "wb") as fh:
        fh.write(out)

    # Verify both patched entries read back intact.
    header2, _, start2 = read_header(out)
    files2 = assets_dir(header2)
    for name, expected in ((sidebar_name, sidebar_patched), (entities_name, entities_patched)):
        it = files2[name]
        at = start2 + int(it["offset"])
        got = out[at:at + int(it["size"])]
        if got != expected:
            die("verification failed: %s does not read back" % name)
        if MARKER not in got.decode("utf-8"):
            die("verification failed: marker missing from %s" % name)

    sys.stderr.write(
        "patch-fifo-sidebar: patched %s (%d -> %d bytes) and %s (%d -> %d bytes)\n"
        % (sidebar_name, s_size, len(sidebar_patched), entities_name, e_size, len(entities_patched))
    )


if __name__ == "__main__":
    main()
