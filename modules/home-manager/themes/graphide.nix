{ config, lib, pkgs, inputs, options, ... }:
let
  cfg = config.desktop.graphideTheme;
  shell = config.programs.graphide-shell;
  # The shell's palette when the shell is here, so the two change together;
  # otherwise the brand's dark ground.
  hasShell = options.programs ? graphide-shell;
  scheme = if hasShell then shell.scheme else "basalt";
  palette = if hasShell then shell.palette
    else (import "${inputs.graphide-tools}/nix/home-manager/quickshell/palettes.nix").${scheme};
  dark = scheme == "basalt";

  # What the palette lacks for a terminal and an editor. Per ground, one OKLCH
  # lightness and one chroma for all six hues (basalt L 0.72 C 0.075, bright
  # L 0.80 C 0.065; sandstone L 0.475 C 0.08, bright L 0.39 C 0.07); red,
  # yellow and cyan take the hues of error, warning and accent, green 135,
  # blue 250, magenta 330. Each is 4.9:1 or more against page. The diff
  # grounds are a hue mixed 12 to 24% into page, in OKLab.
  allPalettes = import "${inputs.graphide-tools}/nix/home-manager/quickshell/palettes.nix";
  derivedByScheme = {
    basalt = {
      red = "#cf9389"; brightRed = "#e5afa5"; yellow = "#bf9f6f"; brightYellow = "#d6b98f";
      green = "#90b080"; brightGreen = "#acc89e"; cyan = "#6cb4a8"; brightCyan = "#8eccc1";
      blue = "#81a9d2"; brightBlue = "#9ec2e7"; magenta = "#c094bb"; brightMagenta = "#d6afd2";
      addBg = "#2b2e26"; deleteBg = "#332a27"; changeBg = "#25282a"; textBg = "#31383e";
    };
    sandstone = {
      red = "#834a42"; brightRed = "#65352f"; yellow = "#755622"; brightYellow = "#5a4012";
      green = "#486637"; brightGreen = "#344d26"; cyan = "#136b5f"; brightCyan = "#015147";
      blue = "#375f88"; brightBlue = "#254769"; magenta = "#764b72"; brightMagenta = "#5a3757";
      addBg = "#cccdbd"; deleteBg = "#d8c8be"; changeBg = "#d1d2cf"; textBg = "#bbc2c5";
    };
  };

  paletteFor = s:
    let p = if s == scheme then palette else allPalettes.${s};
    in p // derivedByScheme.${s} // {
      # Teal as type: the accent itself is under 4.5:1 on sandstone.
      link = if s == "basalt" then p.accent else p.accentSoft;
    };

  schemes = {
    basalt = paletteFor "basalt";
    sandstone = paletteFor "sandstone";
  };

  c = schemes.${scheme};

  # The sixteen terminal colours. Black and white are the ground's own inks;
  # on sandstone "white" stays legible ink rather than vanishing into the page.
  ansi = with c; [
    (if dark then secondary else text) red green yellow blue magenta cyan soft
    muted brightRed brightGreen brightYellow brightBlue brightMagenta brightCyan
    (if dark then text else soft)
  ];

  garamond = inputs.graphide-tools.packages.${pkgs.stdenv.hostPlatform.system}.eb-garamond-variable;
  fonts = {
    # Garamond's x-height is 0.40 em to Inter's 0.55, so it is set larger
    # than Inter's 10 to read as well; Medium, as the shell sets it.
    ui = { family = "EB Garamond"; style = "Medium"; size = 12; package = garamond; };
    mono = { family = "JetBrains Mono"; size = 10; package = pkgs.jetbrains-mono; };
    # What a web page gets when it asks for sans-serif: a page's own face,
    # not the interface's, so it stays a sans.
    sans = { family = "Inter"; package = pkgs.inter; };
    # Nerd Font glyphs, for the waybar fallback's formats only.
    glyphs = { family = "JetBrainsMono Nerd Font"; };
  };

  gtkCss = with c; ''
    @define-color window_bg_color ${page};
    @define-color window_fg_color ${text};
    @define-color view_bg_color ${page};
    @define-color view_fg_color ${text};
    @define-color headerbar_bg_color ${page};
    @define-color headerbar_fg_color ${text};
    @define-color headerbar_border_color ${rule};
    @define-color headerbar_backdrop_color ${page};
    @define-color sidebar_bg_color ${raised};
    @define-color sidebar_fg_color ${text};
    @define-color sidebar_backdrop_color ${raised};
    @define-color secondary_sidebar_bg_color ${raised};
    @define-color secondary_sidebar_fg_color ${text};
    @define-color card_bg_color ${raised};
    @define-color card_fg_color ${text};
    @define-color popover_bg_color ${raised};
    @define-color popover_fg_color ${text};
    @define-color dialog_bg_color ${raised};
    @define-color dialog_fg_color ${text};
    @define-color thumbnail_bg_color ${raised};
    @define-color thumbnail_fg_color ${text};
    @define-color accent_bg_color ${accent};
    @define-color accent_fg_color ${onAccent};
    @define-color accent_color ${link};
    @define-color theme_bg_color ${page};
    @define-color theme_fg_color ${text};
    @define-color theme_base_color ${page};
    @define-color theme_text_color ${text};
    /* A selected row is secondary, as in the shell; teal is for the live one. */
    @define-color theme_selected_bg_color ${secondary};
    @define-color theme_selected_fg_color ${text};
    @define-color theme_unfocused_selected_bg_color ${secondary};
    @define-color theme_unfocused_selected_fg_color ${text};
    @define-color insensitive_fg_color ${grey};
    @define-color borders ${rule};
    @define-color unfocused_borders ${rule};
    @define-color shade_color transparent;
    @define-color scrollbar_outline_color transparent;
    @define-color error_color ${error};
    @define-color error_bg_color ${error};
    @define-color error_fg_color ${page};
    @define-color warning_color ${warning};
    @define-color warning_bg_color ${warning};
    @define-color warning_fg_color ${page};
    @define-color success_color ${good};
    @define-color success_bg_color ${good};
    @define-color success_fg_color ${page};
    @define-color destructive_color ${error};
    @define-color destructive_bg_color ${error};
    @define-color destructive_fg_color ${page};

    /* Square corners. A radio keeps its circle: square, it reads as a check. */
    * { border-radius: 0; }
    radio, checkbutton > radio, check.radio { border-radius: 9999px; }

    /* No shadows: a window, a popover and a card stand off the page by their
       ground and one hairline. */
    decoration, window.csd, window.solid-csd { box-shadow: 0 0 0 1px @borders; }
    popover > contents, popover.background > contents, menu, .menu, .context-menu,
    tooltip, .tooltip, window.dialog, messagedialog, .osd, toast {
      box-shadow: none; border: 1px solid @borders;
    }
    .card, list.boxed-list, list.content { box-shadow: none; border: 1px solid @borders; }
  '';

  # Highlight stays the accent: Fusion fills a progress bar and a checked box
  # with it, which a quiet secondary would hide.
  # Qt palette roles in QPalette order: WindowText Button Light Midlight Dark
  # Mid Text BrightText ButtonText Base Window Shadow Highlight
  # HighlightedText Link LinkVisited AlternateBase NoRole ToolTipBase
  # ToolTipText PlaceholderText Accent.
  # Light and Dark are the bevel's two edges, so they turn about with the ground.
  qtRoles = ink: lib.concatStringsSep ", " (with c; [
    ink raised (if dark then secondary else raised) (if dark then secondary else raised)
    (if dark then sunken else rule) rule
    ink text ink page page rule
    accent onAccent link accentSoft raised page
    raised text muted accent
  ]);
  qtFont = f: weight: ''"${f.family},${toString f.size},-1,5,${toString weight},0,0,0,0,0"'';
in {
  options.desktop.graphideTheme.enable = lib.mkEnableOption "Graphide's brand on every application, from the shell's palette";
  config = lib.mkMerge [
    { desktop.graphideTheme.enable = lib.mkDefault config.desktop.enable; }
    (lib.mkIf cfg.enable {
      # For modules that need more than base16 says: the derived hues, the
      # terminal's sixteen, both grounds, and the two faces.
      lib.graphideTheme = { inherit c ansi fonts dark scheme schemes; };

      # base00 page, 01 raised, 02 secondary, 03 grey, 04 muted, 05 text,
      # 08 error, 0A warning, 0C accent and 0F accentSoft are what other
      # modules rely on; the brand has no ink beyond text for 06 and 07.
      colorScheme = {
        slug = "graphide-${scheme}";
        name = "Graphide ${scheme}";
        author = "Graphide";
        variant = if dark then "dark" else "light";
        palette = lib.mapAttrs (_: lib.removePrefix "#") (with c; {
          base00 = page; base01 = raised; base02 = secondary; base03 = grey;
          base04 = muted; base05 = text; base06 = text; base07 = text;
          base08 = error; base09 = yellow; base0A = warning; base0B = green;
          base0C = accent; base0D = blue; base0E = magenta; base0F = accentSoft;
        });
      };

      gtk = {
        theme = { package = pkgs.adw-gtk3; name = if dark then "adw-gtk3-dark" else "adw-gtk3"; };
        # Papirus with grey folders: its blue folders were the loudest thing
        # in a file chooser, and teal is kept for what is live.
        iconTheme = {
          package = pkgs.papirus-icon-theme.override { color = "grey"; };
          name = if dark then "Papirus-Dark" else "Papirus-Light";
        };
        font = { name = "${fonts.ui.family} ${fonts.ui.style}"; inherit (fonts.ui) size package; };
        gtk3.extraCss = gtkCss;
        gtk4.extraCss = gtkCss;
        gtk3.extraConfig.gtk-application-prefer-dark-theme = dark;
      };
      dconf.settings."org/gnome/desktop/interface" = {
        color-scheme = if dark then "prefer-dark" else "prefer-light";
        monospace-font-name = "${fonts.mono.family} ${toString fonts.mono.size}";
      };

      # A plain arrow with a square tip, in the ground's text ink.
      home.pointerCursor = {
        enable = true;
        package = pkgs.bibata-cursors;
        name = if dark then "Bibata-Original-Ice" else "Bibata-Original-Classic";
        gtk.enable = true;
      };

      qt = {
        platformTheme.name = "qtct";
        style.name = "Fusion";
        qt5ctSettings = {
          Appearance = {
            color_scheme_path = "${config.xdg.configHome}/qt5ct/colors/graphide.conf";
            custom_palette = true; icon_theme = config.gtk.iconTheme.name; style = "Fusion";
          };
          # QSettings treats unquoted commas as a list, not a font description.
          # 57 is Medium on Qt 5's weight scale; Qt 6 reads it the same way.
          Fonts = { fixed = qtFont fonts.mono 50; general = qtFont fonts.ui 57; };
          # Preserve the existing Qt interaction preferences; only appearance changes.
          Interface = {
            activate_item_on_single_click = 1; buttonbox_layout = 0;
            cursor_flash_time = 1000; dialog_buttons_have_icons = 1;
            double_click_interval = 400; keyboard_scheme = 2;
            menus_have_icons = true; show_shortcuts_in_context_menus = true;
            toolbutton_style = 4; underline_shortcut = 1; wheel_scroll_lines = 3;
          };
          Troubleshooting.force_raster_widgets = 1;
        };
        qt6ctSettings = config.qt.qt5ctSettings;
      };
      xdg.configFile."qt5ct/colors/graphide.conf".text = ''
        [ColorScheme]
        active_colors=${qtRoles c.text}
        inactive_colors=${qtRoles c.text}
        disabled_colors=${qtRoles c.grey}
      '';

      # Manage just the theme file, not the directory containing IME profiles
      # and dictionaries which fcitx writes at runtime.
      xdg.configFile.fcitx5 = lib.mkIf (config.desktop.japanese.enable && config.desktop.japanese.input.enable) {
        recursive = true;
      };
      i18n.inputMethod.fcitx5 = lib.mkIf (config.desktop.japanese.enable && config.desktop.japanese.input.enable) {
        settings.addons.classicui.globalSection.Theme = "graphide";
        themes.graphide.theme = with c; {
          Metadata = { Name = "Graphide"; Author = "Graphide"; Version = "2"; };
          # The candidate is chosen, not live: a selected row, as in the shell.
          InputPanel = {
            Font = "${fonts.ui.family} ${fonts.ui.style} ${toString (fonts.ui.size + 1)}"; NormalColor = text;
            HighlightCandidateColor = text; HighlightColor = text;
            HighlightBackgroundColor = secondary; Spacing = 4;
          };
          "InputPanel/Background" = { Color = raised; BorderColor = rule; BorderWidth = 1; };
          "InputPanel/Highlight".Color = secondary;
          "InputPanel/TextMargin" = { Left = 10; Right = 10; Top = 6; Bottom = 6; };
          Menu = { Font = "${fonts.ui.family} ${fonts.ui.style} ${toString fonts.ui.size}"; NormalColor = text; HighlightCandidateColor = text; };
          "Menu/Background" = { Color = raised; BorderColor = rule; BorderWidth = 1; };
          "Menu/Highlight".Color = secondary;
          "Menu/Separator".Color = rule;
          "Menu/TextMargin" = { Left = 10; Right = 10; Top = 6; Bottom = 6; };
        };
      };
    })
  ];
}
