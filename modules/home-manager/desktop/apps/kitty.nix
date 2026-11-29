{ lib, config, ... }:
let
  t = config.lib.graphideTheme;
in
{
  home.sessionVariables = lib.mkIf config.programs.kitty.enable { TERMINAL = "kitty"; };
  programs.kitty = lib.mkIf config.programs.kitty.enable {
    settings = with t.c; {
      font_family = t.fonts.mono.family;
      font_size = t.fonts.mono.size;
      enable_audio_bell = true;
      background = page;
      foreground = text;
      selection_background = secondary;
      selection_foreground = "none";
      cursor = accent;
      cursor_text_color = onAccent;
      url_color = link;
      active_border_color = accent;
      inactive_border_color = rule;
      active_tab_background = page;
      active_tab_foreground = text;
      inactive_tab_background = raised;
      inactive_tab_foreground = muted;
      tab_bar_background = raised;
      tab_bar_style = "separator";
      window_border_width = "1px";
      # Opaque, as every surface on the brand's page is.
      background_opacity = 1;
    } // lib.listToAttrs (lib.imap0 (i: v: lib.nameValuePair "color${toString i}" v) t.ansi);
  };
}
