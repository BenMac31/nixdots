{ config, lib, pkgs, ... }:
{
  options = {
    ubuntuVm = {
      enable = lib.mkEnableOption "Enable the ubuntu-vm KVM guest launcher";
    };
  };
  config = lib.mkIf config.ubuntuVm.enable {
    home.packages = [ pkgs.ubuntu-vm ];

    # `ssh ubuntu-vm` and scp/rsync to it, once `ubuntu-vm start` is up.
    programs.ssh.settings.ubuntu-vm = {
      HostName = "127.0.0.1";
      Port = 2222;
      User = "ubuntu";
      IdentityFile = "~/.local/share/vms/ubuntu/id_ed25519";
      UserKnownHostsFile = "~/.local/share/vms/ubuntu/known_hosts";
    };
  };
}
