{ config, lib, pkgs, inputs, osConfig, ... }:
{
  options = {
    desktop = {
      enable = lib.mkEnableOption "Enable desktop";
    };
  };
  imports = [
    ./apps
    ./env
    ./gaming.nix
    ./japanese.nix
    ./comms.nix
    ./sync.nix
    ./office.nix
    ./media.nix
    ./record-mode.nix
    ./health-alerts.nix
    ./focus-guard
    ./telemetry
    ./meeting-recorder
  ];
  config = lib.mkIf config.desktop.enable {
    healthAlerts.enable = lib.mkDefault true;
    focusGuard.enable = lib.mkDefault true;
    telemetry.enable = lib.mkDefault true;
    meetingRecorder.enable = lib.mkDefault true;
    comms.enable = lib.mkDefault true;
    office.enable = lib.mkDefault true;
    media.enable = lib.mkDefault true;
    services.flatpak.packages = [
      "com.github.tchx84.Flatseal"
    ];
    home.file = lib.genAttrs [
      ".var/app/com.brave.Browser/config/brave-flags.conf"
      ".var/app/com.google.Chrome/config/chrome-flags.conf"
    ] (_: {
      force = true;
      text = ''
        --enable-unsafe-webgpu
        --enable-features=Vulkan
      '';
    });
    home.packages = with pkgs; [
      brightnessctl
      wl-clipboard
    ];
  };
}
