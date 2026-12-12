{ lib, stdenv, fetchurl, dpkg, autoPatchelfHook, makeShellWrapper, wrapGAppsHook3
, python3
, alsa-lib, at-spi2-atk, at-spi2-core, cairo, cups, dbus, expat, glib, gtk3
, libdrm, libgbm, libnotify, libsecret, libuuid, libxkbcommon, mesa, nspr, nss
, pango, systemd, libGL, vulkan-loader, xdg-utils
, libx11, libxcomposite, libxdamage, libxext, libxfixes, libxrandr
, libxscrnsaver, libxtst, libxcb, libxshmfence

# Inline ./vim-composer.js into the renderer, giving the chat composer vim
# modes. T3's own keybinding layer cannot do this: a binding is one key plus
# modifiers with no modal state, and its command registry holds no
# text-editing command at all. Set this false to get a stock T3 back; the
# build also fails loudly rather than shipping a half-patched bundle if a T3
# release moves the renderer entry point.
, vimComposer ? true

# Patch T3's sidebar thread sorting from LIFO (newest at top) to FIFO (oldest
# waiting thread at top, newly completed/returned threads appended to the
# bottom). Fails loudly if a T3 release rewrites the sidebar sort helpers.
, fifoSidebar ? true

# Patch T3's sidebar so threads marked "Only show when clear" stay tucked in a
# collapsed "When clear" shelf while any other non-pinned thread is active,
# and automatically appear in Active once everything else is working or settled.
, idleOnlySidebar ? true

, refreshAgent ? true

# Allow local ACP provider instances to specify a custom `registryIconUrl`
# (including inline `data:image/svg+xml` / `data:image/png` URIs) rendered in
# full color without being restricted to the upstream registry CDN.
, localAcpIcons ? true

# Remove this backport when the packaged T3 release isolates Antigravity sessions.
, antigravityIsolation ? true

# Remove this backport once #45102 + #45769 land in a packaged T3 release.
, antigravitySubagentSettlement ? true

# Point ACP agents at T3's terminal route (`acp-mcp-call`) when `agy` lists a
# t3-code tool it cannot call (`tool delegate_task is not enabled for server
# t3-code`). See patch-acp-mcp-fallback.py for when `agy` does this.
, acpMcpFallback ? true

# Inline ./telemetry-hook.js into the renderer for zero-keylogging human
# composing/reading/reviewing/waiting telemetry posted to local ActivityWatch.
, telemetryHook ? true

# Piggyback KPI classification on T3's sanctioned generateThreadTitle pipeline
# and keep non-KPI threads in a collapsed (peekable) "After KPI" shelf (with
# notifications suppressed) until xiaserver/checkin reports free_for_day or
# free_for_week. Working threads stay visible while running.
, kpiGate ? true

# Unified Thread Attention system (Critical alerts + 45s dismissable chime,
# High Priority tier, Background Agents tab with Alt+Shift / Alt+Z..M, Todo
# priority sync, When clear shelf, and After KPI shelf) backed by local
# telemetry-enricher (127.0.0.1:5601/api/thread-attention/*). Supersedes the
# separate idle-only and kpi-gate sidebar patches when enabled.
, threadAttention ? true
}:

stdenv.mkDerivation rec {
  pname = "t3code";
  version = "0.1.12";

  src = fetchurl {
    url = "https://github.com/pingdotgg/t3code/releases/download/v${version}/T3-Code-${version}-amd64.deb";
    sha256 = "c1ca3e656e12ba10377513e9bbe20a5112540cda9601e21c70b85ba7c53f1b29";
  };

  nativeBuildInputs = [ dpkg autoPatchelfHook makeShellWrapper wrapGAppsHook3 ];

  buildInputs = [
    alsa-lib at-spi2-atk at-spi2-core cairo cups dbus expat glib gtk3 libdrm
    libgbm libnotify libsecret libuuid libxkbcommon mesa nspr nss pango
    stdenv.cc.cc.lib systemd vulkan-loader
    libx11 libxcomposite libxdamage libxext libxfixes
    libxrandr libxscrnsaver libxtst libxcb libxshmfence
  ];

  dontWrapGApps = true;

  unpackPhase = "dpkg-deb -x $src .";

  # vim-composer.js and keybindings.json are one key table split in two: the
  # plugin reaches a T3 command by dispatching a private Ctrl+Alt+Shift chord
  # that the table binds. A sequence pointing at an unbound chord eats the key
  # and does nothing, and nothing else would notice.
  doCheck = vimComposer || fifoSidebar || idleOnlySidebar || localAcpIcons || antigravitySubagentSettlement || acpMcpFallback || telemetryHook || kpiGate || threadAttention;
  checkPhase = ''
    runHook preCheck
    ${lib.optionalString vimComposer ''
      ${python3.interpreter} ${./check-chords.py} ${./vim-composer.js} ${./keybindings.json}
    ''}
    ${lib.optionalString fifoSidebar ''
      ${python3.interpreter} ${./test-fifo-sidebar.py} ${./patch-fifo-sidebar.py}
    ''}
    ${lib.optionalString (idleOnlySidebar && !threadAttention) ''
      ${python3.interpreter} ${./test-idle-only-sidebar.py} ${./patch-idle-only-sidebar.py}
    ''}
    ${lib.optionalString localAcpIcons ''
      ${python3.interpreter} ${./test-local-acp-icons.py} ${./patch-local-acp-icons.py}
    ''}
    ${lib.optionalString antigravitySubagentSettlement ''
      ${python3.interpreter} ${./test-antigravity-subagent-settlement.py} ${./patch-antigravity-subagent-settlement.py}
    ''}
    ${lib.optionalString acpMcpFallback ''
      ${python3.interpreter} ${./test-acp-mcp-fallback.py} ${./patch-acp-mcp-fallback.py}
    ''}
    ${lib.optionalString telemetryHook ''
      ${python3.interpreter} ${./test-telemetry-hook.py} ${./inject-telemetry.py} ${./telemetry-hook.js} ${./inject-vim.py}
    ''}
    ${lib.optionalString kpiGate ''
      ${python3.interpreter} ${./test-kpi-gate-server.py} ${./patch-kpi-gate-server.py}
    ''}
    ${lib.optionalString (kpiGate && !threadAttention) ''
      ${python3.interpreter} ${./test-kpi-gate-sidebar.py} ${./patch-kpi-gate-sidebar.py} ${./patch-idle-only-sidebar.py}
    ''}
    ${lib.optionalString threadAttention ''
      ${python3.interpreter} ${./test-attention-sidebar.py} ${./patch-attention-sidebar.py} ${./inject-attention.py} ${./thread-attention.js}
    ''}
    runHook postCheck
  '';

  installPhase = ''
    runHook preInstall
    mkdir -p $out/lib $out/bin $out/share
    cp -r "opt/T3 Code (Beta)" $out/lib/t3code
    find $out/lib/t3code -depth \( -name '*musl*' -o -name 'linux-arm64' -o -name '*linux-arm64*' \) -exec rm -rf {} +
    cp -r usr/share/icons $out/share/
    install -Dm644 usr/share/applications/t3code.desktop $out/share/applications/t3code.desktop
    substituteInPlace $out/share/applications/t3code.desktop \
      --replace-fail 'Exec="/opt/T3 Code (Beta)/t3code"' "Exec=t3code"
    runHook postInstall
  '';

  # app.asar carries an app.asar.unpacked tree beside it, so extract-and-repack
  # is out: packing drops the per-entry "unpacked" flags and would inline
  # native modules that have to stay real files. inject-vim.py,
  # patch-fifo-sidebar.py, and patch-idle-only-sidebar.py rewrite only their
  # target entries in place and leave the rest byte-identical.
  postInstall = lib.optionalString (vimComposer || fifoSidebar || idleOnlySidebar || refreshAgent || localAcpIcons || antigravityIsolation || antigravitySubagentSettlement || acpMcpFallback || telemetryHook || kpiGate || threadAttention) ''
    chmod u+w $out/lib/t3code/resources/app.asar
    ${lib.optionalString vimComposer ''
      ${python3.interpreter} ${./inject-vim.py} \
        $out/lib/t3code/resources/app.asar \
        ${./vim-composer.js} \
        ${./page-vim.js}
    ''}
    ${lib.optionalString threadAttention ''
      ${python3.interpreter} ${./inject-attention.py} \
        $out/lib/t3code/resources/app.asar \
        ${./thread-attention.js} \
        ${./inject-vim.py}
    ''}
    ${lib.optionalString telemetryHook ''
      ${python3.interpreter} ${./inject-telemetry.py} \
        $out/lib/t3code/resources/app.asar \
        ${./telemetry-hook.js} \
        ${./inject-vim.py}
    ''}
    ${lib.optionalString fifoSidebar ''
      ${python3.interpreter} ${./patch-fifo-sidebar.py} \
        $out/lib/t3code/resources/app.asar
    ''}
    ${lib.optionalString (idleOnlySidebar && !threadAttention) ''
      ${python3.interpreter} ${./patch-idle-only-sidebar.py} \
        $out/lib/t3code/resources/app.asar
    ''}
    ${lib.optionalString kpiGate ''
      ${python3.interpreter} ${./patch-kpi-gate-server.py} \
        $out/lib/t3code/resources/app.asar \
        ${./inject-vim.py}
    ''}
    ${lib.optionalString (kpiGate && !threadAttention) ''
      ${python3.interpreter} ${./patch-kpi-gate-sidebar.py} \
        $out/lib/t3code/resources/app.asar
    ''}
    ${lib.optionalString threadAttention ''
      ${python3.interpreter} ${./patch-attention-sidebar.py} \
        $out/lib/t3code/resources/app.asar
    ''}
    ${lib.optionalString refreshAgent ''
      ${python3.interpreter} ${./patch-refresh-agent.py} \
        $out/lib/t3code/resources/app.asar ${./patch-idle-only-sidebar.py}
    ''}
    ${lib.optionalString localAcpIcons ''
      ${python3.interpreter} ${./patch-local-acp-icons.py} \
        $out/lib/t3code/resources/app.asar
    ''}
    ${lib.optionalString antigravityIsolation ''
      ${python3.interpreter} ${./patch-antigravity-isolation.py} \
        $out/lib/t3code/resources/app.asar \
        ${./antigravity-slots.mjs} ${./inject-vim.py}
    ''}
    ${lib.optionalString antigravitySubagentSettlement ''
      ${python3.interpreter} ${./patch-antigravity-subagent-settlement.py} \
        $out/lib/t3code/resources/app.asar \
        ${./inject-vim.py}
    ''}
    ${lib.optionalString acpMcpFallback ''
      ${python3.interpreter} ${./patch-acp-mcp-fallback.py} \
        $out/lib/t3code/resources/app.asar \
        ${./inject-vim.py}
    ''}
    chmod a-w $out/lib/t3code/resources/app.asar
  '';

  postFixup = ''
    makeShellWrapper $out/lib/t3code/t3code $out/bin/t3code \
      "''${gappsWrapperArgs[@]}" \
      --set T3CODE_DISABLE_AUTO_UPDATE 1 \
      --prefix LD_LIBRARY_PATH : ${lib.makeLibraryPath [ libGL vulkan-loader systemd ]} \
      --prefix PATH : ${lib.makeBinPath [ xdg-utils ]} \
      --add-flags "\''${NIXOS_OZONE_WL:+\''${WAYLAND_DISPLAY:+--ozone-platform-hint=auto --enable-features=WaylandWindowDecorations --enable-wayland-ime=true}}"
    makeShellWrapper $out/lib/t3code/t3code $out/bin/t3 \
      --set ELECTRON_RUN_AS_NODE 1 \
      --set T3CODE_CLI_PATH $out/bin/t3 \
      --set T3CODE_DISABLE_AUTO_UPDATE 1 \
      --add-flags $out/lib/t3code/resources/app.asar/apps/server/dist/bin.mjs
  '';

  passthru = { inherit vimComposer fifoSidebar idleOnlySidebar refreshAgent localAcpIcons antigravityIsolation antigravitySubagentSettlement acpMcpFallback telemetryHook kpiGate threadAttention; };

  meta = {
    description = "Desktop app for coding agents"
      + lib.optionalString vimComposer " (composer patched for vim modes)";
    homepage = "https://t3.codes";
    license = lib.licenses.mit;
    sourceProvenance = [ lib.sourceTypes.binaryNativeCode ];
    platforms = [ "x86_64-linux" ];
    mainProgram = "t3code";
  };
}
