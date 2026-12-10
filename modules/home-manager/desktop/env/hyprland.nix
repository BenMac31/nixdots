{ pkgs, lib, inputs, config, osConfig, ... }:

let
  playerctl = "${pkgs.playerctl}/bin/playerctl";
  brightnessctl = "${pkgs.brightnessctl}/bin/brightnessctl";
  pactl = "${pkgs.pulseaudio}/bin/pactl";
  hyprctl = "${pkgs.hyprland}/bin/hyprctl";
  jq = "${pkgs.jq}/bin/jq";
  # Hyprland's Lua config has no per-workspace keyword, so a layout is a
  # workspace rule evaluated at runtime, as the old `keyword workspace` was.
  # 0.57 rejects `name:` with a number, so numbered workspaces go by ID.
  wsLayout = ''
    ws_layout() {
      case $1 in
        special:*) sel=$1 ;;
        *[!0-9]*) sel="name:$1" ;;
        *) sel=$1 ;;
      esac
      ${hyprctl} eval "hl.workspace_rule({ workspace = $(${jq} -rn --arg ws "$sel" '$ws|@json'), layout = \"$2\" })"
    }
  '';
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
        if [ "$(${hyprctl} -j getoption animations:enabled | ${jq} -r '.bool')" = "true" ] ; then
            ${hyprctl} eval 'hl.config({
              animations = { enabled = false },
              decoration = { rounding = 0, shadow = { enabled = false }, blur = { enabled = false } },
              general = { gaps_in = 0, gaps_out = 0, border_size = 1 },
            })'
            exit
        fi
        ${hyprctl} reload
      '')
      (pkgs.writeShellScriptBin "swapcaps" ''
        HYPRKBOPTIONS=$(${hyprctl} -j getoption input:kb_options | ${jq} -r '.str')
        if [ "$HYPRKBOPTIONS" = "caps:swapescape" ] ; then
            ${hyprctl} eval 'hl.config({ input = { kb_options = "" } })'
            exit
        fi
        ${hyprctl} reload
      '')
      (pkgs.writeShellScriptBin "toggle-monocle" ''
        ${wsLayout}
        read -r ws layout < <(${hyprctl} activeworkspace -j | ${jq} -r '[.name,.tiledLayout]|@tsv')
        if [ "$layout" = "monocle" ]; then
          ws_layout "$ws" master
        else
          ws_layout "$ws" monocle
        fi
        rm -f "$XDG_RUNTIME_DIR/hypr-columns/$ws"
      '')
      (pkgs.writeShellScriptBin "hypr-columns" ''
        ${wsLayout}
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
            ws_layout "$ws" monocle
            rm -f "$dir/$ws"
            ;;
          2)
            [ "$layout" = "monocle" ] && ws_layout "$ws" master
            ${hyprctl} dispatch 'hl.dsp.layout("orientationleft")'
            echo 2 > "$dir/$ws"
            ;;
          3)
            ${hyprctl} dispatch 'hl.dsp.layout("orientationcenter")'
            echo 3 > "$dir/$ws"
            ;;
        esac
      '')
    ];
    wayland.windowManager.hyprland =
      let
        lua = lib.generators.mkLuaInline;
        toLua = lib.generators.toLua { multiline = false; };
        dsp = fn: args: lua "hl.dsp.${fn}(${lib.optionalString (args != null) (toLua args)})";
        exec = cmd: dsp "exec_cmd" cmd;
        shell = call: exec "graphide-shell ipc call ${call}";
        key = keys: "SUPER + ${keys}";
        bind = keys: dispatcher: { _args = [ keys dispatcher ]; };
        bindOpts = opts: keys: dispatcher: { _args = [ keys dispatcher opts ]; };
        repeatLocked = bindOpts { repeating = true; locked = true; };
        locked = bindOpts { locked = true; };
        directions = {
          H = "left";
          L = "right";
          K = "up";
          J = "down";
        };
        nudge = {
          H = { x = -16; y = 0; };
          L = { x = 16; y = 0; };
          K = { x = 0; y = -16; };
          J = { x = 0; y = 16; };
        };
        startup = [
          "nmcli radio wifi off && nmcli radio wifi on" # wifi doesn't work without this.
          "nm-applet"
          "${pkgs.wlsunset}/wlsunset -l 39.103119 -L -84.512016 -t 0 -g 0.7"
          "${pkgs.kdePackages.kdeconnect-kde}/bin/kdeconnect-indicator"
        ];
        rgb = hex: "rgb(${hex})";
      in
      {
        enable = true;
        configType = "lua";
        systemd.variables = [ "--all" ];
        settings = {
          monitor = [
            { output = ""; mode = "preferred"; position = "auto"; scale = 1.56667; }
            { output = "DP-2"; mode = "preferred"; position = "auto"; scale = 1.6; }
          ];

          on = [
            {
              _args = [
                "hyprland.start"
                (lua "function()\n${lib.concatMapStrings (c: "  hl.exec_cmd(${toLua c})\n") startup}end")
              ];
            }
            # Bitwarden's popup opens as a LibreWolf window and only takes its
            # title after mapping, too late for a window rule.
            {
              _args = [
                "window.title"
                (lua ''
                  function(w)
                    if w.title ~= "Extension: (Bitwarden Password Manager) - — LibreWolf" then return end
                    local m = w.monitor
                    hl.dispatch(hl.dsp.window.float({ action = "enable", window = w }))
                    hl.dispatch(hl.dsp.window.resize({ x = m.width / m.scale * 0.2, y = m.height / m.scale * 0.5, window = w }))
                    hl.dispatch(hl.dsp.window.center({ window = w }))
                  end'')
              ];
            }
          ];

          config = {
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
              col = {
                active_border = rgb base0C;
                inactive_border = rgb rule;
                nogroup_border_active = rgb base0F;
                nogroup_border = rgb rule;
              };
              layout = "master";
              allow_tearing = false;
            };

            # A group is a row of titles over a hairline, like the shell's tabs.
            group = with config.colorScheme.palette; {
              col = {
                border_active = rgb base0C;
                border_inactive = rgb rule;
                border_locked_active = rgb base0F;
                border_locked_inactive = rgb base03;
              };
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
                text_color = rgb base05;
                text_color_inactive = rgb base04;
                text_color_locked_active = rgb base05;
                text_color_locked_inactive = rgb base04;
                col = {
                  active = rgb base0C;
                  inactive = rgb rule;
                  locked_active = rgb base0F;
                  locked_inactive = rgb base03;
                };
              };
            };

            animations.enabled = lib.mkDefault true;
            dwindle.preserve_split = true;
            gestures.workspace_swipe_forever = true;
            master.new_on_top = false;
            debug.disable_scale_checks = true;
            xwayland.force_zero_scaling = true;

            misc = with config.colorScheme.palette; {
              disable_hyprland_logo = true;
              disable_splash_rendering = true;
              background_color = rgb base00;
              font_family = "EB Garamond";
              focus_on_activate = false;
              enable_swallow = false;
              swallow_regex = "^(Alacritty|kitty|footclient|foot)$";
            };
          };

          # The shell's motion (Motion.qml): arrive slowing, leave quickening,
          # shift for a change of place; nothing overshoots or loops. Speeds are
          # in tenths of a second: 1.2 quick, 2 move, 2.6 enter, 1.6 exit.
          curve =
            lib.mapAttrsToList
              (name: points: { _args = [ name { type = "bezier"; inherit points; } ]; })
              {
                arrive = [ [ 0.05 0.7 ] [ 0.1 1.0 ] ];
                leave = [ [ 0.3 0.0 ] [ 0.8 0.15 ] ];
                shift = [ [ 0.2 0.0 ] [ 0.0 1.0 ] ];
              };
          animation =
            let
              a = leaf: speed: bezier: { inherit leaf speed bezier; enabled = true; };
              styled = style: anim: anim // { inherit style; };
            in
            [
              (a "global" 2 "shift")
              (styled "popin 96%" (a "windowsIn" 2.6 "arrive"))
              (styled "popin 96%" (a "windowsOut" 1.6 "leave"))
              (a "windowsMove" 2 "shift")
              (styled "fade" (a "layersIn" 2.6 "arrive"))
              (styled "fade" (a "layersOut" 1.6 "leave"))
              (a "fadeIn" 2.6 "arrive")
              (a "fadeOut" 1.6 "leave")
              (a "fadeSwitch" 1.2 "arrive")
              (a "fadeDim" 1.2 "arrive")
              (a "fadeLayersIn" 2.6 "arrive")
              (a "fadeLayersOut" 1.6 "leave")
              (a "border" 1.2 "arrive")
              ((a "borderangle" 1 "default") // { enabled = false; })
              (styled "slide" (a "workspaces" 2 "shift"))
              (styled "slidevert" (a "specialWorkspace" 2 "shift"))
            ];

          gesture = {
            fingers = 3;
            direction = "horizontal";
            action = "workspace";
          };

          window_rule =
            let
              float = class: { match.class = "^(${class})$"; float = true; };
              onWorkspace = ws: match: { inherit match; workspace = "${toString ws} silent"; };
            in
            [
              (float "org.gnome.Calculator")
              (float "org.gnome.Nautilus")
              (float "org.pulseaudio.pavucontrol")
              (float "nm-connection-editor")
              (float "org.gnome.Settings")
              (float "org.gnome.design.Palette")
              (float "Color Picker")
              (float "xdg-desktop-portal")
              (float "xdg-desktop-portal-gnome")
              (float "com.github.Aylur.ags")
              (onWorkspace 5 { class = "^(signal|Signal)$"; })
              (onWorkspace 5 { class = "^(proton-mail|Proton Mail)$"; })
              (onWorkspace 5 { class = "^(com\\.slack\\.Slack|Slack)$"; })
              (onWorkspace 8 { class = "^(steam(.*))$"; })
              (onWorkspace 8 { class = "^(org.prismlauncher.PrismLauncher)$"; })
              { match.title = "(Bitwarden)"; float = true; }
              { match.title = "^(TODO)$"; float = true; size = "600 800"; center = true; }
            ];
          layer_rule = [
            { match.namespace = "^(rofi)$"; animation = "slide top"; }
            { match.namespace = "^(waybar)$"; animation = "slide top"; }
            { match.namespace = "^(swaync-control-center)$"; animation = "slide right"; }
          ];

          bind =
            [
              (bind (key "Q") (exec "kitty"))
              (bind (key "SPACE") (exec "${graphideMaster}"))
              (bind (key "C") (dsp "window.close" null))
              (bind (key "CTRL + SHIFT + C") (dsp "exit" null))
              (bind (key "E") (exec "xdg-open '/'"))
              (bind (key "W") (exec "xdg-open 'http://'"))
              (bind (key "A") (exec "pkill aiclip; aiclip"))
              (bind (key "V") (dsp "window.float" { action = "toggle"; }))
              (bind (key "N") (if graphideShell then shell "notifications closeLatest" else exec "swaync-client --close-latest"))
              (bind (key "SHIFT + N") (if graphideShell then shell "notifications toggle" else exec "swaync-client -t"))
              (bind (key "R") (if graphideShell then shell "desktop apps" else exec "pkill rofi || rofi -show drun"))
              (bind (key "SHIFT + V") (exec "mullvad reconnect"))
            ]
            ++ lib.optionals graphideShell [
              (bind (key "SHIFT + D") (shell "desktop desktops"))
              (bind (key "SHIFT + U") (shell "desktop accounts"))
              (bind (key "Y") (shell "desktop artifacts"))
              (bind (key "T") (shell "desktop todos"))
              (bind (key "SHIFT + P") (shell "plates pick"))
            ]
            ++ lib.mapAttrsToList (k: direction: bind (key k) (dsp "focus" { inherit direction; })) directions
            ++ lib.mapAttrsToList (k: direction: bind (key "SHIFT + ${k}") (dsp "window.move" { inherit direction; group_aware = true; })) directions
            ++ [
              (bind (key "S") (lua ''hl.dsp.workspace.toggle_special("magic")''))
              (bind (key "SHIFT + S") (dsp "window.move" { workspace = "special:magic"; }))
              (bind (key "SHIFT + T") (if graphideShell then shell "desktop pomodoro" else exec "todo"))
              (bind (key "mouse_down") (dsp "focus" { workspace = "e+1"; }))
              (bind (key "mouse_up") (dsp "focus" { workspace = "e-1"; }))
              (bind "Print" (exec "sshot"))
              (bind (key "CTRL + SHIFT + S") (exec "qshot"))
              (bind (key "F11") (dsp "window.fullscreen" { mode = "fullscreen"; }))
              (bind (key "M") (exec "toggle-monocle"))
            ]
            ++ lib.optional (config.telemetry.enable or false) (bind (key "SHIFT + M") (exec "telem-mark-menu"))
            ++ lib.optional (config.meetingRecorder.enable or false) (bind (key "SHIFT + R") (exec "meeting-rec-menu"))
            ++ lib.optionals (config.focusGuard.enable or false) [
              (bind (key "SHIFT + F") (exec "focus-lock-menu"))
              (bind (key "CTRL + F") (exec "focus-lock pin 25"))
            ]
            ++ [
              (bind (key "I") (lua ''hl.dsp.layout("addmaster")''))
              (bind (key "D") (lua ''hl.dsp.layout("removemaster")''))
              (bind (key "CTRL + I") (exec "hypr-columns 1"))
              (bind (key "CTRL + D") (exec "hypr-columns -1"))
              (bind (key "CTRL + F11") (dsp "window.fullscreen_state" { internal = 2; client = 0; action = "toggle"; }))
              (bind (key "P") (dsp "window.pin" null))
              (bind (key "CTRL + S") (exec "grimblast copy area"))
              (bind (key "B") (if graphideShell then shell "desktop toggleBar" else exec "pkill waybar || waybar"))
            ]
            ++ lib.optionals graphideShell [
              (bind (key "SHIFT + B") (shell "desktop toggleWidgets"))
            ]
            ++ [
              (bind (key "G") (dsp "group.toggle" null))
              (bind (key "F1") (exec "hyprperf"))
              (bind (key "F2") (exec "swapcaps"))
              (bind (key "CTRL + Y") (exec "systemctl start prochot-clear"))
              (bind (key "comma") (dsp "focus" { monitor = "+1"; }))
              (bind (key "period") (dsp "focus" { monitor = "-1"; }))
              (bind (key "SHIFT + comma") (dsp "window.move" { monitor = "+1"; }))
              (bind (key "SHIFT + period") (dsp "window.move" { monitor = "-1"; }))
            ]
            ++ lib.concatMap
              (i:
                let
                  k = toString (lib.mod i 10);
                in
                [
                  (bind (key k) (dsp "focus" { workspace = i; }))
                  (bind (key "SHIFT + ${k}") (dsp "window.move" { workspace = i; follow = false; }))
                  (bind (key "ALT + ${k}") (dsp "group.active" { index = i; }))
                ])
              (lib.range 1 10)
            ++ [
              (repeatLocked "XF86MonBrightnessUp" (exec "${brightnessctl} set +5%; devbright"))
              (repeatLocked "XF86MonBrightnessDown" (exec "${brightnessctl} set  5%-; devbright"))
              (repeatLocked "XF86AudioRaiseVolume" (exec "${pactl} set-sink-volume @DEFAULT_SINK@ +5%"))
              (repeatLocked "XF86AudioLowerVolume" (exec "${pactl} set-sink-volume @DEFAULT_SINK@ -5%"))
            ]
            ++ lib.mapAttrsToList (k: d: repeatLocked (key "CTRL + ${k}") (dsp "window.resize" (d // { relative = true; }))) nudge
            ++ lib.mapAttrsToList (k: d: repeatLocked (key "SHIFT + ${k}") (dsp "window.move" (d // { relative = true; }))) nudge
            ++ [
              (locked "XF86AudioPlay" (exec "${playerctl} play-pause"))
              (locked "XF86AudioStop" (exec "${playerctl} pause"))
              (locked "XF86AudioPause" (exec "${playerctl} pause"))
              (locked "XF86AudioPrev" (exec "${playerctl} previous"))
              (locked "XF86AudioNext" (exec "${playerctl} next"))
              (locked "XF86AudioMicMute" (exec "${pactl} set-source-mute @DEFAULT_SOURCE@ toggle"))
              (bindOpts { mouse = true; } (key "mouse:272") (dsp "window.drag" null))
              (bindOpts { mouse = true; } (key "mouse:273") (dsp "window.resize" null))
            ];
        };
      };
  };
}
