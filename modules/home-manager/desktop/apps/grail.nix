{ config, lib, pkgs, inputs, ... }:
{
  # Graphide's mail, Focus, Calendar, Outbound, and standalone Matrix client.
  # Mail, triage, outbound scheduling, and calendar live in Comms Hub; Matrix
  # (with iMessage, Discord, and WhatsApp bridges) connects directly. Its
  # config stays by hand in ~/.config/grail/config.toml.
  options.grail.enable = lib.mkEnableOption "grail" // { default = config.graphide.enable; };

  config = lib.mkIf (config.desktop.enable && config.grail.enable) (let
    grail = inputs.graphide-tools.packages.${pkgs.stdenv.hostPlatform.system}.grail;
  in {
    # From graphide-tools, which the Graphide updater never moves. The
    # package carries its launcher entry and icon.
    home.packages = [ grail ];
  });
}
