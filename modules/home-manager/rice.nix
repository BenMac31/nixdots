{ inputs, lib, config, ... }:
{
  imports = [
    inputs.nix-colors.homeManagerModules.default
    ./themes/graphide.nix
  ];
  gtk = {
    enable = lib.mkIf config.desktop.enable true;
    gtk4.theme = lib.mkIf config.desktop.enable config.gtk.theme;
  };
  home.sessionVariables = lib.mkIf config.desktop.enable {
    QT_QPA_PLATFORM = "wayland";
  };
  qt.enable = lib.mkIf config.desktop.enable true;
  services.flatpak = lib.mkIf config.desktop.enable {
    overrides.global = {
      Context.filesystems = [
        "xdg-config/gtk-4.0:ro"
        "xdg-config/gtk-3.0:ro"
        "${config.gtk.theme.package}/share/themes/:ro"
        "xdg-config/qt5ct:ro"
        "xdg-config/qt6ct:ro"
        "xdg-config/themes/:ro"
        "/run/current-system/sw/share/X11/fonts:ro"
        "/nix/store:ro"
        "xdg-data/fonts/:ro"
      ];
      Environment = {
        XCURSOR_PATH = "/run/host/user-share/icons:/run/host/share/icons";
        QT_STYLE_OVERRIDE = config.qt.style.name;
        QT_QPA_PLATFORMTHEME = config.qt.platformTheme.name;
      };
    };
  };
}
