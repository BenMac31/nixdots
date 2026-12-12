{ config, lib, pkgs, ... }:

let
  cfg = config.telemetry;
  python = pkgs.python3;
  pythonToml = pkgs.python3.withPackages (ps: [ ps.tomlkit ]);
  pythonEvdev = pkgs.python3.withPackages (ps: [ ps.evdev ]);

  awDbPath = "${config.home.homeDirectory}/.local/share/activitywatch/aw-server-rust/sqlite.db";
  triageDbPath = "${config.home.homeDirectory}/.local/share/telemetry/triage.sqlite";
  mobileDbPath = "${config.home.homeDirectory}/.local/share/telemetry/mobile_cache.sqlite";
  hubTokenPath = "${config.xdg.configHome}/telemetry/hub-token";
  categoriesPath = "${config.xdg.configHome}/telemetry/categories.toml";
  goalsPath = "${config.xdg.configHome}/telemetry/goals.md";
  poolUrl = config.services.ai-pool.url or "http://xiaserver:8317";

  telemLibDir = pkgs.runCommand "telem-lib" { } ''
    mkdir -p $out
    cp ${./telem.py} $out/telem.py
    cp ${./triage.py} $out/triage.py
    cp ${./kpi_gate.py} $out/kpi_gate.py
    cp ${./thread_attention.py} $out/thread_attention.py
    cp ${./meds_pk.py} $out/meds_pk.py
    cp ${./mobile_sync.py} $out/mobile_sync.py
    cp ${./mobile_analytics.py} $out/mobile_analytics.py
    cp ${./wake_guard_client.py} $out/wake_guard_client.py
  '';

  checkinUrl = "https://xiaserver.prairiedog-galaxy.ts.net/checkin";

  telemPkg = pkgs.writeShellScriptBin "telem" ''
    export PYTHONPATH="${telemLibDir}''${PYTHONPATH:+:$PYTHONPATH}"
    export TELEM_AW_HOST="''${TELEM_AW_HOST:-127.0.0.1}"
    export TELEM_AW_PORT="''${TELEM_AW_PORT:-${toString cfg.port}}"
    export TELEM_AW_DB="''${TELEM_AW_DB:-${awDbPath}}"
    export TELEM_T3_DB="''${TELEM_T3_DB:-${cfg.t3StateDb}}"
    export TELEM_TRIAGE_DB="''${TELEM_TRIAGE_DB:-${triageDbPath}}"
    export TELEM_MOBILE_DB="''${TELEM_MOBILE_DB:-${mobileDbPath}}"
    export TELEM_HUB_URL="''${TELEM_HUB_URL:-${cfg.hubUrl}}"
    export TELEM_HUB_TOKEN_FILE="''${TELEM_HUB_TOKEN_FILE:-${hubTokenPath}}"
    export TELEM_CATEGORIES="''${TELEM_CATEGORIES:-${categoriesPath}}"
    export TELEM_GOALS="''${TELEM_GOALS:-${goalsPath}}"
    export TELEM_CHECKIN_URL="''${TELEM_CHECKIN_URL:-${checkinUrl}}"
    export TELEM_CODEX_BIN="''${TELEM_CODEX_BIN:-${config.home.profileDirectory}/bin/codex}"
    exec ${lib.getExe python} ${telemLibDir}/telem.py "$@"
  '';

  telemMcpPkg = pkgs.writeShellScriptBin "telem-mcp" ''
    export TELEM_BIN="${telemPkg}/bin/telem"
    exec ${lib.getExe python} ${./mcp_server.py} "$@"
  '';

  wakeGuardPkg = pkgs.writeShellScriptBin "wake-guard" ''
    export PYTHONPATH="${telemLibDir}''${PYTHONPATH:+:$PYTHONPATH}"
    export PATH="${pkgs.qrencode}/bin:${pkgs.coreutils}/bin:''${PATH:-/run/current-system/sw/bin}"
    export TELEM_AW_HOST="''${TELEM_AW_HOST:-127.0.0.1}"
    export TELEM_AW_PORT="''${TELEM_AW_PORT:-${toString cfg.port}}"
    export TELEM_HUB_URL="''${TELEM_HUB_URL:-${cfg.hubUrl}}"
    export TELEM_HUB_TOKEN_FILE="''${TELEM_HUB_TOKEN_FILE:-${hubTokenPath}}"
    exec ${lib.getExe python} ${telemLibDir}/wake_guard_client.py "$@"
  '';

  wakeQrPkg = pkgs.writeShellScriptBin "wake-qr" ''
    exec ${wakeGuardPkg}/bin/wake-guard qr "$@"
  '';

  t3PriorityPkg = pkgs.writeShellScriptBin "t3-priority" ''
    exec ${lib.getExe python} - "$@" <<'PY'
import json, os, sys, urllib.request

base = os.environ.get("T3_ATTENTION_URL", "http://127.0.0.1:5601").rstrip("/")
args = sys.argv[1:]
if not args or args[0] in ("-h", "--help"):
    print("Usage: t3-priority <critical|high|normal|clear|bg|status> [args...] [--thread ID]")
    sys.exit(0)

tid = os.environ.get("T3CODE_THREAD_ID", "").strip()
rest = []
i = 0
while i < len(args):
    if args[i] in ("--thread", "-t") and i + 1 < len(args):
        tid = args[i + 1].strip()
        i += 2
    else:
        rest.append(args[i])
        i += 1

cmd = rest[0].lower()
if cmd == "status":
    with urllib.request.urlopen(f"{base}/api/thread-attention/state", timeout=4) as r:
        data = json.loads(r.read().decode("utf-8"))
    if tid:
        print(json.dumps(data.get("attention", {}).get(tid, {}), indent=2))
    else:
        attn = data.get("attention", {})
        interesting = {k: v for k, v in attn.items() if v.get("priority") != "normal" or v.get("isBackground") or v.get("todo")}
        print(json.dumps(interesting, indent=2))
    sys.exit(0)

if not tid:
    sys.exit("t3-priority: pass --thread <id> or set $T3CODE_THREAD_ID")

payload = {"threadId": tid, "source": "manual"}
if cmd in ("critical", "crit"):
    payload["priority"] = "critical"
    if len(rest) > 1:
        payload["reason"] = " ".join(rest[1:])[:240]
elif cmd in ("clear", "clear_critical"):
    payload["priority"] = "clear_critical"
elif cmd in ("high", "normal"):
    payload["priority"] = cmd
elif cmd in ("bg", "background"):
    val = rest[1].lower() if len(rest) > 1 else "on"
    payload["background"] = val in ("1", "true", "on", "yes")
else:
    sys.exit(f"t3-priority: unknown command {cmd!r}")

req = urllib.request.Request(
    f"{base}/api/thread-attention/priority",
    data=json.dumps(payload).encode("utf-8"),
    headers={"Content-Type": "application/json", "Accept": "application/json"},
    method="POST",
)
with urllib.request.urlopen(req, timeout=4) as r:
    res = json.loads(r.read().decode("utf-8"))
res.pop("state", None)
print(json.dumps(res, indent=2))
PY
  '';

  telemMarkMenuPkg = pkgs.writeShellScriptBin "telem-mark-menu" ''
    set -euo pipefail
    choices=$(cat <<'EOF'
    meds adderall-ir 10mg
    meds adderall-ir 5mg
    meds adderall-ir 15mg
    meds adderall-ir 20mg
    meds adderall-xr 20mg
    meds vyvanse 30mg
    meds
    wake
    sleep
    caffeine espresso
    caffeine matcha
    caffeine none
    meal protein
    meal acidic
    meal fasted
    side-effect calm
    side-effect wired
    side-effect flat
    side-effect crash
    side-effect anxious
    p0
    outreach-manual +1
    outreach-manual +5
    walk
    stuck
    EOF
    )
    pick=$(printf '%s\n' "$choices" | ${pkgs.rofi}/bin/rofi -dmenu -i -p "telem mark (add @9:30am to backdate)" || true)
    pick=$(printf '%s' "$pick" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
    [ -z "$pick" ] && exit 0

    tag="''${pick%% *}"
    if [ "$pick" = "$tag" ]; then
      note=""
    else
      note="''${pick#* }"
    fi

    if [ "$tag" = "p0" ] && [ -z "$note" ]; then
      note=$(printf "" | ${pkgs.rofi}/bin/rofi -dmenu -p "Today's P0 deadline" || true)
      note=$(printf '%s' "$note" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
      [ -z "$note" ] && exit 0
    elif [ "$tag" = "meds" ] && [ -z "$note" ]; then
      note=$(printf "" | ${pkgs.rofi}/bin/rofi -dmenu -p "Drug + dose (e.g. adderall-ir 10mg @9:30am)" || true)
      note=$(printf '%s' "$note" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
      [ -z "$note" ] && exit 0
    elif [ "$tag" = "sleep" ] && [ -z "$note" ]; then
      note=$(printf "" | ${pkgs.rofi}/bin/rofi -dmenu -p "Sleep hours (e.g. 7.5h)" || true)
      note=$(printf '%s' "$note" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
      [ -z "$note" ] && exit 0
    fi

    # Optional inline backdate: "... @9:30am" or "... @13:40"
    at_arg=""
    if [[ "$note" =~ ^(.*)[[:space:]]+@([0-9][^[:space:]]*)$ ]]; then
      note=$(printf '%s' "''${BASH_REMATCH[1]}" | sed 's/[[:space:]]*$//')
      at_arg="''${BASH_REMATCH[2]}"
    fi

    cmd=(${telemPkg}/bin/telem mark "$tag")
    [ -n "$note" ] && cmd+=("$note")
    [ -n "$at_arg" ] && cmd+=(--at "$at_arg")
    out=$("''${cmd[@]}")
    ${pkgs.libnotify}/bin/notify-send -a "telem" "Telemetry Marker" "$out"
  '';

  enricherBin = pkgs.writeShellScript "telemetry-enricher" ''
    export PYTHONPATH="${telemLibDir}''${PYTHONPATH:+:$PYTHONPATH}"
    export TELEM_T3_DB="''${TELEM_T3_DB:-${cfg.t3StateDb}}"
    export TELEM_TRIAGE_DB="''${TELEM_TRIAGE_DB:-${triageDbPath}}"
    export TELEM_MOBILE_DB="''${TELEM_MOBILE_DB:-${mobileDbPath}}"
    export TELEM_HUB_URL="''${TELEM_HUB_URL:-${cfg.hubUrl}}"
    export TELEM_HUB_TOKEN_FILE="''${TELEM_HUB_TOKEN_FILE:-${hubTokenPath}}"
    export TELEM_GOALS="''${TELEM_GOALS:-${goalsPath}}"
    export TELEM_CHECKIN_URL="''${TELEM_CHECKIN_URL:-${checkinUrl}}"
    export TELEM_CODEX_BIN="''${TELEM_CODEX_BIN:-${config.home.profileDirectory}/bin/codex}"
    export PATH="${config.home.profileDirectory}/bin:${pkgs.coreutils}/bin:''${PATH:-/run/current-system/sw/bin}"
    exec ${lib.getExe python} ${./enricher.py} \
      --host 127.0.0.1 \
      --port ${toString cfg.port} \
      --proxy-port ${toString cfg.proxyPort} \
      --interval 3 \
      --t3-db ${lib.escapeShellArg cfg.t3StateDb} \
      --pomodoro-state ${lib.escapeShellArg cfg.pomodoroStateFile} \
      --pactl ${pkgs.pulseaudio}/bin/pactl \
      --playerctl ${pkgs.playerctl}/bin/playerctl \
      --pgrep ${pkgs.procps}/bin/pgrep \
      --hyprctl ${pkgs.hyprland}/bin/hyprctl \
      --dbus-monitor ${pkgs.dbus}/bin/dbus-monitor \
      --nmcli ${pkgs.networkmanager}/bin/nmcli
  '';

  inputWatcherBin = pkgs.writeShellScript "telemetry-input-watcher" ''
    exec ${lib.getExe pythonEvdev} ${./input_watcher.py} \
      --host 127.0.0.1 \
      --port ${toString cfg.port} \
      --bucket-seconds 5 \
      --reading-grace 20 \
      --idle-threshold 25
  '';
in
{
  options.telemetry = {
    enable = lib.mkEnableOption "local personal ADHD telemetry v2 (ActivityWatch, T3 hook, evdev cadence, enrichers, goal-aware triage, and MCP server)";
    port = lib.mkOption {
      type = lib.types.port;
      default = 5600;
      description = "Loopback port for aw-server-rust.";
    };
    proxyPort = lib.mkOption {
      type = lib.types.port;
      default = 5601;
      description = "Loopback-only CORS forwarder port for T3 Code renderer telemetry hook.";
    };
    idleTimeoutSeconds = lib.mkOption {
      type = lib.types.ints.positive;
      default = 180;
      description = "Seconds of inactivity before awatcher marks the user AFK.";
    };
    pollWindowSeconds = lib.mkOption {
      type = lib.types.ints.positive;
      default = 1;
      description = "Polling interval for active window heartbeats in seconds.";
    };
    pollIdleSeconds = lib.mkOption {
      type = lib.types.ints.positive;
      default = 5;
      description = "Polling interval for idle/AFK heartbeats in seconds.";
    };
    inputCadence = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Run zero-PII evdev input cadence watcher (requires input group membership).";
    };
    t3StateDb = lib.mkOption {
      type = lib.types.str;
      default = "${config.home.homeDirectory}/.t3/userdata/statev2.sqlite";
      description = "Path to T3 Code SQLite state database (read-only access).";
    };
    pomodoroStateFile = lib.mkOption {
      type = lib.types.str;
      default = "${config.home.homeDirectory}/.local/state/graphide-shell/pomodoro.json";
      description = "Path to graphide-shell Pomodoro state JSON file.";
    };
    browserExtension = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Install aw-watcher-web in Brave and LibreWolf via browser.extensions.";
    };
    wireMcp = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Register telem-mcp in Claude, Codex, and Antigravity MCP configs on activation.";
    };
    hubUrl = lib.mkOption {
      type = lib.types.str;
      default = "https://ben-comms-hub.prairiedog-galaxy.ts.net:8785";
      description = "Tailnet-only URL of the personal mobile and location telemetry ingest hub.";
    };
  };

  config = lib.mkIf (config.desktop.enable && cfg.enable) {
    home.packages = [
      pkgs.aw-server-rust
      pkgs.awatcher
      pkgs.qrencode
      telemPkg
      telemMcpPkg
      telemMarkMenuPkg
      wakeGuardPkg
      wakeQrPkg
      t3PriorityPkg
    ];

    browser.extensions = lib.mkIf (config.browser.enable && cfg.browserExtension) {
      aw-watcher-web = {
        firefox = {
          slug = "aw-watcher-web";
          id = "{ef87d84c-2127-493f-b952-5b4e744245bc}";
        };
        chromium = "nglaklhklhcoonedhgnpgddginnjdadi";
      };
    };

    systemd.user.services.aw-server = {
      Unit = {
        Description = "ActivityWatch Rust server (local personal telemetry store)";
        PartOf = [ "graphical-session.target" ];
        After = [ "graphical-session.target" ];
      };
      Service = {
        ExecStartPre = "${pkgs.coreutils}/bin/mkdir -p ${config.home.homeDirectory}/.local/share/activitywatch/aw-server-rust";
        ExecStart = "${pkgs.aw-server-rust}/bin/aw-server --host 127.0.0.1 --port ${toString cfg.port} --dbpath ${awDbPath} --no-legacy-import";
        Restart = "on-failure";
        RestartSec = 3;
      };
      Install = {
        WantedBy = [ "graphical-session.target" ];
      };
    };

    systemd.user.services.awatcher = {
      Unit = {
        Description = "ActivityWatch Wayland/Hyprland window and idle watcher";
        PartOf = [ "graphical-session.target" ];
        After = [ "graphical-session.target" "aw-server.service" ];
        Wants = [ "aw-server.service" ];
      };
      Service = {
        ExecStart = "${pkgs.awatcher}/bin/awatcher --host 127.0.0.1 --port ${toString cfg.port} --idle-timeout ${toString cfg.idleTimeoutSeconds} --poll-time-window ${toString cfg.pollWindowSeconds} --poll-time-idle ${toString cfg.pollIdleSeconds}";
        Restart = "on-failure";
        RestartSec = 5;
      };
      Install = {
        WantedBy = [ "graphical-session.target" ];
      };
    };

    systemd.user.services.telemetry-enricher = {
      Unit = {
        Description = "Personal telemetry enricher (lock/sleep, calls/media, terminal CWD, Pomodoro, T3 Code, CORS forwarder)";
        PartOf = [ "graphical-session.target" ];
        After = [ "graphical-session.target" "aw-server.service" ];
        Wants = [ "aw-server.service" ];
      };
      Service = {
        ExecStart = "${enricherBin}";
        Restart = "on-failure";
        RestartSec = 5;
      };
      Install = {
        WantedBy = [ "graphical-session.target" ];
      };
    };

    systemd.user.services.telemetry-input-watcher = lib.mkIf cfg.inputCadence {
      Unit = {
        Description = "Zero-PII evdev input cadence watcher for personal telemetry";
        PartOf = [ "graphical-session.target" ];
        After = [ "graphical-session.target" "aw-server.service" ];
        Wants = [ "aw-server.service" ];
      };
      Service = {
        ExecStart = "${inputWatcherBin}";
        Restart = "on-failure";
        RestartSec = 5;
      };
      Install = {
        WantedBy = [ "graphical-session.target" ];
      };
    };

    # Seed editable categories/goals files once (upgrading an untouched v1 categories seed)
    # and register telem-mcp across Claude, Codex, and Antigravity configs.
    home.activation.telemetrySetup = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
      if [ -z "''${DRY_RUN:-}" ]; then
        mkdir -p "${config.xdg.configHome}/telemetry" "${config.home.homeDirectory}/.local/share/telemetry"
        if [ ! -e "${categoriesPath}" ] || ${pkgs.gnugrep}/bin/grep -q '^# Personal telemetry category rules for `telem`\.$' "${categoriesPath}"; then
          cp ${./categories.toml} "${categoriesPath}"
          chmod 644 "${categoriesPath}"
        fi
        if [ ! -e "${goalsPath}" ]; then
          cp ${./goals.md} "${goalsPath}"
          chmod 644 "${goalsPath}"
        fi
        mkdir -p "${config.home.homeDirectory}/.agents/skills/daily-review"
        cp ${./skills/daily-review/SKILL.md} "${config.home.homeDirectory}/.agents/skills/daily-review/SKILL.md"
        chmod 644 "${config.home.homeDirectory}/.agents/skills/daily-review/SKILL.md"
        if [ -d "${config.home.homeDirectory}/.claude/skills" ]; then
          ln -sfn "../../.agents/skills/daily-review" "${config.home.homeDirectory}/.claude/skills/daily-review"
        fi
        if [ -d "${config.home.homeDirectory}/.codex/skills" ]; then
          mkdir -p "${config.home.homeDirectory}/.codex/skills/daily-review"
          cp ${./skills/daily-review/SKILL.md} "${config.home.homeDirectory}/.codex/skills/daily-review/SKILL.md"
          chmod 644 "${config.home.homeDirectory}/.codex/skills/daily-review/SKILL.md"
        fi
        ${lib.optionalString cfg.wireMcp ''
          run ${lib.getExe pythonToml} ${./wire-mcp.py} "${config.home.profileDirectory}/bin/telem-mcp"
        ''}
      fi
    '';
  };
}
