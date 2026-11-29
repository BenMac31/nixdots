{ lib, config, ... }:
let
  t = config.lib.graphideTheme;
in
{
  xdg.mimeApps.defaultApplications = lib.mkIf config.programs.zathura.enable {
    "application/pdf" = "org.pwmt.zathura.desktop";
  };
  programs.zathura = {
    mappings = {
      "=" = "zoom in";
    };
    options = with t.c; {
      adjust-open = "best fit";
      font = "${t.fonts.ui.family} ${t.fonts.ui.style} ${toString t.fonts.ui.size}";
      default-bg = page;
      default-fg = text;
      notification-bg = raised;
      notification-fg = text;
      notification-error-bg = raised;
      notification-error-fg = error;
      notification-warning-bg = raised;
      notification-warning-fg = warning;
      completion-group-bg = page;
      completion-group-fg = muted;
      completion-bg = raised;
      completion-fg = text;
      completion-highlight-bg = secondary;
      completion-highlight-fg = text;
      index-bg = page;
      index-fg = text;
      index-active-bg = secondary;
      index-active-fg = text;
      inputbar-bg = raised;
      inputbar-fg = text;
      statusbar-bg = raised;
      statusbar-fg = muted;
      # A match is the live thing on the page; the others are only found.
      highlight-color = "${secondary}99";
      highlight-active-color = "${accent}73";
      highlight-fg = text;
      render-loading = "true";
      render-loading-fg = muted;
      render-loading-bg = page;
      # The document is printed on the ground: its white becomes page, its
      # black the ground's ink.
      recolor = "true";
      recolor-lightcolor = page;
      recolor-darkcolor = text;
      recolor-keephue = "true";
      selection-clipboard = "clipboard";
    };
  };
}
