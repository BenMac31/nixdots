{ config, lib, pkgs, osConfig, ... }:

{
  config = lib.mkIf config.programs.ssh.enable {
    programs.ssh = {
      enableDefaultConfig = false;
      extraConfig = ''
        AddKeysToAgent yes
        IdentitiesOnly yes
      '';

      settings = {
        "*" = {
          ForwardAgent = false;
          AddKeysToAgent = "no";
          Compression = false;
          ServerAliveInterval = 0;
          ServerAliveCountMax = 3;
          HashKnownHosts = false;
          UserKnownHostsFile = "~/.ssh/known_hosts";
          ControlMaster = "no";
          ControlPath = "~/.ssh/master-%r@%n:%p";
          ControlPersist = "no";
        };

        # XiaServer accepts only the voxi key, for graphide-build. IdentitiesOnly
        # offers an agent key only where a block names it.
        xiaserver = {
          header = "Host xiaserver xiaserver.prairiedog-galaxy.ts.net xiaserver.tail028f45.ts.net 100.127.129.20 100.96.50.71 10.0.0.35 10.0.0.100";
          User = "graphide-build";
          IdentityFile = "~/.ssh/id_ed25519_voxi";
        };
      };
    };

    services.ssh-agent.enable = true;
    # A restarted agent comes back empty, and the GitHub and build-worker key
    # (id_rsa) has a passphrase only Ben can type. So a home-manager activation
    # (the daily nixos-upgrade timer, or any switch) keeps the running agent
    # even when its unit changed; it picks up a new openssh at the next login.
    # This happened on 11-01, 11-02 and 11-03 and stopped every agent's ssh.
    systemd.user.services.ssh-agent.Unit.X-RestartIfChanged = false;
  };
}

