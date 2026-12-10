{ config, lib, pkgs, ... }:

let
  cfg = config.meetingRecorder;
  python = pkgs.python3;
  meetingsDir = cfg.meetingsDir;

  meetingRecPkg = pkgs.writeShellScriptBin "meeting-rec" ''
    export MEETING_REC_DIR="''${MEETING_REC_DIR:-${meetingsDir}}"
    export MEETING_REC_BOARD_PORT="''${MEETING_REC_BOARD_PORT:-${toString cfg.boardPort}}"
    export MEETING_REC_BOARD_HTML="${./board.html}"
    export MEETING_REC_FFMPEG="''${MEETING_REC_FFMPEG:-${pkgs.ffmpeg}/bin/ffmpeg}"
    export MEETING_REC_PACTL="''${MEETING_REC_PACTL:-${pkgs.pulseaudio}/bin/pactl}"
    export MEETING_REC_HYPRCTL="''${MEETING_REC_HYPRCTL:-${pkgs.hyprland}/bin/hyprctl}"
    export MEETING_REC_NOTIFY_SEND="''${MEETING_REC_NOTIFY_SEND:-${pkgs.libnotify}/bin/notify-send}"
    export MEETING_REC_XDG_OPEN="''${MEETING_REC_XDG_OPEN:-${pkgs.xdg-utils}/bin/xdg-open}"
    export PATH="${config.home.profileDirectory}/bin:${pkgs.coreutils}/bin:''${PATH:-/run/current-system/sw/bin}"
    exec ${lib.getExe python} ${./meeting_recorder.py} "$@"
  '';

  meetingRecMenuPkg = pkgs.writeShellScriptBin "meeting-rec-menu" ''
    set -euo pipefail
    status_line=$(${meetingRecPkg}/bin/meeting-rec status 2>/dev/null || echo "STOPPED")
    choices=$(cat <<'EOF'
    open review board
    toggle
    start (custom title)
    stop & process
    cancel (discard)
    open latest notes
    status / doctor
    EOF
    )
    pick=$(printf '%s\n' "$choices" | ${pkgs.rofi}/bin/rofi -dmenu -i -p "meeting-rec [$status_line]" || true)
    pick=$(printf '%s' "$pick" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
    [ -z "$pick" ] && exit 0

    case "$pick" in
      "open review board")
        ${meetingRecPkg}/bin/meeting-rec board
        ;;
      toggle)
        ${meetingRecPkg}/bin/meeting-rec toggle
        ;;
      "start (custom title)")
        title=$(printf "" | ${pkgs.rofi}/bin/rofi -dmenu -p "Meeting title" || true)
        title=$(printf '%s' "$title" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
        [ -z "$title" ] && exit 0
        ${meetingRecPkg}/bin/meeting-rec start "$title"
        ;;
      "stop & process")
        ${meetingRecPkg}/bin/meeting-rec stop
        ;;
      "cancel (discard)")
        ${meetingRecPkg}/bin/meeting-rec cancel
        ;;
      "open latest notes")
        latest=$(ls -1dt "${meetingsDir}"/*/notes.md 2>/dev/null | head -n 1 || true)
        if [ -n "$latest" ]; then
          ${pkgs.xdg-utils}/bin/xdg-open "$latest" >/dev/null 2>&1 &
        else
          ${pkgs.libnotify}/bin/notify-send -a "meeting-recorder" "Meeting Recorder" "No notes.md found yet in ${meetingsDir}"
        fi
        ;;
      "status / doctor")
        out=$(${meetingRecPkg}/bin/meeting-rec status 2>&1 || true)
        ${pkgs.libnotify}/bin/notify-send -a "meeting-recorder" "Meeting Recorder" "$out"
        ;;
    esac
  '';

  daemonBin = pkgs.writeShellScript "meeting-recorder-daemon" ''
    export MEETING_REC_DIR="''${MEETING_REC_DIR:-${meetingsDir}}"
    export MEETING_REC_BOARD_PORT="${toString cfg.boardPort}"
    export MEETING_REC_BOARD_HTML="${./board.html}"
    export MEETING_REC_FFMPEG="${pkgs.ffmpeg}/bin/ffmpeg"
    export MEETING_REC_PACTL="${pkgs.pulseaudio}/bin/pactl"
    export MEETING_REC_HYPRCTL="${pkgs.hyprland}/bin/hyprctl"
    export MEETING_REC_NOTIFY_SEND="${pkgs.libnotify}/bin/notify-send"
    export MEETING_REC_XDG_OPEN="${pkgs.xdg-utils}/bin/xdg-open"
    export PATH="${config.home.profileDirectory}/bin:${pkgs.coreutils}/bin:''${PATH:-/run/current-system/sw/bin}"
    exec ${lib.getExe python} ${./meeting_recorder.py} daemon \
      --ffmpeg ${pkgs.ffmpeg}/bin/ffmpeg \
      --pactl ${pkgs.pulseaudio}/bin/pactl \
      --hyprctl ${pkgs.hyprland}/bin/hyprctl \
      ${if cfg.autoRecord then "--auto-record" else "--no-auto-record"} \
      ${if cfg.commsHubSync then "--comms-sync" else "--no-comms-sync"} \
      --start-debounce ${toString cfg.startDebounceSeconds} \
      --stop-grace ${toString cfg.stopGraceSeconds} \
      --min-duration ${toString cfg.minDurationSeconds} \
      --board-port ${toString cfg.boardPort} \
      ${if cfg.openBoardOnFinish then "--open-board" else "--no-open-board"}
  '';
in
{
  options.meetingRecorder = {
    enable = lib.mkEnableOption "bot-free PipeWire meeting recorder with Deepgram Nova-3 transcription and Comms Hub sync";
    autoRecord = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Automatically start recording when Zoom, Google Meet, Teams, or a calendar call is active with microphone capture.";
    };
    meetingsDir = lib.mkOption {
      type = lib.types.str;
      default = "${config.home.homeDirectory}/Meetings";
      description = "Directory where per-meeting audio, transcripts, and notes are stored.";
    };
    commsHubSync = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Sync finished meeting summaries and Ben's action items to Ben's Comms Hub.";
    };
    startDebounceSeconds = lib.mkOption {
      type = lib.types.ints.positive;
      default = 8;
      description = "Seconds a meeting signal must stay active before auto-recording starts.";
    };
    stopGraceSeconds = lib.mkOption {
      type = lib.types.ints.positive;
      default = 25;
      description = "Seconds after a meeting signal ends before auto-recording stops.";
    };
    minDurationSeconds = lib.mkOption {
      type = lib.types.ints.positive;
      default = 20;
      description = "Discard auto-triggered recordings shorter than this duration.";
    };
    boardPort = lib.mkOption {
      type = lib.types.port;
      default = 5609;
      description = "Loopback port for the post-meeting classification and routing board.";
    };
    openBoardOnFinish = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Automatically open the post-meeting review board in the browser when a call finishes processing.";
    };
  };

  config = lib.mkIf (config.desktop.enable && cfg.enable) {
    home.packages = [
      meetingRecPkg
      meetingRecMenuPkg
    ];

    systemd.user.services.meeting-recorder = {
      Unit = {
        Description = "Bot-free PipeWire meeting recorder and Deepgram transcriber";
        PartOf = [ "graphical-session.target" ];
        After = [ "graphical-session.target" "pipewire-pulse.service" "aw-server.service" ];
      };
      Service = {
        ExecStartPre = "${pkgs.coreutils}/bin/mkdir -p ${meetingsDir} ${config.home.homeDirectory}/.local/state/meeting-recorder ${config.xdg.configHome}/meeting-recorder";
        ExecStart = "${daemonBin}";
        Restart = "on-failure";
        RestartSec = 5;
      };
      Install = {
        WantedBy = [ "graphical-session.target" ];
      };
    };
  };
}
