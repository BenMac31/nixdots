{ lib, config, pkgs, ... }:
let
  pool = config.services.ai-pool;
  claude = pkgs.writeShellScriptBin "t3code-claude" ''
    exec ${pool.command} claude "$@"
  '';
  antigravity = pkgs.unfree.callPackage ../../../../pkgs/antigravity-cli.nix { };
  # agy through the pool instead of its own Google sign-in. The pool
  # (CLIProxyAPI on XiaServer) holds Antigravity credentials and serves the
  # same gemini-4-* models over the Gemini wire protocol, so agy reaches them
  # with this machine's pool key and no sign-in of its own.
  #
  # agy's route for that is `modelProvider: "gemini"` in settings.json plus
  # GEMINI_API_KEY and GOOGLE_GEMINI_BASE_URL (its 1.5.x changelog). --settings
  # is merged over the saved settings.json and never written back, so the model,
  # editor mode and trusted workspaces a session saved still apply, and a plain
  # `agy` outside T3 keeps using its own sign-in.
  #
  # T3's ACP profile also needs Gemini API-key auth. Its default Google
  # sign-in makes session/new require OAuth even with these CLI overrides.
  agy = pkgs.writeShellScriptBin "t3code-agy" ''
    key="''${GRAPHIDE_POOL_KEY:-}"
    file="''${GRAPHIDE_POOL_KEY_FILE:-''${XDG_CONFIG_HOME:-$HOME/.config}/graphide/pool-key}"
    if [ -z "$key" ] && [ -r "$file" ]; then
      read -r key < "$file" || true
    fi
    if [ -z "$key" ]; then
      echo "t3code-agy: this machine has no pool key ($file). Store one with: ai-pool setup < FILE" >&2
      exit 1
    fi
    # The pool's key must be the only thing agy can authenticate with.
    unset GOOGLE_API_KEY GOOGLE_APPLICATION_CREDENTIALS AGY_ADC_AUTH AGY_ACCOUNT
    export GEMINI_API_KEY="$key"
    export GOOGLE_GEMINI_BASE_URL="''${GRAPHIDE_POOL_URL:-${pool.url}}"
    export GRAPHIDE_POOL_ACTIVE=1
    exec ${lib.getExe antigravity} --settings '{"modelProvider":"gemini"}' "$@"
  '';
  # T3 validates the executable basename before probing the CLI.
  agyProviderPath = "${config.home.homeDirectory}/.t3/bin/antigravity/agy";
  cfg = config.ai.t3code;
  # T3 owns settings.json at runtime, so Nix folds these in on activation
  # rather than writing the whole file. Codex is left out: it already reaches
  # the pool through /etc/codex/requirements.toml.
  providerInstances =
    lib.optionalAttrs pool.enable {
      claudeAgent = {
        driver = "claudeAgent";
        config.binaryPath = lib.getExe claude;
      };
    }
    // lib.optionalAttrs cfg.antigravity {
      antigravity = {
        driver = "antigravity";
        enabled = true;
        config = {
          binaryPath = if pool.enable then agyProviderPath else lib.getExe antigravity;
          authMethod = if pool.enable then "gemini-api-key" else "oauth-personal";
        };
      };
    };
  useTheme = cfg.theme && config.desktop.graphideTheme.enable;
  themeFile = pkgs.writeText "t3code-theme-graphide.json"
    (builtins.toJSON (import ./t3code-theme.nix {
      inherit lib;
      graphideTheme = config.lib.graphideTheme;
    }));
  settingsPatchData =
    lib.optionalAttrs (providerInstances != { }) { inherit providerInstances; }
    // lib.optionalAttrs useTheme {
      defaultTheme = "graphide";
      # Follow the desktop's live color-scheme (dconf prefer-dark/prefer-light,
      # managed by desktop.graphideTheme), so basalt <-> sandstone flips live
      # without restarting T3.
      defaultAppearance = "system";
    };
  settingsPatch = pkgs.writeText "t3code-settings-patch.json"
    (builtins.toJSON settingsPatchData);
in
{
  options = {
    ai.t3code = {
      enable = lib.mkEnableOption "the T3 Code desktop app";
      antigravity = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = ''
          Turn on T3's Antigravity provider and point it at our own build of
          Google's agy CLI, which serves the Gemini 4 models (Neon, Carbon,
          Argon, Hydrogen) plus Claude and GPT-OSS through a Google account.

          Both halves have to come from here. T3 ships the driver in
          DEFAULT_DISABLED_PROVIDER_DRIVERS and hides its `enabled` flag from
          the settings form, so nothing in the UI switches it on; and the
          runtime T3 would otherwise download from Google's auto-updater is
          linked against /lib64/ld-linux-x86-64.so.2, which does not exist
          here.

          With `services.ai-pool.enable`, T3 gets agy through the pool
          (`t3code-agy`), so it needs no sign-in of its own and draws on the
          pooled Antigravity accounts. The pool serves the Gemini 4 families
          and Gemini 3.8 Flash. The CLI also lists older Gemini models.
          Without the pool, agy signs in to a Google account itself and T3
          reads the OAuth token it writes.
        '';
      };
      vimComposer = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = ''
          Give the chat composer vim modes, by inlining
          pkgs/t3code/vim-composer.js into T3's renderer.

          T3's own keybindings cannot do this: a binding is one key plus
          modifiers with no modal state, and the command registry holds no
          text-editing command at all.

          Turn this off to run a stock T3. There is also a runtime switch that
          needs no rebuild: __t3vim.disable() in devtools, or
          localStorage['t3code:vim-composer'] = 'off'.
        '';
      };
      fifoSidebar = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = ''
          Order T3's sidebar active inbox (and working/boring-sidebar lists)
          FIFO instead of LIFO, by patching Sidebar.logic-*.js and
          entities-*.js inside app.asar.

          Oldest waiting threads stay at the top of the inbox, and newly
          completed or returned threads append to the bottom instead of jumping
          above existing work. Pinned, Snoozed, and Settled keep their stock
          order.

          Turn this off to restore stock LIFO sorting, or toggle at runtime
          without a rebuild via localStorage['t3code:sidebar-fifo'] = 'off'.
        '';
      };
      idleOnlySidebar = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = ''
          Allow marking threads (via right-click or multi-select context menu)
          as "Only show when clear", by patching main-*.js inside app.asar.

          Marked threads stay hidden in a collapsed "When clear" shelf while
          any other non-pinned thread is active, and automatically appear in
          the active inbox once everything else is working, settled, or snoozed.

          Turn this off to restore stock sidebar behavior, or toggle at runtime
          without a rebuild via localStorage['t3code:sidebar-idle-only'] = 'off'.
        '';
      };
      refreshAgent = lib.mkEnableOption "Refresh agent in the thread menu and Vim’s Space a r" // {
        default = true;
      };
      localAcpIcons = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = ''
          Allow local ACP provider instances to supply a custom `registryIconUrl`
          (including inline `data:image/svg+xml` or `data:image/png` URIs) rendered
          in full color across the sidebar, model picker, and composer.
        '';
      };
      keybindings = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = ''
          Install pkgs/t3code/keybindings.json as T3's keybindings table: the
          half of Graphide's keys that are one chord, which T3's own layer can
          hold. The sequences (<leader>, <C-w>, g, the list's dd) and every
          modal key are vim-composer.js's, and reach T3 through the private
          Ctrl+Alt+Shift chords this table binds.

          It is the whole table, not a patch, because T3 appends its own
          default for any command no row holds: a key left out comes back on
          the next start.

          Turn this off to keep whatever is in ~/.t3/userdata/keybindings.json.
          What was there before Nix first wrote it is kept beside it as
          keybindings.json.before-nix.
        '';
      };
      theme = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = ''
          Generate T3 Code's Graphide theme from desktop.graphideTheme
          (following programs.graphide-shell.palette and .scheme: basalt dark
          and sandstone light), install it as a regular file in
          ~/.t3/userdata/themes/graphide.json (T3 rejects symlinks with
          O_NOFOLLOW), and point settings.json's defaultTheme at "graphide"
          with defaultAppearance = "system" so basalt <-> sandstone follows
          the desktop's live color-scheme without restarting T3.
        '';
      };
      telemetryHook = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = ''
          Inline pkgs/t3code/telemetry-hook.js into T3's renderer for zero-keylogging
          per-thread composing/reading/reviewing/waiting telemetry posted to local
          ActivityWatch. Turn off at runtime with localStorage['t3code:telemetry-hook'] = 'off'.
        '';
      };
    };
  };
  config = lib.mkIf cfg.enable (lib.mkMerge [
    {
      home.packages = [
        (pkgs.callPackage ../../../../pkgs/t3code {
          inherit (cfg) vimComposer fifoSidebar idleOnlySidebar refreshAgent localAcpIcons telemetryHook;
        })
      ];
      xdg.mimeApps.defaultApplications = {
        "x-scheme-handler/t3code" = "t3code.desktop";
      };
    }
    (lib.mkIf cfg.antigravity {
      # `agy` is the vendor's own binary, so a session outside T3 still signs
      # in to a Google account; `t3code-agy` beside it is the pool's route.
      home.packages = [ antigravity ] ++ lib.optional pool.enable agy;
    })
    (lib.mkIf useTheme {
      home.activation.t3codeTheme = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
        run ${lib.getExe pkgs.python3} ${./t3code-theme.py} \
          "$HOME/.t3/userdata/themes/graphide.json" ${themeFile}
      '';
    })
    (lib.mkIf (settingsPatchData != { }) {
      home.activation.t3codeProviders = lib.hm.dag.entryAfter
        ([ "writeBoundary" ] ++ lib.optional useTheme "t3codeTheme") ''
        ${lib.optionalString (cfg.antigravity && pool.enable) ''
          run mkdir -p "$(dirname "${agyProviderPath}")"
          run ln -sfn "${lib.getExe agy}" "${agyProviderPath}"
        ''}
        run ${lib.getExe pkgs.python3} ${./t3code-settings.py} \
          "$HOME/.t3/userdata/settings.json" ${settingsPatch}${lib.optionalString (cfg.antigravity && pool.enable) " --pool-antigravity"}
      '';
    })
    (lib.mkIf cfg.keybindings {
      home.activation.t3codeKeys = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
        run ${lib.getExe pkgs.python3} ${./t3code-keys.py} \
          "$HOME/.t3/userdata/keybindings.json" ${../../../../pkgs/t3code/keybindings.json}
      '';
    })
  ]);
}
