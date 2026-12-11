{ config, lib, pkgs, inputs, ... }:
let
  shellSource = "${inputs.graphide-tools}/nix/home-manager/quickshell/shell";
in
{
  imports = [ inputs.graphide-tools.homeManagerModules.quickshell ];
  config = lib.mkIf config.programs.graphide-shell.enable {
    programs.graphide-shell = {
      # Detailed logs otherwise grow without bound in the shared runtime tmpfs.
      package = pkgs.quickshell.overrideAttrs (old: {
        patches = (old.patches or [ ]) ++ [ ./quickshell-log-limit.patch ];
      });
      widgetMonitor = "eDP-1";
      terminalPackage = pkgs.kitty;
      pomodoro = pkgs.waybar-pomodoro;
      rbwPinentry = true;
      todoCommand = [ "nvim" "${config.home.homeDirectory}/Projects/graphide/docs/TODO.md" ];
      commitsRepo = "${config.home.homeDirectory}/Projects/graphide/graphide";
      hyprland = { layerRules = true; decoration = true; };
      # No panel opens from pointer position, by choice. Keep it that way.
      hoverReveal = false;
      launcherSideCards = false;
      # The right column is the workflow queues (workflow/ActionableQueues.qml),
      # which stand in the sidebar's slot. The brain dashboard that fed the
      # sidebar's pages reads a source that has been retired, so its timer is off.
      sidebar = {
        enable = true;
        dashboard.enable = false;
      };
      # The to-do column in the shell's dark palette, not on paper.
      todoColumn.theme = "dark";
      # The panel's mode, so the plates are drawn at its own resolution.
      layout = { width = 2880; height = 1800; scale = 1.6; };
      plates = {
        enable = true;
        place = { name = "San Francisco"; latitude = 37.7749; longitude = -122.4194; };
      };
      # Held on XiaServer, so Dan can add to the list too: `remind ben "..."`.
      serverReminders = {
        person = "ben";
        addTo = [ "ben" "dan" ];
      };
    };
    # This desktop's own features on the shared shell, a patch each: the spaces grid, the
    # focus timer, the sidebar kept in the desktop's old TODO slot behind normal
    # windows, the task panel, and the workflow widgets (workflow/: the bar's
    # instruments, the Today column and the queues, fed by workflow_feed.py).
    # A hunk that no longer applies fails the build.
    xdg.configFile."quickshell/graphide".source = lib.mkForce
      (pkgs.runCommand "graphide-desktop-widgets" { nativeBuildInputs = [ pkgs.patch ]; } ''
        cp -R ${shellSource} $out
        chmod -R u+w $out
        patch -d $out -p1 < ${./quickshell-spaces-grid.patch}
        patch -d $out -p1 < ${./quickshell-pomodoro.patch}
        patch -d $out -p1 < ${./quickshell-sidebar-slot.patch}
        patch -d $out -p1 < ${./quickshell-todos.patch}
        patch -d $out -p1 < ${./quickshell-workflow.patch}
        cp ${./pomodoro/PomodoroState.qml} $out/PomodoroState.qml
        cp ${./pomodoro/PomodoroPanel.qml} $out/PomodoroPanel.qml
        cp ${./pomodoro/pomodoro.py} $out/pomodoro.py
        cp ${./todos/TodoHubState.qml} $out/TodoHubState.qml
        cp ${./todos/TodoPanel.qml} $out/TodoPanel.qml
        cp ${./workflow}/*.qml ${./workflow}/workflow_feed.py $out/
        cp ${./spacesheep-mark.svg} $out/spacesheep-mark.svg
      '');
    # Bridge must keep running after `connect.py proton` pairs it, or IMAP sync
    # dies the moment that CLI session exits.
    services.protonmail-bridge.enable = true;

    # Auto-spawn T3 Code prep sessions for todos Dan sends Ben on xiaserver/checkin
    # and sync prepping -> ready status every minute.
    systemd.user.services.graphide-todo-prep = {
      Unit.Description = "Auto-prep incoming founder todos in T3 Code";
      Service = {
        Type = "oneshot";
        ExecStart = "${config.home.homeDirectory}/.local/bin/todo watch-tick";
        Environment = [
          "PATH=${config.home.profileDirectory}/bin:/run/current-system/sw/bin:${config.home.homeDirectory}/.local/bin"
        ];
      };
    };
    systemd.user.timers.graphide-todo-prep = {
      Unit.Description = "Poll xiaserver/checkin todos for T3 Code auto-prep";
      Timer = {
        OnBootSec = "30s";
        OnUnitActiveSec = "60s";
        Unit = "graphide-todo-prep.service";
      };
      Install.WantedBy = [ "timers.target" ];
    };
  };
}
