"""Install a Nix-generated T3 Code theme file into ~/.t3/userdata/themes/.

T3's EnvironmentThemeService reads theme files with O_NOFOLLOW (rejecting
symlinks) and watches the themes directory live. Writing the generated JSON as
a regular file via atomic rename lets home-manager own the theme while keeping
T3's live reload working.
"""

import json
import os
import sys
import tempfile

if len(sys.argv) != 3:
    sys.exit("usage: t3code-theme.py <dest.json> <source.json>")

dest, src = sys.argv[1], sys.argv[2]

with open(src, "r", encoding="utf-8") as stream:
    theme = json.load(stream)

if not isinstance(theme, dict) or not theme.get("name") or not theme.get("colors"):
    sys.exit("t3code-theme: generated theme JSON is missing name or colors")

rendered = json.dumps(theme, indent=2) + "\n"

# Reject symlinks (T3 ignores them with O_NOFOLLOW) and skip rewriting when the
# regular file already holds the exact content.
try:
    st = os.lstat(dest)
    if not os.path.islink(dest):
        with open(dest, "r", encoding="utf-8") as stream:
            if stream.read() == rendered:
                sys.exit(0)
except FileNotFoundError:
    pass

folder = os.path.dirname(dest)
os.makedirs(folder, exist_ok=True)
fd, temporary = tempfile.mkstemp(dir=folder, prefix=".theme-")
with os.fdopen(fd, "w", encoding="utf-8") as stream:
    stream.write(rendered)
os.chmod(temporary, 0o644)
os.replace(temporary, dest)
