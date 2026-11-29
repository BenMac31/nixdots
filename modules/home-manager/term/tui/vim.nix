{ lib, config, inputs, pkgs, flakeAttr, ... }:
{
  config = lib.mkIf config.programs.neovim.enable {
    programs.neovim = {
      package = inputs.nixpkgs-unstable.legacyPackages.${pkgs.stdenv.hostPlatform.system}.neovim-unwrapped;
      defaultEditor = true;
      vimdiffAlias = true;
      # HM 26.05 writes nvim/init.lua by default; sideload so our live symlinked config dir is not overridden.
      sideloadInitLua = true;
      withNodeJs = true;
      withPython3 = true;
      withRuby = true;
      extraLuaPackages = ps: [ ps.magick ];
      extraPackages = [
        pkgs.lsof
        pkgs.librsvg
        pkgs.imagemagick
        inputs.nixpkgs-unstable.legacyPackages.${pkgs.stdenv.hostPlatform.system}.opencode
        pkgs.jdk21
      ];
    };
    home.packages = [
      pkgs.stylua
      pkgs.python312Packages.flake8
      pkgs.shellcheck
      pkgs.rustup
      pkgs.gcc
      pkgs.tree-sitter
      pkgs.luajitPackages.magick
      pkgs.clang-tools
    ];
    # The colourscheme in confs/nvim reads the theme from here: that folder
    # is linked live from the checkout, so Nix cannot write into it.
    xdg.dataFile."nvim/site/lua/graphide/palette.lua" = lib.mkIf config.desktop.graphideTheme.enable {
      text = let t = config.lib.graphideTheme; in ''
        return {
          dark = ${lib.boolToString t.dark},
        ${lib.concatStrings (lib.mapAttrsToList (k: v: "  [\"${k}\"] = \"${v}\",\n") t.c)}  ansi = { ${lib.concatMapStrings (v: "\"${v}\", ") t.ansi}},
        }
      '';
    };
    xdg.configFile.nvim = lib.mkIf (lib.elem flakeAttr [ "nixWorks" "nixUltra" ]) {
      source = config.lib.file.mkOutOfStoreSymlink "${config.home.homeDirectory}/nixos/confs/nvim";
    };
  };
}
