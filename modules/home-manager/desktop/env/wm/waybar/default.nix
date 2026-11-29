{ pkgs, lib, config, ... }:
{
  home.packages = [
    pkgs.waybar-pomodoro
  ];
  programs.waybar = {
    systemd.enable = true;
    systemd.targets = [ "graphical-session.target" ];

    settings = [
      {
        layer = "top";
        outputs = [ "eDP-1" ];
        position = "top";
        mod = "dock";
        height = 40;
        exclusive = true;
        passthrough = false;
        gtk-layer-shell = true;

        modules-left = [
          "custom/left"
          "custom/rofi"
          "backlight"
          "pulseaudio"
          "battery"
          "custom/right"
        ];
        modules-center = [
          "custom/left"
          "hyprland/workspaces"
          "custom/right"
        ];
        modules-right = [
          "custom/left"
          "tray"
          "mpris"
          "custom/pomodoro"
          "clock"
          "custom/right"
        ];

        network = {
          tooltip = true;
          format-wifi = "<span foreground='${config.lib.graphideTheme.c.muted}'> {bandwidthDownBytes}</span> <span foreground='${config.lib.graphideTheme.c.muted}'> {bandwidthUpBytes}</span>";
          format-ethernet = "<span foreground='${config.lib.graphideTheme.c.muted}'> {bandwidthDownBytes}</span> <span foreground='${config.lib.graphideTheme.c.muted}'> {bandwidthUpBytes}</span>";
          tooltip-format = "Network: <big><b>{essid}</b></big>\nSignal strength: <b>{signaldBm}dBm ({signalStrength}%)</b>\nFrequency: <b>{frequency}MHz</b>\nInterface: <b>{ifname}</b>\nIP: <b>{ipaddr}/{cidr}</b>\nGateway: <b>{gwaddr}</b>\nNetmask: <b>{netmask}</b>";
          format-linked = "󰈀 {ifname} (No IP)";
          format-disconnected = "󰖪";
          tooltip-format-disconnected = "Disconnected";
          interval = 2;
          on-click-right = "~/.config/waybar/network.py";
        };

        temperature = {
          format = "{temperatureC}°C ";
        };

        "custom/rofi" = {
          format = "  {}";
          on-click = "rofi -show drun";
        };

        "hyprland/workspaces" = {
          format = "{icon}";
          disable-scroll = true;
          on-click = "activate";
          all-outputs = true;
          format-icons = {
            "1" = "󰖟";
            "2" = "";
            "5" = "";
            "6" = "󰝚";
            "8" = "󰮂";
            "urgent" = "";
          };
          sort-by-number = true;
        };

        battery = {
          states = {
            good = 95;
            warning = 30;
            critical = 20;
            "Fuck off Switch off" = 10;
          };
          format = "{icon} {capacity}%";
          format-charging = " {capacity}%";
          format-plugged = " {capacity}%";
          format-alt = "{time} {icon}";
          format-icons = [
            "󰂎"
            "󰁺"
            "󰁻"
            "󰁼"
            "󰁽"
            "󰁾"
            "󰁿"
            "󰂀"
            "󰂁"
            "󰂂"
            "󰁹"
          ];
        };

        pulseaudio = {
          format = "{icon} {volume}";
          format-muted = "󰖁";
          on-click = "pavucontrol -t 3";
          on-click-middle = "~/.config/hypr/scripts/volumecontrol.sh -o m";
          on-scroll-up = "~/.config/hypr/scripts/volumecontrol.sh -o i";
          on-scroll-down = "~/.config/hypr/scripts/volumecontrol.sh -o d";
          tooltip-format = "{icon} {desc} // {volume}%";
          scroll-step = 5;
          format-icons = {
            headphone = "";
            hands-free = "";
            headset = "";
            phone = "";
            portable = "";
            car = "";
            default = [
              ""
              ""
              ""
            ];
          };
        };

        tray = {
          icon-size = 20;
          spacing = 9;
        };

        clock = {
          format = " {:%H:%M}";
          on-click = "~/.config/eww/scripts/toggle_control_center.sh";
        };

        mpris = {
          format = "{player_icon} {dynamic}";
          format-paused = "{status icon} <i>{dynamic}</i>";
          player-icons = {
            "default" = "▶";
            "mpv" = "🎵";
          };
          status-icons = {
            "paused" = "⏸";
          };
          dynamic-len = 48;
          dynamic-order = [
            "artist"
            "title"
            "album"
          ];
        };

        "custom/pomodoro" = {
          format = "{}";
          return-type = "json";
          exec = "waybar-module-pomodoro";
          on-click = "waybar-module-pomodoro toggle";
          on-click-right = "waybar-module-pomodoro reset";
        };

        backlight = {
          device = "intel_backlight";
          on-scroll-up = "light -A 7";
          on-scroll-down = "light -U 7";
          format = "{icon} {percent}%";
          format-icons = [
            "󰃞"
            "󰃟"
            "󰃠"
            "󱩎"
            "󱩏"
            "󱩐"
            "󱩑"
            "󱩒"
            "󱩓"
            "󰛨"
          ];
        };

        "custom/left" = {
          format = " ";
          interval = "once";
          tooltip = false;
        };

        "custom/right" = {
          format = " ";
          interval = "once";
          tooltip = false;
        };
      }
    ];

    style = with config.lib.graphideTheme; /* css */ ''
      ${lib.concatStrings (map (name: "@define-color ${name} ${c.${name}};\n")
        [ "page" "raised" "secondary" "text" "muted" "rule" "link" "error" "warning" ])}
      * { font-family: "${fonts.ui.family}", "${fonts.glyphs.family}"; font-size: ${toString (fonts.ui.size + 4)}px; }
      ${builtins.readFile (./. + "/style.css")}
    '';
  };
}
