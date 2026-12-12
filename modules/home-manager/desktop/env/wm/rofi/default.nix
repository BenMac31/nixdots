{ pkgs, lib, inputs, config, ... }:

# Yoinked from: https://github.com/vasujain275/rudra

let
  t = config.lib.graphideTheme;
in
{
  home.packages = lib.mkIf config.programs.rofi.enable [
    (lib.mkIf config.programs.rbw.enable pkgs.rofi-rbw-wayland)
    pkgs.pinentry-rofi
    (pkgs.writeShellScriptBin "dmenu" ''
      ${pkgs.rofi}/bin/rofi -dmenu $@
    '')
  ];
  programs = {
    rbw = {
      # rbw 1.15.0 plus doy/rbw PR #379 (organization and collection
      # support: `rbw add --org X --collection Y`), pinned to its reviewed
      # head commit. Same Cargo.lock as 1.15.0, so nixpkgs' vendored
      # crates are reused. Drop this override once a release includes it.
      package = pkgs.rbw.overrideAttrs (old: {
        version = "1.15.0-pr379";
        src = pkgs.fetchFromGitHub {
          owner = "leoc";
          repo = "rbw";
          rev = "901d2248810e2f23037ac3e3650ba55f9de14adb";
          hash = "sha256-GP/ZOFAfu+U6AwEjNmdXIBemo3zeLdXU6a82JsfCjHk=";
        };
      });
      settings = {
        pinentry = pkgs.pinentry-rofi;
        email = "benjaminmcintyre06@protonmail.com";
      };
    };
    rofi = {
      package = pkgs.rofi;
      settings = {
        modi = "drun,filebrowser,run";
        show-icons = true;
        icon-theme = config.gtk.iconTheme.name;
        location = 0;
        font = "${t.fonts.ui.family} ${t.fonts.ui.style} ${toString (t.fonts.ui.size + 2)}";
        drun-display-format = "{icon} {name}";
        display-drun = "Apps";
        display-run = "Run";
        display-filebrowser = "Files";
      };
      theme =
        let
          inherit (config.lib.formats.rasi) mkLiteral;
        in
        {
          # A chosen row is secondary, as in the shell; the teal is kept for
          # the one live thing, the entry being typed into.
          "*" = with t.c; {
            bg = lib.mkForce (mkLiteral page);
            bg-alt = lib.mkForce (mkLiteral raised);
            foreground = lib.mkForce (mkLiteral text);
            selected = lib.mkForce (mkLiteral secondary);
            active = lib.mkForce (mkLiteral raised);
            text-selected = lib.mkForce (mkLiteral text);
            text-color = lib.mkForce (mkLiteral text);
            border-color = lib.mkForce (mkLiteral rule);
            urgent = lib.mkForce (mkLiteral error);
            live = lib.mkForce (mkLiteral link);
          };
          "window" = {
            width = mkLiteral "50%";
            orientation = mkLiteral "vertical";
            cursor = mkLiteral "default";
            spacing = mkLiteral "0px";
            border = mkLiteral "1px";
            border-color = "@border-color";
            background-color = lib.mkForce (mkLiteral "@bg");
          };
          "mainbox" = {
            padding = mkLiteral "15px";
            enabled = true;
            orientation = mkLiteral "vertical";
            children = map mkLiteral [
              "inputbar"
              "listbox"
            ];
            background-color = lib.mkForce (mkLiteral "transparent");
          };
          "inputbar" = {
            enabled = true;
            padding = mkLiteral "10px";
            margin = mkLiteral "10px";
            background-color = lib.mkForce (mkLiteral "transparent");
            orientation = mkLiteral "horizontal";
            children = map mkLiteral [
              "entry"
              "dummy"
              "mode-switcher"
            ];
          };
          "entry" = {
            enabled = true;
            expand = false;
            width = mkLiteral "20%";
            padding = mkLiteral "10px";
            background-color = lib.mkForce (mkLiteral "@bg-alt");
            text-color = lib.mkForce (mkLiteral "@text-color");
            border = mkLiteral "0 0 1px 0";
            border-color = lib.mkForce (mkLiteral "@live");
            cursor = mkLiteral "text";
            placeholder = "Search";
            placeholder-color = mkLiteral t.c.muted;
          };
          "listbox" = {
            spacing = mkLiteral "10px";
            padding = mkLiteral "10px";
            background-color = lib.mkForce (mkLiteral "transparent");
            orientation = mkLiteral "vertical";
            children = map mkLiteral [
              "message"
              "listview"
            ];
          };
          "listview" = {
            enabled = true;
            columns = 2;
            lines = 5;
            cycle = true;
            dynamic = true;
            scrollbar = false;
            layout = mkLiteral "vertical";
            reverse = false;
            fixed-height = false;
            fixed-columns = true;
            spacing = mkLiteral "10px";
            background-color = lib.mkForce (mkLiteral "transparent");
            border = mkLiteral "0px";
          };
          "dummy" = {
            expand = true;
            background-color = lib.mkForce (mkLiteral "transparent");
          };
          "mode-switcher" = {
            enabled = true;
            spacing = mkLiteral "10px";
            background-color = lib.mkForce (mkLiteral "transparent");
          };
          "button" = {
            width = mkLiteral "5%";
            padding = mkLiteral "12px";
            background-color = lib.mkForce (mkLiteral "@bg-alt");
            text-color = lib.mkForce (mkLiteral "@text-color");
            cursor = mkLiteral "pointer";
          };
          "button selected" = {
            background-color = lib.mkForce (mkLiteral "@selected");
            text-color = lib.mkForce (mkLiteral "@text-selected");
          };
          "scrollbar" = {
            width = mkLiteral "4px";
            border = 0;
            handle-color = lib.mkForce (mkLiteral "@border-color");
            handle-width = mkLiteral "8px";
            padding = 0;
          };
          "element" = {
            enabled = true;
            spacing = mkLiteral "10px";
            padding = mkLiteral "10px";
            background-color = lib.mkForce (mkLiteral "transparent");
            cursor = mkLiteral "pointer";
          };
          "element normal.normal" = {
            background-color = lib.mkForce (mkLiteral "inherit");
            text-color = lib.mkForce (mkLiteral "inherit");
          };
          "element normal.urgent" = {
            background-color = lib.mkForce (mkLiteral "transparent");
            text-color = lib.mkForce (mkLiteral "@urgent");
          };
          "element normal.active" = {
            background-color = lib.mkForce (mkLiteral "@active");
            text-color = lib.mkForce (mkLiteral "@foreground");
          };
          "element selected.normal" = {
            background-color = lib.mkForce (mkLiteral "@selected");
            text-color = lib.mkForce (mkLiteral "@text-selected");
          };
          "element selected.urgent" = {
            background-color = lib.mkForce (mkLiteral "@selected");
            text-color = lib.mkForce (mkLiteral "@urgent");
          };
          "element selected.active" = {
            background-color = lib.mkForce (mkLiteral "@selected");
            text-color = lib.mkForce (mkLiteral "@text-selected");
          };
          "element alternate.normal" = {
            background-color = lib.mkForce (mkLiteral "transparent");
            text-color = lib.mkForce (mkLiteral "inherit");
          };
          "element alternate.urgent" = {
            background-color = lib.mkForce (mkLiteral "transparent");
            text-color = lib.mkForce (mkLiteral "inherit");
          };
          "element alternate.active" = {
            background-color = lib.mkForce (mkLiteral "transparent");
            text-color = lib.mkForce (mkLiteral "inherit");
          };
          "element-icon" = {
            background-color = lib.mkForce (mkLiteral "transparent");
            text-color = lib.mkForce (mkLiteral "inherit");
            size = mkLiteral "36px";
            cursor = mkLiteral "inherit";
          };
          "element-text" = {
            background-color = lib.mkForce (mkLiteral "transparent");
            text-color = lib.mkForce (mkLiteral "inherit");
            cursor = mkLiteral "inherit";
            vertical-align = mkLiteral "0.5";
            horizontal-align = mkLiteral "0.0";
          };
          "message" = {
            background-color = lib.mkForce (mkLiteral "transparent");
            border = mkLiteral "0px";
          };
          "textbox" = {
            padding = mkLiteral "12px";
            background-color = lib.mkForce (mkLiteral "@bg-alt");
            text-color = lib.mkForce (mkLiteral "@text-color");
            vertical-align = mkLiteral "0.5";
            horizontal-align = mkLiteral "0.0";
          };
          "error-message" = {
            padding = mkLiteral "12px";
            background-color = lib.mkForce (mkLiteral "@bg-alt");
            text-color = lib.mkForce (mkLiteral "@urgent");
          };
        };
    };
  };

  # Run rbw-agent in the host mount namespace so sandboxed commands under
  # agent-storage (which redirect XDG_CACHE_HOME / ~/.cache into scratch)
  # never auto-spawn a split-brain rbw-agent or get pinned open by it.
  systemd.user.services.rbw-agent = lib.mkIf config.programs.rbw.enable {
    Unit = {
      Description = "rbw Bitwarden vault agent";
      PartOf = [ "graphical-session.target" ];
      After = [ "graphical-session.target" ];
    };
    Service = {
      Type = "simple";
      ExecStart = "${config.programs.rbw.package}/bin/rbw-agent --no-daemonize";
      ExecStopPost = "-${pkgs.coreutils}/bin/rm -f %t/rbw/pidfile %t/rbw/socket";
      Environment = [ "XDG_CACHE_HOME=%h/.cache" ];
      Restart = "on-failure";
      RestartSec = "2s";
    };
    Install.WantedBy = [ "graphical-session.target" ];
  };
}
