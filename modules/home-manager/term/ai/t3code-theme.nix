# Build T3 Code's Graphide theme JSON directly from config.lib.graphideTheme
# (which follows programs.graphide-shell.palette and .scheme: basalt / sandstone).
#
# Both grounds are emitted into one theme (active ground in `colors`, opposite
# ground in `variants.<other>`), and every tinted surface is blended from the
# palette rather than hardcoded, so any palette or scheme change propagates
# automatically.
{ lib, graphideTheme }:
let
  inherit (graphideTheme) dark fonts schemes;
  basalt = schemes.basalt;
  sandstone = schemes.sandstone;
  active = if dark then basalt else sandstone;
  opposite = if dark then sandstone else basalt;

  hexDigits = {
    "0" = 0; "1" = 1; "2" = 2; "3" = 3; "4" = 4; "5" = 5; "6" = 6; "7" = 7;
    "8" = 8; "9" = 9; "a" = 10; "b" = 11; "c" = 12; "d" = 13; "e" = 14; "f" = 15;
  };
  hexChars = [ "0" "1" "2" "3" "4" "5" "6" "7" "8" "9" "a" "b" "c" "d" "e" "f" ];
  parseByte = s: off:
    let
      hi = hexDigits.${builtins.substring off 1 s};
      lo = hexDigits.${builtins.substring (off + 1) 1 s};
    in hi * 16 + lo;
  formatByte = n:
    let
      clamped = if n < 0 then 0 else if n > 255 then 255 else n;
    in (builtins.elemAt hexChars (clamped / 16))
       + (builtins.elemAt hexChars (clamped - (clamped / 16) * 16));
  # Linear sRGB channel blend: mix pct% of fg into bg -> "#rrggbb".
  mixHex = bgHex: fgHex: pct:
    let
      bg = lib.toLower (lib.removePrefix "#" bgHex);
      fg = lib.toLower (lib.removePrefix "#" fgHex);
      chan = off:
        let
          b = parseByte bg off;
          f = parseByte fg off;
        in formatByte ((b * (100 - pct) + f * pct + 50) / 100);
    in "#${chan 0}${chan 2}${chan 4}";

  rolesFor = p: {
    canvas = p.page;
    chrome = p.page;
    toolbar = p.page;
    toolbarForeground = p.text;
    toolbarBorder = p.rule;
    toolbarControl = p.raised;
    toolbarControlForeground = p.text;
    toolbarControlHover = p.secondary;
    surface = p.raised;
    surfaceRaised = p.raised;
    surfaceOverlay = p.raised;
    text = p.text;
    textMuted = p.muted;
    border = p.rule;
    input = p.sunken;
    focus = p.accent;
    accent = p.accent;
    accentForeground = p.onAccent;
    secondary = p.secondary;
    secondaryForeground = p.text;
    muted = p.sunken;
    mutedForeground = p.muted;
    placeholder = p.grey;
    secondaryLabel = p.muted;
    iconMuted = p.muted;
    error = p.error;
    errorForeground = p.onAccent;
    errorSurface = p.deleteBg;
    warning = p.warning;
    warningForeground = p.onAccent;
    warningSurface = mixHex p.page p.warning 14;
    update = p.good;
    updateForeground = p.onAccent;
    updateSurface = p.changeBg;
    accentSurface = mixHex p.page p.accent 12;
    accentSurfaceForeground = p.link;
    messageSurface = p.sunken;
    messageForeground = p.text;
    messageAction = p.raised;
    messageActionForeground = p.text;
    messageActionHover = p.secondary;
    codeBackground = p.sunken;
    codeForeground = p.text;
    searchMatchBackground = p.textBg;
    searchMatchForeground = p.text;
    searchMatchActiveBackground = p.accent;
    searchMatchActiveForeground = p.onAccent;
    sidebar = p.raised;
    sidebarForeground = p.text;
    sidebarMutedForeground = p.muted;
    sidebarControlSurface = p.sunken;
    sidebarRowHover = p.secondary;
    sidebarRowActive = p.secondary;
    sidebarRowSelected = p.secondary;
    sidebarBorder = p.rule;
    terminalBackground = p.sunken;
    terminalForeground = p.text;
    terminalCursor = p.accent;
    terminalSelection = mixHex p.sunken p.accent 24;
    terminalScrollbar = p.rule;
    terminalScrollbarHover = p.grey;
  };

  css = ''
    /* Graphide brand theme for T3 Code, generated from desktop.graphideTheme.
       Basalt (dark) and Sandstone (light), EB Garamond Medium for interface
       type, JetBrains Mono for code and composer, square corners, 1px rules,
       flat opaque surfaces with no glass or shadows. */
    :root {
      /* Square corners everywhere, matching GTK and graphide-shell. */
      --radius: 0px;
      --radius-xs: 0px;
      --control-radius: 0px;
      --spacing: 0.22rem;

      /* EB Garamond's x-height is 0.40em vs Inter's 0.55em, so UI steps sit
         slightly larger (DESIGN.md scale: 12, 13, 14, 16, 18, 25). */
      --text-2xs: 0.75rem;
      --text-xs: 0.8125rem;
      --text-sm: 0.9375rem;
      --text-base: 1rem;
      --text-lg: 1.125rem;
      --text-xl: 1.5rem;
      --text-xs--line-height: 1.35;
      --text-sm--line-height: 1.45;
      --text-base--line-height: 1.45;
      --text-lg--line-height: 1.3;
      --text-xl--line-height: 1.2;
      --leading-normal: 1.45;
      --leading-snug: 1.35;
      --leading-tight: 1.25;
      --tracking-tight: -0.01em;
      --tracking-tighter: -0.015em;
      --tracking-widest: 0em;
      --font-sans: "${fonts.ui.family}", "${fonts.sans.family}", ui-serif, Georgia, serif;
      --font-mono: "${fonts.mono.family}", ui-monospace, SFMono-Regular, Menlo, monospace;
      --font-size-prompt: 0.8125rem;
      --font-size-code: 0.78125rem;

      /* Layout measures. */
      --workspace-topbar-height: 36px;
      --workspace-titlebar-control-size: 1.5rem;
      --workspace-titlebar-control-gap: 0.5rem;
      --workspace-titlebar-scroll-fade-height: 0px;
      --workspace-gutter: 0.75rem;
      --chat-content-max-width: 53.75rem;
      --thread-details-panel-width: 21rem;
      --sidebar-width: 17rem;
      --sidebar-content-inset: 0.375rem;
      --sidebar-row-content-inset: 0.5rem;
      --sidebar-control-gap: 0.375rem;
      --command-shell-inset: 0.375rem;
      --command-content-inset: 0.75rem;
      --floating-content-inset: 0.5rem;

      /* Flat surfaces: no glass, no grain, no decorative fade. */
      --glass-blur: 0px;
      --glass-opacity: 100%;
      --glass-saturation: 1;
      --surface-grain: none;
      --app-scrollbar-width: 6px;

      /* Basalt (dark) tokens. */
      --gr-page: ${basalt.page};
      --gr-raised: ${basalt.raised};
      --gr-sunken: ${basalt.sunken};
      --gr-sel: ${basalt.secondary};
      --gr-rule: ${basalt.rule};
      --gr-text: ${basalt.text};
      --gr-soft: ${basalt.soft};
      --gr-muted: ${basalt.muted};
      --gr-grey: ${basalt.grey};
      --gr-accent: ${basalt.accent};
      --gr-accent-soft: ${basalt.link};
      --gr-on-accent: ${basalt.onAccent};
      --gr-add-bg: ${basalt.addBg};
      --gr-selected: color-mix(in srgb, var(--gr-accent) 30%, transparent);
    }

    :root:not(.dark) {
      /* Sandstone (light) tokens. */
      --gr-page: ${sandstone.page};
      --gr-raised: ${sandstone.raised};
      --gr-sunken: ${sandstone.sunken};
      --gr-sel: ${sandstone.secondary};
      --gr-rule: ${sandstone.rule};
      --gr-text: ${sandstone.text};
      --gr-soft: ${sandstone.soft};
      --gr-muted: ${sandstone.muted};
      --gr-grey: ${sandstone.grey};
      --gr-accent: ${sandstone.accent};
      --gr-accent-soft: ${sandstone.link};
      --gr-on-accent: ${sandstone.onAccent};
      --gr-add-bg: ${sandstone.addBg};
      --gr-selected: color-mix(in srgb, var(--gr-accent) 25%, transparent);
    }

    /* EB Garamond at Medium (500) reads cleanly on screen; keep mono at 400. */
    body { font-weight: 500; }
    code, pre, kbd, .composer-tiptap { font-weight: 400; }

    /* Flatness: no shadows, no backdrop blur. Focus rings stay. */
    [data-slot="sidebar-inner"], [data-slot="composer-host"],
    [data-user-message-bubble], [data-thread-details-card],
    [data-timeline-row-kind], .chat-markdown-codeblock,
    [data-slot="dialog-popup"], [data-slot="dialog-panel"],
    [data-slot="sheet-popup"], [data-slot="sheet-panel"],
    [data-slot="popover-popup"], [data-slot="menu-popup"],
    [data-slot="select-popup"], [data-slot="tooltip-popup"],
    [data-slot="button"], [data-slot="input"], [data-slot="select-trigger"],
    [data-slot="badge"], [data-thread-item], [data-chat-header] {
      box-shadow: none !important;
      backdrop-filter: none !important;
    }

    [data-slot="button"]:focus-visible,
    [data-slot="input"]:focus-visible,
    [data-slot="select-trigger"]:focus-visible {
      outline: 2px solid var(--gr-accent);
      outline-offset: -1px;
    }

    /* Controls: square corners, 1px rule hairlines. */
    [data-slot="button"] { min-height: 28px; border-radius: 0 !important; font-weight: 500; }
    [data-slot="input"], [data-slot="input-control"],
    [data-slot="textarea-control"], [data-slot="select-trigger"] {
      min-height: 28px;
      border-radius: 0 !important;
      border-color: var(--gr-rule) !important;
    }
    [data-slot="menu-item"], [data-slot="command-item"], [data-slot="menu-checkbox-item"] {
      min-height: 30px;
      border-radius: 0 !important;
    }

    /* Sidebar rows: square, selected row marked with a 2px teal left rule. */
    [data-thread-item], [data-sidebar-row] { border-radius: 0 !important; }
    [data-sidebar-row] { position: relative; }
    [data-sidebar-row][aria-current="page"]::before {
      content: "";
      position: absolute;
      left: 0;
      top: 0;
      bottom: 0;
      width: 2px;
      border-radius: 0;
      background: var(--gr-accent);
    }
    [data-sidebar-row]:focus-visible {
      outline: 1px solid var(--gr-accent);
      outline-offset: -1px;
    }

    /* Hairlines. */
    [data-slot="separator"] { background: var(--gr-rule) !important; }

    /* Tags and code chips: square, hairline. */
    [data-slot="badge"] { border-radius: 0 !important; font-weight: 600; }
    [data-slot="kbd"], kbd, [data-slot="context-chip"], .chat-markdown :not(pre) > code {
      font-family: var(--font-mono);
      font-size: 11.5px;
      line-height: 1.35;
      background: var(--gr-sunken);
      border: 1px solid var(--gr-rule);
      border-radius: 0;
      padding: 1px 5px;
    }
    [data-slot="kbd"], kbd { color: var(--gr-muted); }

    /* Section headings: italic sentence-case in muted ink (DESIGN.md). */
    [data-slot="sidebar-group-label"], [data-sidebar="group-label"],
    [data-sidebar="group"] > [data-slot="label"],
    [data-slot="settings-group"] > [data-slot="label"] {
      font-family: var(--font-sans) !important;
      font-style: italic !important;
      font-size: 13px !important;
      font-weight: 500 !important;
      letter-spacing: 0 !important;
      text-transform: none !important;
      color: var(--gr-muted) !important;
    }

    /* Headings and conversation prose. */
    .chat-markdown h1, .chat-markdown h2, .chat-markdown h3, .chat-markdown h4 {
      color: var(--gr-text);
      font-weight: 600;
      letter-spacing: -0.01em;
      line-height: 1.25;
    }
    .chat-markdown a { color: var(--gr-accent-soft); }
    [data-user-message-bubble] {
      border-radius: 0 !important;
      border: 1px solid var(--gr-rule) !important;
    }

    /* Sunken opaque composer well with square corners, growing to half the
       window before scrolling. */
    [data-slot="composer-shell"] {
      --chat-composer-outline: var(--gr-rule) !important;
      --chat-composer-glass-surface: var(--gr-sunken) !important;
      --chat-composer-attached-surface: var(--gr-sunken) !important;
      --chat-composer-highlight: transparent !important;
      --chat-composer-attached-seam: var(--gr-rule) !important;
      --glass-opacity: 100% !important;
    }
    [data-slot="composer-shell"]:focus-within {
      --chat-composer-outline: var(--gr-accent) !important;
    }
    [data-slot="composer-host"], [data-slot="composer-shell"]::before,
    [data-slot="composer-host"]::before, [data-slot="composer-host"]::after,
    [data-chat-composer-main-surface], [data-chat-composer-surface] {
      border-radius: 0 !important;
    }
    .composer-tiptap {
      font-family: var(--font-mono);
      font-size: 12.5px;
      line-height: 1.4;
      caret-color: var(--gr-accent);
      max-height: min(50dvh, 32rem) !important;
    }
    .composer-tiptap ::selection { background: var(--gr-selected); }
    .composer-tiptap [data-placeholder]::before,
    .composer-tiptap .is-empty::before { color: var(--gr-grey) !important; }

    /* Code blocks and cards. */
    .chat-markdown-codeblock {
      border-radius: 0 !important;
      border: 1px solid var(--gr-rule) !important;
      font-size: 12.5px;
    }
    [data-thread-details-card] {
      border-radius: 0 !important;
      border: 1px solid var(--gr-rule) !important;
    }

    /* Overlays: raised ground, 1px hairline, square corners. */
    [data-slot="dialog-popup"], [data-slot="popover-popup"],
    [data-slot="menu-popup"], [data-slot="select-popup"],
    [data-slot="sheet-popup"], [data-slot="tooltip-popup"] {
      border: 1px solid var(--gr-rule) !important;
      border-radius: 0 !important;
    }
    [data-chat-header] { border-bottom: 1px solid var(--gr-rule) !important; }

    /* Vim statusline, mode pills, and which-key bar follow the Graphide theme. */
    .t3vim-footer { font-family: var(--font-sans) !important; }
    .t3vim-mode, .t3vim-keys-row b, .t3vim-block { border-radius: 0 !important; }
    .t3vim-mode[data-mode="NORMAL"] {
      background: var(--gr-accent) !important;
      color: var(--gr-on-accent) !important;
    }
    .t3vim-mode[data-mode="INSERT"] {
      background: var(--gr-sel) !important;
      color: var(--gr-text) !important;
    }
    .t3vim-mode[data-mode="VISUAL"], .t3vim-mode[data-mode="V-LINE"] {
      background: var(--gr-add-bg) !important;
      color: var(--gr-text) !important;
    }

    /* Icons and scrollbars. */
    svg.lucide { stroke-width: 1.5; stroke-linecap: round; stroke-linejoin: round; }
    ::-webkit-scrollbar { width: 6px; height: 6px; }
    ::-webkit-scrollbar-track { background: transparent; }
    ::-webkit-scrollbar-thumb { background: var(--gr-rule); border-radius: 0; }
    ::-webkit-scrollbar-thumb:hover { background: var(--gr-grey); }
    [data-slot="scroll-area-thumb"] { background: var(--gr-rule) !important; border-radius: 0 !important; }
  '';
in
{
  version = 1;
  name = "Graphide";
  appearance = if dark then "dark" else "light";
  canvas = active.page;
  accent = active.accent;
  colors = rolesFor active;
  variants = {
    ${if dark then "light" else "dark"} = rolesFor opposite;
  };
  inherit css;
}
