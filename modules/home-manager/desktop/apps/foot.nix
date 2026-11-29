{ lib, config, ... }:
let
  t = config.lib.graphideTheme;
  bare = lib.removePrefix "#";
in
{
  programs.foot = lib.mkIf config.programs.foot.enable {
    server.enable = true;
    settings = {
      main = {
        font = "${t.fonts.mono.family}:size=${toString t.fonts.mono.size}";
        dpi-aware = true;
      };
      colors = with t.c; {
        alpha = 1;
        background = bare page;
        foreground = bare text;
        selection-background = bare secondary;
        selection-foreground = bare text;
        cursor = "${bare onAccent} ${bare accent}";
        urls = bare link;
        flash = bare warning;
        flash-alpha = 0.4;
      } // lib.listToAttrs (lib.imap0 (i: v:
        lib.nameValuePair (if i < 8 then "regular${toString i}" else "bright${toString (i - 8)}") (bare v)) t.ansi);
    };
  };
}
