{ config, lib, pkgs, inputs, ... }:
let
  grail = inputs.graphide-tools.packages.${pkgs.stdenv.hostPlatform.system}.grail;
  kunifiedpush = pkgs.kdePackages.kunifiedpush;
in
{
  # Graphide's mail, Focus, Calendar, Outbound, and standalone Matrix client.
  # Mail, triage, outbound scheduling, and calendar live in Comms Hub; Matrix
  # (with iMessage, Discord, and WhatsApp bridges) connects directly. Its
  # config stays by hand in ~/.config/grail/config.toml.
  options.grail.enable = lib.mkEnableOption "grail" // { default = config.graphide.enable; };

  # Comms Hub's wake pings on the desktop, as the phone gets them: KDE's
  # UnifiedPush distributor holds the push connection and grail-push turns a
  # ping into a notification. Both are needed; the distributor alone shows
  # nothing.
  options.grail.push.enable = lib.mkEnableOption "grail desktop push notifications" // {
    default = config.grail.enable;
  };

  config = lib.mkIf (config.desktop.enable && config.grail.enable) (lib.mkMerge [
    {
      # From graphide-tools, which the Graphide updater never moves. The
      # package carries its launcher entry and icon.
      home.packages = [ grail ];
    }

    (lib.mkIf config.grail.push.enable {
      # The distributor writes its registrations into this file, so it is
      # seeded once rather than linked read-only from the store. Mozilla's
      # Autopush is the relay the phone already uses, so nothing is self-hosted.
      home.activation.kunifiedpushProvider = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
        conf="${config.xdg.configHome}/KDE/kunifiedpush-distributor.conf"
        if [ ! -e "$conf" ]; then
          run mkdir -p "$(dirname "$conf")"
          run ${pkgs.coreutils}/bin/install -m 0600 /dev/stdin "$conf" <<'EOF'
        [Autopush]
        Url=https://push.services.mozilla.com

        [PushProvider]
        Type=Autopush
        EOF
        fi
      '';

      systemd.user.services.kunifiedpush-distributor = {
        Unit = {
          Description = "KUnifiedPush distributor (UnifiedPush over Mozilla Autopush)";
          PartOf = [ "graphical-session.target" ];
          After = [ "graphical-session.target" ];
        };
        Service = {
          Type = "dbus";
          BusName = "org.unifiedpush.Distributor.kde";
          ExecStart = "${kunifiedpush}/bin/kunifiedpush-distributor";
          Restart = "on-failure";
          RestartSec = 5;
          Slice = "background.slice";
        };
        Install.WantedBy = [ "graphical-session.target" ];
      };

      systemd.user.services.grail-push = {
        Unit = {
          Description = "grail push: Comms Hub wake pings as desktop notifications";
          PartOf = [ "graphical-session.target" ];
          After = [ "graphical-session.target" "kunifiedpush-distributor.service" ];
          Wants = [ "kunifiedpush-distributor.service" ];
        };
        Service = {
          Type = "dbus";
          BusName = "com.graphide.grail.Push";
          ExecStart = "${grail}/bin/grail-push";
          Restart = "always";
          RestartSec = 10;
          Slice = "background.slice";
        };
        Install.WantedBy = [ "graphical-session.target" ];
      };
    })
  ]);
}
