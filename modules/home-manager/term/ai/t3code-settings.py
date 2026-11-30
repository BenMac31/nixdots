"""Merge Nix-declared settings into T3 Code's settings.json.

T3 owns that file at runtime, so this reads it, folds in the provider instances
and theme defaults Nix declares (leaving every other key alone) and writes it
back only when something actually changed.
"""

import argparse
from datetime import datetime, timezone
import json
import os
import tempfile
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("path")
parser.add_argument("patch_path")
parser.add_argument("--pool-antigravity", action="store_true")
args = parser.parse_args()
path = args.path

with open(args.patch_path) as stream:
    patch = json.load(stream)

try:
    with open(path) as stream:
        settings = json.load(stream)
except FileNotFoundError:
    settings = {}

changed = False
now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

if "providerInstances" in patch:
    instances = settings.setdefault("providerInstances", {})
    for instance_id, wanted in patch["providerInstances"].items():
        instance = instances.setdefault(instance_id, {})
        config = instance.setdefault("config", {})
        for key in ("driver", "enabled"):
            if key not in wanted:
                continue
            value = wanted[key]
            if instance.get(key) != value:
                instance[key] = value
                changed = True
        for key, value in wanted.get("config", {}).items():
            if config.get(key) != value:
                config[key] = value
                changed = True

for key, set_at_key in (
    ("defaultTheme", "defaultThemeSetAt"),
    ("defaultAppearance", "defaultAppearanceSetAt"),
):
    if key in patch and settings.get(key) != patch[key]:
        settings[key] = patch[key]
        settings[set_at_key] = now_iso
        changed = True

if args.pool_antigravity:
    instances = settings.setdefault("providerInstances", {})
    config = instances["antigravity"]["config"]
    if not config.get("apiKey"):
        # T3 imports an inline value from its mode-0600 settings file into its
        # secret store. Leave its saved secret marker intact on later activations.
        key = os.environ.get("GRAPHIDE_POOL_KEY", "").strip()
        if not key:
            config_home = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
            key_file = os.environ.get("GRAPHIDE_POOL_KEY_FILE") or Path(config_home) / "graphide/pool-key"
            try:
                key = Path(key_file).read_text().strip()
            except (FileNotFoundError, PermissionError):
                pass
        if key:
            config["apiKey"] = key
            changed = True

if changed:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".settings-")
    with os.fdopen(fd, "w") as stream:
        json.dump(settings, stream, indent=2)
        stream.write("\n")
    os.replace(temporary, path)
