{ config, ... }:

{
  services.swaync = {
    enable = true;

    settings = {
      positionX = "right";
      positionY = "top";
      layer = "overlay";
      "control-center-layer" = "top";
      "layer-shell" = true;
      cssPriority = "user";
      "control-center-margin-top" = 16;
      "control-center-margin-bottom" = 16;
      "control-center-margin-right" = 16;
      "control-center-margin-left" = 0;
      "notification-icon-size" = 20;
      "notification-body-image-height" = 100;
      "notification-body-image-width" = 200;
      timeout = 5;
      "timeout-low" = 5;
      "timeout-critical" = 0;
      "fit-to-screen" = false;
      "control-center-width" = 480;
      "notification-window-width" = 400;
      "keyboard-shortcuts" = true;
      "image-visibility" = "when-available";
      "transition-time" = 200;
      "hide-on-clear" = false;
      "hide-on-action" = true;
      "action-icons" = false;
      scripts = {};
    };

    # The shell's notes when the shell is not here: an inset on the page's
    # ground in one hairline, square and opaque, the teal for the action.
    style = let t = config.lib.graphideTheme; in with t.c; ''
      * {
        font-family: "${t.fonts.ui.family}";
        font-weight: 500;
        font-size: ${toString (t.fonts.ui.size + 1)}pt;
        border-radius: 0;
        box-shadow: none;
        text-shadow: none;
      }

      .notification-row { outline: none; margin: 8px 8px 0; }
      .notification-row:last-child { margin-bottom: 8px; }

      .notification {
        border: 1px solid ${rule};
        background: ${raised};
        padding: 0;
      }

      .notification-default-action {
        margin: 0;
        padding: 12px;
        color: ${text};
        background: transparent;
      }
      .notification-default-action:hover { background: ${secondary}; }

      .summary { color: ${text}; font-weight: 600; }
      .body { color: ${soft}; }
      .app-name, .time { color: ${muted}; font-style: italic; }

      .close-button {
        background: transparent;
        color: ${muted};
        border: none;
        padding: 4px;
        min-width: 24px;
        min-height: 24px;
      }
      .close-button:hover { background: ${secondary}; color: ${text}; }

      /* A real failure only: the frame takes the red, the type stays its size. */
      .urgency-critical .notification { border-color: ${error}; }

      .notification-action {
        border: none;
        border-top: 1px solid ${rule};
        background: transparent;
        color: ${link};
        padding: 8px 12px;
      }
      .notification-action:hover { background: ${secondary}; }

      notificationwindow, blankwindow, .blank-window { background: transparent; }

      .control-center {
        background: ${page};
        border: 1px solid ${rule};
        padding: 15px;
        min-width: 480px;
      }
      .control-center-list { background: transparent; }

      .control-center-dnd {
        background: ${sunken};
        border: 1px solid ${rule};
        padding: 2px;
        margin-bottom: 10px;
      }
      .control-center-dnd slider { background: ${muted}; min-width: 40px; }
      .control-center-dnd:checked { background: ${sunken}; }
      .control-center-dnd:checked slider { background: ${accent}; }

      .control-center-clear-all {
        background: ${raised};
        border: 1px solid ${rule};
        color: ${text};
        padding: 8px 16px;
        margin-top: 10px;
      }
      .control-center-clear-all:hover { background: ${secondary}; }

      .control-center .notification-row { margin: 0 0 8px; }
      .control-center .notification-row:last-child { margin-bottom: 0; }
    '';
  };
}
