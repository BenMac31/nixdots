{ lib, config, pkgs, inputs, ... }:
let
  p = config.colorScheme.palette;
  # The ink of a hairline that frames a thing, which base16 has no slot for.
  rule = lib.removePrefix "#" config.lib.graphideTheme.c.rule;
  rgb = c: "rgb(${c})";
  # hyprlock places and sizes in device pixels and sets type in points at
  # 96 dpi, so the page is laid out on the brand's unit for this screen
  # (u = short side / 60, 30 px on the 2880 by 1800 panel), margin 6u.
  u = 30;
  margin = 6 * u;
  field = { w = 14 * u; h = 2 * u; y = -3 * u; };
  hairline = 2; # one logical pixel at scale 1.6
  pt = px: px * 3 / 4;
  serif = "EB Garamond Medium";
  italic = "EB Garamond Medium Italic";
  # The brand's flat mark in teal deep, as the shell's bar draws it.
  mark = pkgs.runCommand "graphide-lock-mark.png" { nativeBuildInputs = [ pkgs.resvg ]; } ''
    sed 's/fill="#[0-9a-fA-F]*"/fill="#${p.base0F}"/' \
      ${inputs.graphide-tools}/nix/home-manager/quickshell/brand/graphide-mark-flat.svg > mark.svg
    resvg -h ${toString (3 * u)} mark.svg $out
  '';
  left = { halign = "left"; valign = "center"; };
in
{
  # A page, not a login box: the time and date set like the shell's figures,
  # and a square hairline for the password that wakes only while typed in.
  programs.hyprlock.settings = lib.mkIf config.programs.hyprlock.enable {
    general.hide_cursor = true;
    auth = {
      "fingerprint:enabled" = true;
      "fingerprint:ready_message" = "";
      "fingerprint:present_message" = "Reading the fingerprint";
    };
    animations = {
      enabled = true;
      bezier = [ "arrive,0.05,0.7,0.1,1.0" "leave,0.3,0.0,0.8,0.15" ];
      animation = [
        "fadeIn,1,2.6,arrive"
        "fadeOut,1,1.6,leave"
        "inputFieldFade,1,1.2,arrive"
        "inputFieldColors,1,1.2,arrive"
        "inputFieldDots,1,1.2,arrive"
        "inputFieldWidth,1,2,arrive"
      ];
    };
    background = [{ color = rgb p.base00; }];
    # The quiet field: a hairline in the rule ink, as the shell frames a
    # field, with its word.
    # The input field fades in over it, in the accent, once a key is pressed.
    shape = [
      (left // {
        size = "${toString field.w}, ${toString field.h}";
        position = "${toString (margin - hairline)}, ${toString field.y}";
        color = rgb p.base00;
        border_size = hairline;
        border_color = rgb rule;
        rounding = 0;
        zindex = 0;
      })
    ];
    input-field = [
      (left // {
        size = "${toString field.w}, ${toString field.h}";
        position = "${toString margin}, ${toString field.y}";
        outline_thickness = hairline;
        rounding = 0;
        outer_color = rgb p.base0C;
        check_color = rgb p.base0C;
        fail_color = rgb p.base08;
        capslock_color = rgb p.base0A;
        inner_color = rgb p.base00;
        font_color = rgb p.base05;
        font_family = serif;
        placeholder_text = "";
        fail_text = "";
        dots_center = false;
        dots_rounding = 0;
        dots_size = 0.16;
        dots_spacing = 0.6;
        fade_on_empty = true;
        # As long as the failure shows, so the red hairline goes with its words.
        fade_timeout = 2000;
        zindex = 2;
      })
    ];
    image = [
      {
        path = "${mark}";
        size = 3 * u;
        rounding = 0;
        border_size = 0;
        position = "${toString margin}, ${toString margin}";
        halign = "left";
        valign = "bottom";
      }
    ];
    label = [
      (left // {
        # Lining figures, tracked in by 1.5% as the shell sets large figures.
        text = ''<span letter_spacing="${toString (-pt 240 * 1024 * 15 / 1000)}" font_features="lnum">$TIME</span>'';
        font_family = serif;
        font_size = pt 240;
        color = rgb p.base05;
        position = "${toString (margin - u / 3)}, ${toString (7 * u)}";
      })
      (left // {
        text = "cmd[update:60000] date +'%A %-d %B'";
        font_family = italic;
        font_size = pt 36;
        color = rgb p.base04;
        position = "${toString margin}, ${toString (2 * u)}";
      })
      (left // {
        text = "Password or fingerprint";
        font_family = italic;
        font_size = pt 27;
        color = rgb p.base04;
        position = "${toString (margin + u / 2)}, ${toString field.y}";
        zindex = 1;
      })
      (left // {
        text = "$FAIL";
        font_family = italic;
        font_size = pt 27;
        color = rgb p.base08;
        position = "${toString margin}, ${toString (field.y - 2 * u)}";
      })
      (left // {
        text = "$FPRINTPROMPT";
        font_family = italic;
        font_size = pt 27;
        color = rgb p.base04;
        position = "${toString margin}, ${toString (field.y - 2 * u)}";
      })
    ];
  };

  services.hypridle.settings = lib.mkIf config.services.hypridle.enable {
    general = {
      lock_cmd = "pidof hyprlock || hyprlock";
      before_sleep_cmd = "loginctl lock-session";
      after_sleep_cmd = "hyprctl dispatch 'hl.dsp.dpms({ action = \"on\" })'";
    };
    listener = [
      {
        timeout = 300;
        on-timeout = "loginctl lock-session";
      }
      {
        timeout = 330;
        on-timeout = "hyprctl dispatch 'hl.dsp.dpms({ action = \"off\" })'";
        on-resume = "hyprctl dispatch 'hl.dsp.dpms({ action = \"on\" })'";
      }
    ];
  };

  wayland.windowManager.hyprland.settings = lib.mkIf config.programs.hyprlock.enable {
    config.misc.allow_session_lock_restore = true;
    bind = [
      {
        _args = [
          "SUPER + Escape"
          (lib.generators.mkLuaInline ''hl.dsp.exec_cmd("loginctl lock-session")'')
        ];
      }
    ];
  };
}
