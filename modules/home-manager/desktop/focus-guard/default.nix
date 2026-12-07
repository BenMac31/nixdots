{ config, lib, pkgs, ... }:

let
  cfg = config.focusGuard;
  python = pkgs.python3;
  hyprctl = "${pkgs.hyprland}/bin/hyprctl";
  notifySend = "${pkgs.libnotify}/bin/notify-send";
  pactl = "${pkgs.pulseaudio}/bin/pactl";
  rofi = "${pkgs.rofi}/bin/rofi";

  defaultBorder = "rgb(${config.colorScheme.palette.base0C})";
  commsWindowsCsv = lib.concatStringsSep "," cfg.commsWindows;

  commonEnv = ''
    export FOCUS_GUARD_HYPRCTL="${hyprctl}"
    export FOCUS_GUARD_NOTIFY="${notifySend}"
    export FOCUS_GUARD_PACTL="${pactl}"
    export FOCUS_GUARD_TELEM="${config.home.profileDirectory}/bin/telem"
    export FOCUS_GUARD_SW_1M="${toString cfg.switchesPerMinuteLimit}"
    export FOCUS_GUARD_SW_5M="${toString cfg.switchesPer5MinLimit}"
    export FOCUS_GUARD_COOLDOWN_S="${toString cfg.stormCooldownSeconds}"
    export FOCUS_GUARD_WORKDAY="${cfg.workdayHours}"
    export FOCUS_GUARD_COMMS_WINDOWS="${commsWindowsCsv}"
    export FOCUS_GUARD_AUTO_READING="${if cfg.autoMorningReading then "1" else "0"}"
    export FOCUS_GUARD_READING_WINDOW="${cfg.morningReadingWindow}"
    export FOCUS_GUARD_UNLOCK_DELAY_S="${toString cfg.unlockDelaySeconds}"
    export FOCUS_GUARD_DEFAULT_BORDER="${defaultBorder}"
  '';

  focusLockPkg = pkgs.writeShellScriptBin "focus-lock" ''
    ${commonEnv}
    exec ${lib.getExe python} ${./focus_guard.py} "$@"
  '';

  focusGuardDaemon = pkgs.writeShellScript "focus-guard-daemon" ''
    ${commonEnv}
    exec ${lib.getExe python} ${./focus_guard.py} daemon
  '';

  focusLockMenuPkg = pkgs.writeShellScriptBin "focus-lock-menu" ''
    set -euo pipefail
    choices=$(cat <<'EOF'
    outbound 40  - Outbound Wave (T3 + Comms Hub; Signal/X/arXiv blocked)
    ci 90        - Systems Engineering CI (kitty/editors/T3/dev docs only)
    reading 60   - Cafe Reading Hour (books/reader + T3; work/social blocked)
    pin 25       - Tunnel Vision (current window + T3Code only, monocle)
    comms 10     - Timed 10m Comms Pass (Signal/Proton open, auto-quarantine)
    comms 15     - Timed 15m Comms Pass (Signal/Proton open, auto-quarantine)
    status       - Show active lock, switch count, and next comms window
    off          - Disarm active lock (8s friction pause)
    EOF
    )
    pick=$(printf '%s\n' "$choices" | ${rofi} -dmenu -i -p "focus-lock" || true)
    pick=$(printf '%s' "$pick" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
    [ -z "$pick" ] && exit 0

    cmd_part="''${pick%% -*}"
    read -r sub arg <<< "$cmd_part"
    if [ "$sub" = "status" ]; then
      out=$(${focusLockPkg}/bin/focus-lock status)
      ${notifySend} -a "focus-guard" -t 7000 "Focus Guard Status" "$out"
    elif [ "$sub" = "off" ]; then
      # Run in a transient terminal or wait 8s silently so impulse clicks still feel friction.
      ${notifySend} -a "focus-guard" -t 8000 "Focus Lock" "Disarming in ${toString cfg.unlockDelaySeconds}s..."
      sleep "${toString cfg.unlockDelaySeconds}"
      ${focusLockPkg}/bin/focus-lock off --force
    elif [ -n "''${arg:-}" ]; then
      ${focusLockPkg}/bin/focus-lock "$sub" "$arg"
    else
      ${focusLockPkg}/bin/focus-lock "$sub"
    fi
  '';
in
{
  options.focusGuard = {
    enable = lib.mkEnableOption "Hyprland anti-switching focus locks, workday comms gate, and switch-storm circuit breaker";

    switchesPerMinuteLimit = lib.mkOption {
      type = lib.types.ints.positive;
      default = 6;
      description = "App switches in 60 seconds that trigger a sticky-focus dwell cooldown.";
    };

    switchesPer5MinLimit = lib.mkOption {
      type = lib.types.ints.positive;
      default = 16;
      description = "App switches in 5 minutes that trigger a sticky-focus dwell cooldown.";
    };

    stormCooldownSeconds = lib.mkOption {
      type = lib.types.ints.positive;
      default = 90;
      description = "Sticky-focus dwell duration in seconds after a switch storm fires.";
    };

    workdayHours = lib.mkOption {
      type = lib.types.str;
      default = "08:30-18:30";
      description = "Pacific Time Mon-Fri window during which Signal/Proton/Slack are quarantined outside commsWindows.";
    };

    commsWindows = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ "11:45-12:00" "16:15-16:30" ];
      description = "Pacific Time windows during the workday when Signal/Proton automatically unlock.";
    };

    autoMorningReading = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Automatically arm reading mode (T3Code still allowed) during morningReadingWindow once per weekday.";
    };

    morningReadingWindow = lib.mkOption {
      type = lib.types.str;
      default = "08:25-09:25";
      description = "Pacific Time window for automatic weekday morning reading lock.";
    };

    unlockDelaySeconds = lib.mkOption {
      type = lib.types.ints.unsigned;
      default = 8;
      description = "Friction countdown seconds before disarming an active focus lock early.";
    };
  };

  config = lib.mkIf (config.desktop.enable && cfg.enable) {
    home.packages = [
      focusLockPkg
      focusLockMenuPkg
    ];

    systemd.user.services.focus-guard = {
      Unit = {
        Description = "Hyprland anti-switching focus lock and workday comms gate";
        PartOf = [ "graphical-session.target" ];
        After = [ "graphical-session.target" ];
      };
      Service = {
        ExecStart = "${focusGuardDaemon}";
        Restart = "on-failure";
        RestartSec = 3;
      };
      Install = {
        WantedBy = [ "graphical-session.target" ];
      };
    };
  };
}
