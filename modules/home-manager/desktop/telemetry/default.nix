{ config, lib, pkgs, ... }:

let
  cfg = config.telemetry;
  python = pkgs.python3;
  pythonToml = pkgs.python3.withPackages (ps: [ ps.tomlkit ]);

  awDbPath = "${config.home.homeDirectory}/.local/share/activitywatch/aw-server-rust/sqlite.db";
  categoriesPath = "${config.xdg.configHome}/telemetry/categories.toml";

  telemPkg = pkgs.writeShellScriptBin "telem" ''
    export TELEM_AW_HOST="''${TELEM_AW_HOST:-127.0.0.1}"
    export TELEM_AW_PORT="''${TELEM_AW_PORT:-${toString cfg.port}}"
    export TELEM_AW_DB="''${TELEM_AW_DB:-${awDbPath}}"
    export TELEM_T3_DB="''${TELEM_T3_DB:-${cfg.t3StateDb}}"
    export TELEM_CATEGORIES="''${TELEM_CATEGORIES:-${categoriesPath}}"
    exec ${lib.getExe python} ${./telem.py} "$@"
  '';

  telemMcpPkg = pkgs.writeShellScriptBin "telem-mcp" ''
    export TELEM_BIN="${telemPkg}/bin/telem"
    exec ${lib.getExe python} ${./mcp_server.py} "$@"
  '';

  enricherBin = pkgs.writeShellScript "telemetry-enricher" ''
    exec ${lib.getExe python} ${./enricher.py} \
      --host 127.0.0.1 \
      --port ${toString cfg.port} \
      --interval 5 \
      --t3-db ${lib.escapeShellArg cfg.t3StateDb} \
      --pomodoro-state ${lib.escapeShellArg cfg.pomodoroStateFile} \
      --pactl ${pkgs.pulseaudio}/bin/pactl \
      --playerctl ${pkgs.playerctl}/bin/playerctl \
      --pgrep ${pkgs.procps}/bin/pgrep \
      --dbus-monitor ${pkgs.dbus}/bin/dbus-monitor
  '';
in
{
  options.telemetry = {
    enable = lib.mkEnableOption "local personal ADHD telemetry (ActivityWatch, enrichers, T3 Code metrics, and MCP server)";
    port = lib.mkOption {
      type = lib.types.port;
      default = 5600;
      description = "Loopback port for aw-server-rust.";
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
  };

  config = lib.mkIf (config.desktop.enable && cfg.enable) {
    home.packages = [
      pkgs.aw-server-rust
      pkgs.awatcher
      telemPkg
      telemMcpPkg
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
        Description = "Personal telemetry enricher (lock/sleep, calls/media, Pomodoro, live T3 Code)";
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

    # Seed an editable default categories file once and wire MCP servers without
    # clobbering runtime-managed JSON/TOML configs.
    home.activation.telemetrySetup = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
      if [ -z "''${DRY_RUN:-}" ]; then
        mkdir -p "${config.xdg.configHome}/telemetry"
        if [ ! -e "${categoriesPath}" ]; then
          cp ${./categories.toml} "${categoriesPath}"
          chmod 644 "${categoriesPath}"
        fi
        ${lib.optionalString cfg.wireMcp ''
          run ${lib.getExe pythonToml} ${./wire-mcp.py} "${config.home.profileDirectory}/bin/telem-mcp"
        ''}
      fi
    '';
  };
}
