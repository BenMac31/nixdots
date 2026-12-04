#!/usr/bin/env python3
"""Build-time verification for telemetry-hook.js and inject-telemetry.py."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import re
import subprocess
import sys
import tempfile


def load_module(path: str, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    if len(sys.argv) != 4:
        print("usage: test-telemetry-hook.py <inject-telemetry.py> <telemetry-hook.js> <inject-vim.py>", file=sys.stderr)
        return 2
    inject_script, hook_path, vim_helper = sys.argv[1], sys.argv[2], sys.argv[3]

    js = Path(hook_path).read_text(encoding="utf-8")
    assert "</script" not in js, "telemetry-hook.js must not contain </script"
    assert "t3code:telemetry-hook" in js, "missing opt-out localStorage toggle"
    assert "aw-watcher-t3-activity_" in js, "missing ActivityWatch bucket prefix"
    assert "JSON.stringify([payload])" in js, "aw-server-rust /events endpoint requires a JSON array"
    assert "THREAD_RE" in js and "allUuids.length >= 2" in js, "missing /$environmentId/$threadId route extraction"

    # Privacy guard: ensure zero keylogging patterns in hook code.
    forbidden = [
        r"\bev\.key\b",
        r"\bev\.code\b",
        r"\bevent\.key\b",
        r"\bevent\.code\b",
        r"\bclipboardData\.getData\b",
    ]
    for pat in forbidden:
        assert not re.search(pat, js), f"privacy violation: forbidden pattern {pat} in telemetry-hook.js"

    # Synthetic mini-asar injection round-trip test.
    helpers = load_module(vim_helper, "inject_vim")
    orig_html = b'<!doctype html><html><head><script type="module" src="/main.js"></script></head><body></body></html>'
    header = {
        "files": {
            "apps": {
                "files": {
                    "server": {
                        "files": {
                            "dist": {
                                "files": {
                                    "client": {
                                        "files": {
                                            "index.html": {"offset": "0", "size": len(orig_html)}
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    with tempfile.TemporaryDirectory() as td:
        asar = Path(td) / "app.asar"
        asar.write_bytes(helpers.write_header(header) + orig_html)
        res = subprocess.run(
            [sys.executable, inject_script, str(asar), hook_path, vim_helper],
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0, f"inject-telemetry failed: {res.stderr}"
        buf = asar.read_bytes()
        h2, _, start2 = helpers.read_header(buf)
        it = helpers.entry(h2, ("apps", "server", "dist", "client", "index.html"))
        patched = buf[start2 + int(it["offset"]):start2 + int(it["offset"]) + int(it["size"])].decode("utf-8")
        assert 'id="t3code-telemetry-hook"' in patched
        assert '<script type="module"' in patched
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
