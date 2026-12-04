{ pkgs, lib, inputs, config, osConfig, ... }:

let
  playerctl = "${pkgs.playerctl}/bin/playerctl";
  brightnessctl = "${pkgs.brightnessctl}/bin/brightnessctl";
  pactl = "${pkgs.pulseaudio}/bin/pactl";
  socat = "${pkgs.socat}/bin/socat";
  hyprctl = "${pkgs.hyprland}/bin/hyprctl";
  jq = "${pkgs.jq}/bin/jq";
  graphideShell = lib.attrByPath [ "programs" "graphide-shell" "enable" ] false config;
  # The ink of a hairline that frames a thing, which base16 has no slot for.
  rule = lib.removePrefix "#" config.lib.graphideTheme.c.rule;
  # The newest master build on the real ~/.graphide, not an isolated gdev
  # instance. The window opens at once on the daemon that runs; `gdev swap`
  # moves the daemon onto the newest master (agents carry over) once the last
  # master window has closed. Swapping before the window held it for the old
  # daemon's drain and then a cold daemon's worktree reads, several seconds on
  # most presses since master publishes every few minutes. A daemon that is no
  # master build at all (a release, after a reboot) is still swapped first. A
  # newer master is fetched for the next press, unless the isolated master
  # instance is running, which a refresh would stop.
  graphideMaster = pkgs.writeShellScript "graphide-master" ''
    gdev=${config.home.profileDirectory}/bin/gdev
    notify() { ${pkgs.libnotify}/bin/notify-send "Graphide" "$1"; }
    build() { "$gdev" which master --json 2>/dev/null | ${jq} -r ".$1 // empty"; }
    pinned() { ${jq} -r '.binary // empty' "$HOME/.graphide/daemon-pin.json" 2>/dev/null; }
    swap() {
      [ "$(pinned)" = "$(build grug)" ] || "$gdev" swap master -q || notify "gdev swap master failed; $1"
    }

    if [ -z "$(build editor)" ]; then
      notify "Fetching the newest master build"
      "$gdev" run master --no-open -q || { notify "gdev run master --no-open failed"; exit 1; }
    fi
    app=$(build editor)

    case "$(pinned)" in
      */gdev/builds/native-master-*) ;;
      *) swap "the app opens on the daemon that runs" ;;
    esac

    state=$("$gdev" status --json 2>/dev/null | ${jq} -r '.instances[] | select(.instance.id == "master") | .state')
    if [ "$state" != running ]; then
      ${pkgs.util-linux}/bin/setsid -f "$gdev" run master --no-open -q >/dev/null 2>&1
    fi

    env -u GRAPHIDE_HOME -u GRAPHIDE_GRUG_SOCKET -u GRAPHIDE_SANDBOX "$app" "$@"
    if ! ${pkgs.procps}/bin/pgrep -f '/gdev/builds/native-master-[^/]+/tree/graphide( |$)' >/dev/null; then
      swap "the daemon stays on the build it runs"
    fi
  '';
in
{
  # Only with Hyprland, so headless hosts do not build waybar-pomodoro and co.
  imports = lib.optionals osConfig.programs.hyprland.enable [
    ./wm/rofi
    ./wm/waybar
    ./swaync.nix
    ./lock.nix
  ];
  config = lib.mkIf osConfig.programs.hyprland.enable {
    programs.rofi.enable = lib.mkDefault (!graphideShell);
    programs.waybar.enable = lib.mkDefault (!graphideShell);
    programs.hyprlock.enable = lib.mkDefault false;
    services.hypridle.enable = lib.mkDefault false;
    services.polkit-gnome.enable = !graphideShell;
    xdg = {
      desktopEntries."org.gnome.Settings" = {
        name = "Settings";
        comment = "Gnome Control Center";
        icon = "org.gnome.Settings";
        exec = "env XDG_CURRENT_DESKTOP=gnome ${pkgs.gnome-control-center}/bin/gnome-control-center";
        categories = [ "X-Preferences" ];
        terminal = false;
      };
    };
    home.sessionVariables = {
      WLR_NO_HARDWARE_CURSORS = "1";
      XCURSOR_SIZE = "48";
      NIXOS_OZONE_WL = "1";
    };
    home.packages = [
      pkgs.wlsunset
      pkgs.grimblast
      pkgs.ydotool
      pkgs.wlr-randr
      pkgs.networkmanagerapplet
      pkgs.playerctl
      (pkgs.writeShellScriptBin "devbright" ''
        val=$(${brightnessctl} get)
        max=$(${brightnessctl} max)
        h="$(printf "%02x\n" "$((val*255/max))")"
        mice=$(${pkgs.libratbag}/bin/ratbagctl | ${pkgs.coreutils-full}/bin/cut -d: -f1)
        if [[ -n $mice ]]; then
          while read -r mouse; do
            ${pkgs.libratbag}/bin/ratbagctl "$mouse" led 0 set color "$h$h$h"
         done <<< "$mice"
        fi
      '')
      (pkgs.writeShellScriptBin "bwfloat" ''
             windowtitlev2() {
          IFS=',' read -r -a args <<< "$1"
          args[0]="''${args[0]#*>>}"

          if [[ ''${args[1]} == "Extension: (Bitwarden Password Manager) - — LibreWolf" ]]; then
            ${hyprctl} --batch "\
              dispatch setfloating address:0x''${args[0]}; \
              dispatch resizewindowpixel exact 20% 50%, address:0x$\{args[0]}; \
              dispatch centerwindow; \
            "
          fi
        }

        handle() {
          case $1 in
            windowtitlev2\>*) windowtitlev2 "$1" ;;
          esac
        }

        ${socat} -U - UNIX-CONNECT:"/$XDG_RUNTIME_DIR/hypr/$HYPRLAND_INSTANCE_SIGNATURE/.socket2.sock" \
          | while read -r line; do handle "$line"; done
      '')
      pkgs.grim
      pkgs.slurp
      pkgs.libnotify
      (pkgs.writeShellScriptBin "qshot" ''
        ${pkgs.grim}/bin/grim -g "$(${pkgs.slurp}/bin/slurp)" "/tmp/clip.png" &&\
        ${pkgs.wl-clipboard}/bin/wl-copy < /tmp/clip.png &&\
        ${pkgs.libnotify}/bin/notify-send -i /tmp/clip.png "Screenshot taken" "Put on clipboard or /tmp/clip.png"
      '')
      (pkgs.writeShellScriptBin "sshot" ''
        ${pkgs.grim}/bin/grim "/tmp/clip.png" &&\
        ${pkgs.wl-clipboard}/bin/wl-copy < /tmp/clip.png &&\
        ${pkgs.libnotify}/bin/notify-send -i /tmp/clip.png "Screenshot taken" "Put on clipboard or /tmp/clip.png"
      '')
      (pkgs.writeShellScriptBin "hyprperf" ''
        HYPRGAMEMODE=$(${hyprctl} -j getoption animations:enabled | ${jq} -r '.int')
        if [ "$HYPRGAMEMODE" = "1" ] ; then
            ${hyprctl} --batch "\
                keyword animations:enabled 0;\
                keyword decoration:shadow:enabled 0;\
                keyword decoration:blur:enabled 0;\
                keyword general:gaps_in 0;\
                keyword general:gaps_out 0;\
                keyword general:border_size 1;\
                keyword decoration:rounding 0"
            exit
        fi
        ${hyprctl} reload
      '')
      (pkgs.writeShellScriptBin "swapcaps" ''
        HYPRKBOPTIONS=$(${hyprctl} -j getoption input:kb_options | ${jq} -r '.str')
        if [ "$HYPRKBOPTIONS" = "caps:swapescape" ] ; then
            ${hyprctl} keyword input:kb_options ""
            exit
        fi
        ${hyprctl} reload
      '')
      (pkgs.writeShellScriptBin "toggle-monocle" ''
        read -r ws layout < <(${hyprctl} activeworkspace -j | ${jq} -r '[.name,.tiledLayout]|@tsv')
        if [ "$layout" = "monocle" ]; then
          ${hyprctl} keyword "workspace name:$ws,layout:master"
        else
          ${hyprctl} keyword "workspace name:$ws,layout:monocle"
        fi
        rm -f "$XDG_RUNTIME_DIR/hypr-columns/$ws"
      '')
      (pkgs.writeShellScriptBin "hypr-columns" ''
        dir="$XDG_RUNTIME_DIR/hypr-columns"
        mkdir -p "$dir"
        read -r ws layout < <(${hyprctl} activeworkspace -j | ${jq} -r '[.name,.tiledLayout]|@tsv')
        if [ "$layout" = "monocle" ]; then
          cols=1
        else
          cols=$(cat "$dir/$ws" 2>/dev/null || echo 2)
        fi
        next=$((cols + $1))
        case $next in
          1)
            ${hyprctl} keyword "workspace name:$ws,layout:monocle"
            rm -f "$dir/$ws"
            ;;
          2)
            [ "$layout" = "monocle" ] && ${hyprctl} keyword "workspace name:$ws,layout:master"
            ${hyprctl} dispatch layoutmsg orientationleft
            echo 2 > "$dir/$ws"
            ;;
          3)
            ${hyprctl} dispatch layoutmsg orientationcenter
            echo 3 > "$dir/$ws"
            ;;
        esac
      '')

    ];
    wayland.windowManager.hyprland = {
      enable = true;
      configType = "hyprlang";
      systemd.variables = [ "--all" ];
      settings = {
        monitor = [
          ",preferred,auto,1.56667"
          "DP-2,preferred,auto,1.6"
        ];
        exec-once = [
          "nmcli radio wifi off && nmcli radio wifi on" # wifi doesn't work without this.
          "bwfloat"
          "nm-applet"
          "${pkgs.wlsunset}/wlsunset -l 39.103119 -L -84.512016 -t 0 -g 0.7"
          "${pkgs.kdePackages.kdeconnect-kde}/bin/kdeconnect-indicator"
        ];
        input = {
          kb_layout = "us";
          kb_options = "caps:swapescape";

          touchpad = {
            natural_scroll = true;
            disable_while_typing = false;
          };
        };

        # The brand's frame: a hairline, square, with no shadow or blur. The
        # shell forces the same (programs.graphide-shell.hyprland.decoration),
        # so a host without it is framed no differently.
        # The focused window is the live one, so it alone takes the accent;
        # the others are framed as the shell frames a panel.
        decoration = {
          rounding = 0;
          shadow.enabled = false;
          blur.enabled = false;
        };
        general = with config.colorScheme.palette; {
          gaps_in = 6;
          gaps_out = 12;
          border_size = 1;
          "col.active_border" = "rgb(${base0C})";
          "col.inactive_border" = "rgb(${rule})";
          "col.nogroup_border_active" = "rgb(${base0F})";
          "col.nogroup_border" = "rgb(${rule})";
          layout = "master";
          allow_tearing = false;
        };

        # A group is a row of titles over a hairline, like the shell's tabs.
        group = with config.colorScheme.palette; {
          "col.border_active" = "rgb(${base0C})";
          "col.border_inactive" = "rgb(${rule})";
          "col.border_locked_active" = "rgb(${base0F})";
          "col.border_locked_inactive" = "rgb(${base03})";
          groupbar = {
            font_family = "EB Garamond";
            font_weight_active = "medium";
            font_weight_inactive = "medium";
            font_size = 13;
            height = 18;
            indicator_height = 1;
            indicator_gap = 2;
            gaps_in = 6;
            gaps_out = 0;
            keep_upper_gap = false;
            rounding = 0;
            gradients = false;
            text_color = "rgb(${base05})";
            text_color_inactive = "rgb(${base04})";
            text_color_locked_active = "rgb(${base05})";
            text_color_locked_inactive = "rgb(${base04})";
            "col.active" = "rgb(${base0C})";
            "col.inactive" = "rgb(${rule})";
            "col.locked_active" = "rgb(${base0F})";
            "col.locked_inactive" = "rgb(${base03})";
          };
        };

        # The shell's motion (Motion.qml): arrive slowing, leave quickening,
        # shift for a change of place; nothing overshoots or loops. Speeds are
        # in tenths of a second: 1.2 quick, 2 move, 2.6 enter, 1.6 exit.
        animations = {
          enabled = lib.mkDefault true;
          bezier = [
            "arrive,0.05,0.7,0.1,1.0"
            "leave,0.3,0.0,0.8,0.15"
            "shift,0.2,0.0,0.0,1.0"
          ];
          animation = [
            "global,1,2,shift"
            "windowsIn,1,2.6,arrive,popin 96%"
            "windowsOut,1,1.6,leave,popin 96%"
            "windowsMove,1,2,shift"
            "layersIn,1,2.6,arrive,fade"
            "layersOut,1,1.6,leave,fade"
            "fadeIn,1,2.6,arrive"
            "fadeOut,1,1.6,leave"
            "fadeSwitch,1,1.2,arrive"
            "fadeDim,1,1.2,arrive"
            "fadeLayersIn,1,2.6,arrive"
            "fadeLayersOut,1,1.6,leave"
            "border,1,1.2,arrive"
            "borderangle,0"
            "workspaces,1,2,shift,slide"
            "specialWorkspace,1,2,shift,slidevert"
          ];
        };

        dwindle = {
          preserve_split = true;
        };

        gestures = {
          workspace_swipe_forever = true;
        };
        gesture = [
          "3, horizontal, workspace"
        ];

        misc = with config.colorScheme.palette; {
          disable_hyprland_logo = true;
          disable_splash_rendering = true;
          background_color = "rgb(${base00})";
          font_family = "EB Garamond";
          enable_swallow = false;
          swallow_regex = "^(Alacritty|kitty|footclient|foot)$";
        };

        windowrule =
          let
            f = regex: "match:class ^(${regex})$, float on";
            wClass = s: regex: "match:class ^(${regex})$, workspace ${toString s} silent";
            wTitle = s: regex: "match:title ^(${regex})$, workspace ${toString s} silent";
          in
          [
            (f "org.gnome.Calculator")
            (f "org.gnome.Nautilus")
            (f "org.pulseaudio.pavucontrol")
            (f "nm-connection-editor")
            (f "org.gnome.Settings")
            (f "org.gnome.design.Palette")
            (f "Color Picker")
            (f "xdg-desktop-portal")
            (f "xdg-desktop-portal-gnome")
            (f "com.github.Aylur.ags")
            (wTitle 5 "Signal")
            (wClass 8 "steam(.*)")
            (wClass 8 "org.prismlauncher.PrismLauncher")
            "match:title (Bitwarden), float on"
            "match:title ^(TODO)$, float on"
            "match:title ^(TODO)$, size 600 800"
            "match:title ^(TODO)$, center on"
          ];
        layerrule = [
          "match:namespace ^(rofi)$, animation slide top"
          "match:namespace ^(waybar)$, animation slide top"
          "match:namespace ^(swaync-control-center)$, animation slide right"
        ];

        "$mainMod" = "SUPER";

        bind = [
          "$mainMod,Q,exec,kitty"
          "$mainMod,SPACE,exec,${graphideMaster}"
          "$mainMod,C,killactive,"
          "CTRLSHIFT$mainMod,C,exit,"
          "$mainMod,E,exec,xdg-open '/'"
          "$mainMod,W,exec,xdg-open 'http://'"
          "$mainMod,A,exec,pkill aiclip; aiclip"
          "$mainMod,V,togglefloating,"
          (if graphideShell then
            "$mainMod,n,exec,graphide-shell ipc call notifications closeLatest"
          else "$mainMod,n,exec,swaync-client --close-latest")
          (if graphideShell then
            "$mainMod SHIFT,n,exec,graphide-shell ipc call notifications toggle"
          else "$mainMod SHIFT,n,exec,swaync-client -t")
          (if graphideShell then
            "$mainMod,R,exec,graphide-shell ipc call desktop apps"
          else "$mainMod,R,exec,pkill rofi || rofi -show drun")
          "$mainMod SHIFT, V, exec, mullvad reconnect"
          (lib.mkIf graphideShell
            "$mainMod SHIFT,D,exec,graphide-shell ipc call desktop desktops")
          (lib.mkIf graphideShell
            "$mainMod SHIFT,U,exec,graphide-shell ipc call desktop accounts")
          (lib.mkIf graphideShell
            "$mainMod,Y,exec,graphide-shell ipc call desktop artifacts")
          (lib.mkIf graphideShell
            "$mainMod,T,exec,graphide-shell ipc call desktop pomodoro")
          (lib.mkIf graphideShell
            "$mainMod SHIFT,P,exec,graphide-shell ipc call plates pick")
          "$mainMod,H,movefocus,l"
          "$mainMod,L,movefocus,r"
          "$mainMod,K,movefocus,u"
          "$mainMod,J,movefocus,d"
          "$mainMod SHIFT,H,movewindoworgroup,l"
          "$mainMod SHIFT,L,movewindoworgroup,r"
          "$mainMod SHIFT,K,movewindoworgroup,u"
          "$mainMod SHIFT,J,movewindoworgroup,d"
          "$mainMod,S,togglespecialworkspace,magic"
          "$mainMod SHIFT,S,movetoworkspace,special:magic"
          "SHIFT$mainMod,t,exec,todo"
          "$mainMod,mouse_down,workspace,e+1"
          "$mainMod,mouse_up,workspace,e-1"
          ",Print,exec,sshot"
          "CTRLSHIFT$mainMod,S,exec,qshot"
          "$mainMod,F11,fullscreen,0"
          "$mainMod,M,exec,toggle-monocle"
          (lib.mkIf (config.telemetry.enable or false)
            "$mainMod SHIFT,M,exec,telem-mark-menu")
          "$mainMod,I,layoutmsg,addmaster"
          "$mainMod,D,layoutmsg,removemaster"
          "CTRL$mainMod,I,exec,hypr-columns 1"
          "CTRL$mainMod,D,exec,hypr-columns -1"
          "CTRL$mainMod,F11,fullscreenstate,2"
          "$mainMod,p,pin,"
          "$mainMod CTRL,s,exec,grimblast copy area"
          (if graphideShell then
            "$mainMod,b,exec,graphide-shell ipc call desktop toggleBar"
          else "$mainMod,b,exec,pkill waybar || waybar")
          (lib.mkIf graphideShell
            "$mainMod SHIFT,b,exec,graphide-shell ipc call desktop toggleWidgets")
          "$mainMod,G,togglegroup"
          "$mainMod,f1,exec,hyprperf"
          "$mainMod,f2,exec,swapcaps"
          "$mainMod CTRL,Y,exec,systemctl start prochot-clear"
          "$mainMod,1,workspace,1"
          "$mainMod,2,workspace,2"
          "$mainMod,3,workspace,3"
          "$mainMod,4,workspace,4"
          "$mainMod,5,workspace,5"
          "$mainMod,6,workspace,6"
          "$mainMod,7,workspace,7"
          "$mainMod,8,workspace,8"
          "$mainMod,9,workspace,9"
          "$mainMod,0,workspace,10"
          "$mainMod,comma,focusmonitor,+1"
          "$mainMod,period,focusmonitor,-1"
          "$mainMod SHIFT,1,movetoworkspacesilent,1"
          "$mainMod SHIFT,2,movetoworkspacesilent,2"
          "$mainMod SHIFT,3,movetoworkspacesilent,3"
          "$mainMod SHIFT,4,movetoworkspacesilent,4"
          "$mainMod SHIFT,5,movetoworkspacesilent,5"
          "$mainMod SHIFT,6,movetoworkspacesilent,6"
          "$mainMod SHIFT,7,movetoworkspacesilent,7"
          "$mainMod SHIFT,8,movetoworkspacesilent,8"
          "$mainMod SHIFT,9,movetoworkspacesilent,9"
          "$mainMod SHIFT,0,movetoworkspacesilent,10"
          "$mainMod SHIFT,comma,movewindow,mon:+1"
          "$mainMod SHIFT,period,movewindow,mon:-1"
          "$mainMod ALT,1,changegroupactive,1"
          "$mainMod ALT,2,changegroupactive,2"
          "$mainMod ALT,3,changegroupactive,3"
          "$mainMod ALT,4,changegroupactive,4"
          "$mainMod ALT,5,changegroupactive,5"
          "$mainMod ALT,6,changegroupactive,6"
          "$mainMod ALT,7,changegroupactive,7"
          "$mainMod ALT,8,changegroupactive,8"
          "$mainMod ALT,9,changegroupactive,9"
          "$mainMod ALT,0,changegroupactive,10"
          "$mainMod SHIFT,<,exec, ${playerctl} previous"
          "$mainMod SHIFT,>,exec, ${playerctl} next"
        ];
        bindle = [
          ",XF86MonBrightnessUp,   exec, ${brightnessctl} set +5%; devbright"
          ",XF86MonBrightnessDown, exec, ${brightnessctl} set  5%-; devbright"
          ",XF86AudioRaiseVolume,  exec, ${pactl} set-sink-volume @DEFAULT_SINK@ +5%"
          ",XF86AudioLowerVolume,  exec, ${pactl} set-sink-volume @DEFAULT_SINK@ -5%"
          "CTRL $mainMod,H,resizeactive,-16 0"
          "CTRL $mainMod,L,resizeactive,16 0"
          "CTRL $mainMod,K,resizeactive,0 -16"
          "CTRL $mainMod,J,resizeactive,0 16"
          "SHIFT$mainMod,J,moveactive,0 16"
          "SHIFT$mainMod,K,moveactive,0 -16"
          "SHIFT$mainMod,H,moveactive,-16 0"
          "SHIFT$mainMod,L,moveactive,16 0"
        ];
        bindl = [
          ",XF86AudioPlay,    exec, ${playerctl} play-pause"
          ",XF86AudioStop,    exec, ${playerctl} pause"
          ",XF86AudioPause,   exec, ${playerctl} pause"
          ",XF86AudioPrev,    exec, ${playerctl} previous"
          ",XF86AudioNext,    exec, ${playerctl} next"
          ",XF86AudioMicMute, exec, ${pactl} set-source-mute @DEFAULT_SOURCE@ toggle"
        ];
        bindm = [
          "$mainMod,mouse:272,movewindow"
          "$mainMod,mouse:273,resizewindow"
        ];

        master = {
          new_on_top = false;
        };
        debug = {
          disable_scale_checks = true;
        };
        xwayland = {
          force_zero_scaling = true;
        };
      };
    };
  };
}
