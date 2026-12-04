{ config, lib, pkgs, inputs, ... }:

{
  imports =
    [
      ./hardware-configuration.nix
      ../../modules/nixos
    ];
  serv = {
    enable = true;
    wireguard.enable = true;
    # Moved to mcServ on GCP (docs/mcserv.md); the old copy stays in /var/lib/mc.
    minecraft.enable = false;
    continuwuity = {
      enable = true;
      serverName = "chat.benmac.xyz";
      acmeEmail = "acme@benmac.xyz";
      dataDir = "/home/continuwuity";
    };
    # Off until finished (bridge.permissions, registration, logins): both
    # crash-looped and failed every switch, so the nightly upgrade never passed.
    mautrixBridges.enable = false;
    nextcloudAio = {
      enable = true;
      domain = "cloud.benmac.xyz";
      acmeEmail = "acme@benmac.xyz";
      timeZone = "America/New_York";
    };
    ntfy = {
      enable = true;
      hostname = "ntfy.benmac.xyz";
      acmeEmail = "acme@benmac.xyz";
      topic = "mail";
    };
    youHaveMail = {
      # nixpkgs 26.11 dropped you-have-mail-cli (archived upstream), and no
      # account was ever added, so the observer only ever idled.
      enable = false;
      # TODO: add the Proton address to watch, then run `you-have-mail-setup`.
      accounts = [ ];
      ntfy = [{
        name = "omegaServ";
        url = config.serv.ntfy.internal.localPublishUrl;
        authTokenFile = config.serv.ntfy.internal.publishTokenFile;
      }];
    };
  };
  services.openssh = {
    enable = true;
    ports = [ 23 ];
    settings = {
      PasswordAuthentication = false;
      AllowUsers = [ "carol" ];
      UseDns = true;
      X11Forwarding = false;
    };
  };

  networking.hostName = "omegaServ";
  custom.flakeAttr = "omegaServ";

  # Cincinnati. Geolocation finds the Chicago VPS it egresses through instead.
  time.timeZone = lib.mkDefault "America/New_York";
  services.automatic-timezoned.enable = false;

  users.users.carol = {
    isNormalUser = true;
    shell = pkgs.zsh;
    extraGroups = [ "wheel" ];
    openssh.authorizedKeys.keys = [
      ''ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABgQChQYMz+Q2dzTLTISmBlFHPUDRAzvupt3Sw/u2fpjZXjM3VLVU/VFq8gjmMMVVKTJBXUHwbdJiiNzvx0CobBYYXz5dMjV5Q3dubC2iikS70CX1M13n1yFzIebMsL8vTQaM/g5g0Sg9woAW8b74uWH5r6h6xmXOR7tfFi8m2tDmIllpRxXe49G9Hcmr4NQaHs3hb/A/31JTFjJDTvFqRN9BNUYgC4OR51FNFRsj2TZ8ecaYsSTcFioRG4jBYpU6URbFHLVrs3C5g9Fh8LKW6ISSd3G9XFnEYYXFAp0C8SiEZR02VYvU61N68IeDRikscjQ1JOm8r2HKGhi+Nv4Mc22qxPrpn4bg4jbAPzwms2OTX2rkI6ghZYhzXYOHzqszqe+J7bPXUdHmDLzXIb1mTNy9dAU1FY3UqbCUXb4Hqx0CjvTzbCE7R8ME537qfy0QkvtjLFek9Azh36iKzGnH7rVdmKQuzShVkYCnUqItPViamm7Py1Rbv1HPO7X4eIrsy2vc= greencheetah@fedora''
    ];
  };

  home-manager = {
    users."carol" = import ./home.nix;
  };
  system.stateVersion = "23.11"; # DO NOT CHANGE
  nix.settings.trusted-users = [ "root" "carol" ];
  virtualisation.docker.enable = true;
  virtualisation.docker.daemon.settings."data-root" = "/home/docker";
  networking.firewall.allowedTCPPorts = [ 23 80 8080 8443 3478 ];
}
