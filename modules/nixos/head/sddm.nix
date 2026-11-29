{ config, pkgs, lib, inputs, ... }:

let
  # The login screen is the lock screen's page, always on the dark ground.
  ink = (import "${inputs.graphide-tools}/nix/home-manager/quickshell/palettes.nix").basalt;
  garamond = inputs.graphide-tools.packages.${pkgs.stdenv.hostPlatform.system}.eb-garamond-variable;
  themeConf = lib.generators.toINI { } {
    General = lib.mapAttrs (_: v: ''"${v}"'') {
      inherit (ink) page text muted rule accent error;
      face = "EB Garamond";
      # The login asks the reader for a finger before it looks at the password.
      fingerprint = lib.boolToString config.services.fprintd.enable;
    };
  };
  theme = pkgs.runCommand "sddm-theme-graphide" { nativeBuildInputs = [ pkgs.resvg ]; } ''
    dir=$out/share/sddm/themes/graphide
    mkdir -p $dir
    cp ${./sddm/Main.qml} $dir/Main.qml
    cp ${./sddm/metadata.desktop} $dir/metadata.desktop
    cp ${pkgs.writeText "theme.conf" themeConf} $dir/theme.conf
    # A PNG, so the greeter needs no SVG plugin; drawn large and scaled down.
    resvg -h 360 ${inputs.graphide-tools}/nix/home-manager/quickshell/brand/graphide-lockup-reversed.svg $dir/lockup.png
  '';
in
{
  services.displayManager.sddm = {
    wayland.enable = true;
    theme = "${theme}/share/sddm/themes/graphide";
  };
  services.displayManager.autoLogin = {
    enable = true;
    user = "greencheetah";
  };
  # The greeter runs as its own user, so the face must be a system font.
  fonts.packages = lib.mkIf config.services.displayManager.sddm.enable [ garamond ];
}
