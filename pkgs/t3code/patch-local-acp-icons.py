#!/usr/bin/env python3
"""Allow local ACP provider instances in T3 Code to supply custom icons.

Stock T3 Code drops `config.registryIconUrl` whenever an `acpRegistry`
instance has `source === "local"`, restricts ACP icon URLs to the upstream
ACP registry CDN host, and tints all ACP icons monochrome via an SVG filter.

This patches the three renderer asset modules in place inside app.asar (same
append-and-repoint strategy as patch-fifo-sidebar.py, keeping app.asar.unpacked
flags and every other entry untouched):

  1. utils-*.js: preserve `config.registryIconUrl` on `source === "local"`
     ACP instances instead of clearing `acpRegistryIconUrl`.
  2. network-*.js: accept bounded inline `data:image/(svg+xml|png|webp)` URIs
     in the ACP icon URL validator alongside the upstream registry CDN.
  3. main-*.js: skip the network/CacheStorage fetch and the monochrome tint
     filter for inline `data:` icons so custom color SVG/PNG logos render
     directly and cleanly.

Fails loudly if any asset or pattern is missing or ambiguous, so an upstream
T3 release that reworks ACP icon handling stops the build instead of silently
shipping an unpatched bundle.
"""

import hashlib
import json
import re
import struct
import sys

MARKER = "t3code-local-acp-icons"
ASSETS_DIR = ("apps", "server", "dist", "client", "assets")

LOCAL_ICON_CLEAR_RE = re.compile(
    r"if\((?P<cfg>[A-Za-z_$][\w$]*)\?\.source===`local`\)"
    r"return\{\.\.\.(?P<entry>[A-Za-z_$][\w$]*),acpRegistryAgentId:void 0,acpRegistryIconUrl:void 0\};"
)

ICON_URL_VALIDATOR_RE = re.compile(
    r"function (?P<fn>[A-Za-z_$][\w$]*)\((?P<arg>[A-Za-z_$][\w$]*)\)\{"
    r"if\(!(?P=arg)\)return null;"
    r"try\{let (?P<u>[A-Za-z_$][\w$]*)=new URL\((?P=arg)\);"
    r"return (?P=u)\.protocol!==`https:`\|\|(?P=u)\.hostname!==(?P<host>[A-Za-z_$][\w$]*)"
    r"\|\|(?P=u)\.port!==``\|\|(?P=u)\.username!==``\|\|(?P=u)\.password!==``\?null:(?P=u)\.href\}"
    r"catch\{return null\}\}"
)

ICON_IMG_FILTER_RE = re.compile(
    r"style:\{filter:`url\(#\$\{(?P<fid>[A-Za-z_$][\w$]*)\}\)`\},"
    r"decoding:`async`,referrerPolicy:`no-referrer`,src:(?P<src>[A-Za-z_$][\w$]*),"
)

ICON_FETCH_ATOM_RE = re.compile(
    r"Wr\(\(\)=>(?P<fetch>[A-Za-z_$][\w$]*)\((?P<url>[A-Za-z_$][\w$]*)\)\.then\("
)


def die(msg):
    sys.stderr.write("patch-local-acp-icons: %s\n" % msg)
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


def find_matching_asset(files, body, prefix, pattern):
    candidates = [
        (name, item)
        for name, item in files.items()
        if name.startswith(prefix) and name.endswith(".js") and "files" not in item
    ]
    if not candidates:
        die("no asset matching %s*.js" % prefix)
    matched = []
    for name, item in candidates:
        if "offset" not in item or "size" not in item:
            continue
        offset = int(item["offset"])
        size = int(item["size"])
        raw = bytes(body[offset:offset + size]).decode("utf-8")
        if pattern.search(raw):
            matched.append((name, item, raw))
    if len(matched) != 1:
        die("expected 1 asset matching %s*.js with target pattern, found %d (%s)" % (
            prefix, len(matched), ", ".join(name for name, _, _ in matched)
        ))
    return matched[0]


def patch_utils(text):
    if MARKER in text:
        die("utils-*.js already patched")
    matches = list(LOCAL_ICON_CLEAR_RE.finditer(text))
    if len(matches) != 1:
        die("expected 1 local ACP icon clear guard in utils-*.js, found %d" % len(matches))
    m = matches[0]
    cfg = m.group("cfg")
    entry = m.group("entry")
    replacement = (
        f"if({cfg}?.source===`local`){{"
        f"let __t3i={cfg}?.registryIconUrl;"
        f"return{{...{entry},acpRegistryAgentId:void 0,"
        f"acpRegistryIconUrl:typeof __t3i==`string`&&__t3i.trim()?__t3i.trim():void 0}}"
        f"}}"
    )
    out = text[:m.start()] + replacement + text[m.end():]
    return out + f"\n;/* {MARKER}: preserve registryIconUrl on local ACP providers */\n"


def patch_network(text):
    if MARKER in text:
        die("network-*.js already patched")
    matches = list(ICON_URL_VALIDATOR_RE.finditer(text))
    if len(matches) != 1:
        die("expected 1 ACP icon URL validator in network-*.js, found %d" % len(matches))
    m = matches[0]
    fn = m.group("fn")
    arg = m.group("arg")
    u = m.group("u")
    host = m.group("host")
    replacement = (
        f"function {fn}({arg}){{"
        f"if(!{arg})return null;"
        f"if(typeof {arg}==`string`&&{arg}.length<=65536&&"
        f"/^data:image\\/(?:svg\\+xml|png|webp)(?:;(?:charset=)?utf-?8)?(?:;base64)?,/i.test({arg}))"
        f"return {arg};"
        f"try{{let {u}=new URL({arg});"
        f"return {u}.protocol!==`https:`||{u}.hostname!=={host}"
        f"||{u}.port!==``||{u}.username!==``||{u}.password!==``?null:{u}.href}}"
        f"catch{{return null}}}}"
    )
    out = text[:m.start()] + replacement + text[m.end():]
    return out + f"\n;/* {MARKER}: allow inline data:image ACP provider icons */\n"


def patch_main(text):
    if MARKER in text:
        die("main-*.js already patched")

    fetch_matches = list(ICON_FETCH_ATOM_RE.finditer(text))
    if len(fetch_matches) != 1:
        die("expected 1 ACP icon fetch atom in main-*.js, found %d" % len(fetch_matches))
    fm = fetch_matches[0]
    fetch_fn = fm.group("fetch")
    url_var = fm.group("url")
    fetch_replacement = (
        f"Wr(()=>typeof {url_var}==`string`&&{url_var}.startsWith(`data:`)?"
        f"Promise.resolve({url_var}):{fetch_fn}({url_var}).then("
    )
    text = text[:fm.start()] + fetch_replacement + text[fm.end():]

    img_matches = list(ICON_IMG_FILTER_RE.finditer(text))
    if len(img_matches) != 1:
        die("expected 1 ACP icon img filter in main-*.js, found %d" % len(img_matches))
    im = img_matches[0]
    fid = im.group("fid")
    src = im.group("src")
    img_replacement = (
        f"style:typeof {src}==`string`&&{src}.startsWith(`data:`)?void 0:"
        f"{{filter:`url(#${{{fid}}})`}},"
        f"decoding:`async`,referrerPolicy:`no-referrer`,src:{src},"
    )
    text = text[:im.start()] + img_replacement + text[im.end():]
    return text + f"\n;/* {MARKER}: render inline data:image ACP icons directly in full color */\n"


def update_integrity(entry, data):
    integrity = entry.get("integrity")
    if not isinstance(integrity, dict):
        return
    block_size = integrity.get("blockSize") or 4 * 1024 * 1024
    integrity["algorithm"] = "SHA256"
    integrity["hash"] = hashlib.sha256(data).hexdigest()
    integrity["blocks"] = [
        hashlib.sha256(data[i:i + block_size]).hexdigest()
        for i in range(0, len(data), block_size)
    ] or [hashlib.sha256(b"").hexdigest()]


def replace_entry(header, body, item, new_bytes):
    old_size = int(item["size"])
    new_offset = len(body)
    body.extend(new_bytes)
    item["offset"] = str(new_offset)
    item["size"] = len(new_bytes)
    update_integrity(item, new_bytes)
    return old_size, len(new_bytes)


def main():
    if len(sys.argv) != 2:
        die("usage: patch-local-acp-icons.py <app.asar>")
    asar_path = sys.argv[1]
    with open(asar_path, "rb") as fh:
        buf = fh.read()
    header, _, body_start = read_header(buf)
    body = bytearray(buf[body_start:])
    files = assets_dir(header)

    targets = [
        ("utils-", LOCAL_ICON_CLEAR_RE, patch_utils),
        ("network-", ICON_URL_VALIDATOR_RE, patch_network),
        ("main-", ICON_IMG_FILTER_RE, patch_main),
    ]
    for prefix, pattern, patcher in targets:
        name, item, raw = find_matching_asset(files, body, prefix, pattern)
        patched = patcher(raw).encode("utf-8")
        old_n, new_n = replace_entry(header, body, item, patched)
        print(f"patch-local-acp-icons: patched {name} ({old_n} -> {new_n} bytes)")

    with open(asar_path, "wb") as fh:
        fh.write(write_header(header))
        fh.write(body)


if __name__ == "__main__":
    main()
