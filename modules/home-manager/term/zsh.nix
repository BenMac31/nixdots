{ pkgs, config, inputs, lib, osConfig, flakeAttr, ... }:

let
  # Build as the user so private flake inputs use the user's SSH keys, then
  # activate via pkexec on desktop sessions so the polkit overlay prompts
  # visibly instead of a silent terminal sudo timing out after long builds.
  nixosRebuildPopup = pkgs.writeShellScript "nixos-rebuild-popup" ''
    set -euo pipefail

    action="$1"
    shift

    st="$(date +%s)"

    if [[ -z "''${WAYLAND_DISPLAY:-}''${DISPLAY:-}" ]]; then
      extra=()
      if [[ "$action" == "test" ]]; then
        extra=(--no-reexec)
      fi
      exec nixos-rebuild "$action" --sudo "''${extra[@]}" --flake "$HOME/nixos/#${flakeAttr}" --impure --cores 6 "$@"
    fi

    build_args=()
    activate_args=()
    rollback=0
    store_path=""

    while [[ $# -gt 0 ]]; do
      case "$1" in
        --rollback)
          rollback=1
          activate_args+=("$1")
          shift
          ;;
        --store-path)
          store_path="''${2:?missing value for $1}"
          shift 2
          ;;
        --store-path=*)
          store_path="''${1#*=}"
          shift
          ;;
        --install-bootloader|--install-grub|--diff)
          activate_args+=("$1")
          shift
          ;;
        -c|--specialisation|-p|--profile-name)
          activate_args+=("$1" "''${2:?missing value for $1}")
          shift 2
          ;;
        --specialisation=*|--profile-name=*)
          activate_args+=("$1")
          shift
          ;;
        -v|--verbose|--debug)
          build_args+=("$1")
          activate_args+=("$1")
          shift
          ;;
        *)
          build_args+=("$1")
          shift
          ;;
      esac
    done

    if [[ "$rollback" -eq 1 ]]; then
      ${pkgs.libnotify}/bin/notify-send "NixOS $action" "Authorize rollback" || true
      pkexec /run/current-system/sw/bin/nixos-rebuild "$action" "''${activate_args[@]}"
    else
      if [[ -z "$store_path" ]]; then
        store_path="$(nixos-rebuild build --no-link --flake "$HOME/nixos/#${flakeAttr}" --impure --cores 6 "''${build_args[@]}" | tail -n 1)"
        printf '%s\n' "$store_path" >&2
      fi
      if [[ -z "$store_path" || ! -e "$store_path/bin/switch-to-configuration" ]]; then
        echo "nix''${action}: unexpected build output: $store_path" >&2
        exit 1
      fi
      ${pkgs.libnotify}/bin/notify-send "NixOS $action" "Build finished; authorize to activate" || true
      pkexec /run/current-system/sw/bin/nixos-rebuild "$action" --store-path "$store_path" "''${activate_args[@]}"
    fi

    ${pkgs.libnotify}/bin/notify-send 'updated' "Took: $(($(date +%s) - st))s" || true
  '';
in
{
  # To escape bashisms use ''${}
  home.packages = with pkgs; [
    bat
    eza
    bc
  ];
  programs.zsh = {
    enable = true;
    dotDir = config.home.homeDirectory;
    history = {
      extended = true;
      ignoreAllDups = true;
      ignoreSpace = true;
      path = "$HOME/.local/share/zsh/history";
    };
    enableCompletion = true;
    defaultKeymap = "viins";
    # --sudo rather than sudo: private inputs fetch with the user's ssh key and
    # only activation runs as root.
    shellAliases = lib.mkMerge [
      (lib.mkIf config.desktop.enable {
        nixswitch = "${nixosRebuildPopup} switch";
        homeswitch = "st=\"$(date +%s)\"; home-manager switch --flake $HOME/nixos/#${flakeAttr} --impure --cores 6 && notify-send 'updated' \"Took: $(($(date +%s)-$st))s\"";
        nixtest = "${nixosRebuildPopup} test";
      })
      (lib.mkIf (!config.desktop.enable) {
        nixswitch = "nixos-rebuild switch --sudo --flake $HOME/nixos/#${flakeAttr} --impure --cores 6";
        homeswitch = "home-manager switch --flake $HOME/nixos/#${flakeAttr} --impure --cores 6";
        nixtest = "nixos-rebuild test --sudo --fast --flake $HOME/nixos/#${flakeAttr} --impure --cores 6";
      })
      {
        nixwatch = "cd ~/nixos && dirwatch nixtest";
        homewatch = "cd ~/nixos && dirwatch homeswitch";
        powerinfo = "upower -i /org/freedesktop/UPower/devices/battery_BAT1";
        inhibit-sleep = "systemd-inhibit --what=handle-lid-switch --why=\"lid closed, keep running\" sleep infinity";
        cat = "bat";
        cp = "cp -r";
        neofetch = "fastfetch";
        ls = "eza --icons=auto";
        vpnexit = lib.mkIf osConfig.services.mullvad-vpn.enable "mullvad split-tunnel add \$$";
        hexdec = "printf '%x\n' \$1";
      }
    ];
    initContent = lib.mkMerge [
      (lib.mkOrder 550 /*bash*/ ''
        source ${pkgs.zsh-vi-mode}/share/zsh-vi-mode/zsh-vi-mode.plugin.zsh
        source ${pkgs.zsh-autosuggestions}/share/zsh-autosuggestions/zsh-autosuggestions.plugin.zsh
        source ${pkgs.zsh-defer}/share/zsh-defer/zsh-defer.plugin.zsh
        zsh-defer source ${pkgs.zsh-fast-syntax-highlighting}/share/zsh/plugins/fast-syntax-highlighting/fast-syntax-highlighting.plugin.zsh
        source ${pkgs.zsh-powerlevel10k}/share/zsh-powerlevel10k/powerlevel10k.zsh-theme
      '')
      (/*bash*/ ''
        source $HOME/.p10k.zsh
        [[ $TERM == xterm-kitty ]] && alias ssh='kitten ssh'
        rn() {${pkgs.coreutils}/bin/shuf -i 1-$1 -n 1} # Random number
        dechex() {echo "$(
        (16#$1))"} # Decimal to Hex
        stopwatch() { local counter=0; while :; do printf "\\r%03d" "$counter"; tput el; counter=$((counter + 1)); sleep 1; done }
        bindec() {echo "$((2#$1))"} # Binary to Decimal
        binhex() {echo "obase=16; ibase=2; ''${(U)1}" | bc} # Binary to Hex
        hexbin() {echo "obase=2; ibase=16; ''${(U)1}" | bc} # Hex to Binary
        getip() { ${pkgs.curl}/bin/curl -s https://json.geoiplookup.io/"$1" | ${pkgs.jq}/bin/jq '.ip, .city, .isp' }
        0x0() { curl -F"file=@$1" https://0x0.st }
        genpas() {tr -dc A-Za-z0-9 </dev/urandom | head -c $1; echo}
        tmult() { printf '%*s\n' "$2" "" | sed "s/ /$1/g" }
        echos() {echo "\e]66;s=$1;$2\a$(tmult "\\\n" $(($1-1)))"}
        timer() {
          function usage() {
            echo "Usage: timer <seconds> <minutes> <hours>"
            echo "  seconds: Optional number of seconds (default 0)"
            echo "  minutes: Optional number of minutes (default 0)"
            echo "  hours: Optional number of hours (default 0)"
            return 1
          }

          local sec="''${1:-0}"
          local min="''${2:-0}"
          local hour="''${3:-0}"

          [[ "$sec" =~ ^[0-9]+$ ]] && [[ "$min" =~ ^[0-9]+$ ]] && [[ "$hour" =~ ^[0-9]+$ ]] || usage || return 1

          local total_seconds=$((sec + min * 60 + hour * 3600))

          echo "Starting timer for $hour hours, $min minutes, and $sec seconds."

          while [ $total_seconds -gt 0 ]; do
            printf "\rTime remaining: %02d:%02d:%02d" $((total_seconds / 3600)) $(((total_seconds / 60) % 60)) $((total_seconds % 60))
            sleep 1
            total_seconds=$((total_seconds - 1))
          done

          printf "\nTime's up!\n"
          while true; do mpv ~/.local/share/sounds/Ping.ogg; sleep 0.25; done
        }
        std() {
        echo 'echo """' > /tmp/out
          (`rep $1 $2`; ls) | xargs -n 1 nl -s$' ' -w1 |\
              awk '{if ($2 ~ /^[0-9]+$/) for(i=0; i<$2; i++) print $0; else print $0}' |\
              sed 's/^([0-9]*) [0-9]* /\1 /g' |\
              sed '/^[0-9]* .*[0-9].*/!p' |\
              shuf -n 1 >> /tmp/out
              echo '"""' >> /tmp/out
        zsh /tmp/out
        nvim `awk 'NR == 2 {print $2}' /tmp/out` +`awk 'NR == 2 {print $1}' /tmp/out`
        }
        gitrestore() {
        git log --diff-filter = D - -summary | grep delete | awk '{
          print $4}' | fzf -m | while read -r file; do
          commit = "$(git log --diff-filter=D --name-only --pretty=format:"%H " | awk -v file="$file " '/./{p = p $0 "\n "}/^$/{if(p ~ file) print p; p = " "} END{if(p ~ file) print p}' | head -n 1)"
            git
            restore - -source="$commit^" -- "$file"
          done
          }

          rep() {for i in $(seq 1 $2);
          do echo "$1"; done}

          dirwatch() {
          while [ true ]; do
          local a="$(\ls -l -R)"
            if [ "$a" != "$b" ];
          then
          eval "$@"
          local b="$a"
            echo "Waiting for next update"
            fi
            sleep 3
            done
            }
            nix-shell-unstable() {
            echo """
        { pkgs ? import <nixpkgs> {} }:
        let
          unstable = import <nixos-unstable> {};
        in
        pkgs.mkShell {
          nativeBuildInputs = [
            unstable.$1
          ];
        }
        """ > /tmp/nix-shell-unstable.nix
            shift
            nix-shell /tmp/nix-shell-unstable.nix $@
            }
            swap() {
            local a=$1
            local b=$2
            local tmp=$(mktemp)
            mv $a $tmp
            mv $b $a
            mv $tmp $b
            }
      '')
    ];
  };
}
