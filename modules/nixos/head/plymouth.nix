{ config, pkgs, lib, inputs, ... }:
let
  # The boot screen stands on the dark ground, as the login screen does.
  ink = (import "${inputs.graphide-tools}/nix/home-manager/quickshell/palettes.nix").basalt;
  brand = "${inputs.graphide-tools}/nix/home-manager/quickshell/brand";
  garamond = inputs.graphide-tools.packages.${pkgs.stdenv.hostPlatform.system}.eb-garamond-variable;
  # Plymouth takes one font file and sets it at its default weight, so the
  # brand's Medium is cut out of the variable face.
  medium = pkgs.runCommand "eb-garamond-medium.ttf" { nativeBuildInputs = [ pkgs.python3Packages.fonttools ]; } ''
    fonttools varLib.instancer --output $out "${garamond}/share/fonts/truetype/EBGaramond[wght].ttf" wght=500
  '';
  # The script takes colours as three fractions.
  channels = name: hex: lib.concatMapStrings
    (i: " --replace-fail ${name}_${builtins.elemAt [ "R" "G" "B" ] i} ${toString (lib.fromHexString (builtins.substring (1 + 2 * i) 2 hex) / 255.0)}")
    [ 0 1 2 ];
  theme = pkgs.runCommand "plymouth-theme-graphide" { nativeBuildInputs = [ pkgs.resvg ]; } ''
    dir=$out/share/plymouth/themes/graphide
    mkdir -p $dir
    # The brand's flat mark in teal deep, as the shell and the lock draw it.
    sed 's/fill="#[0-9a-fA-F]*"/fill="${ink.accentSoft}"/' ${brand}/graphide-mark-flat.svg > mark.svg
    resvg -h 240 mark.svg $dir/mark.png
    # One-pixel inks for the hairlines and the dots, scaled by the script.
    for ink in secondary=${ink.secondary} accent=${ink.accent} text=${ink.text}; do
      echo "<svg xmlns='http://www.w3.org/2000/svg' width='1' height='1'><rect width='1' height='1' fill='${"$"}{ink#*=}'/></svg>" > pixel.svg
      resvg pixel.svg $dir/''${ink%%=*}.png
    done
    substitute ${./plymouth/graphide.script} $dir/graphide.script \
      ${channels "PAGE" ink.page}${channels "MUTED" ink.muted}
    cat > $dir/graphide.plymouth <<EOF
    [Plymouth Theme]
    Name=Graphide
    Description=The mark on the ground
    ModuleName=script

    [script]
    ImageDir=$dir
    ScriptFile=$dir/graphide.script
    EOF
  '';
in
{
  boot = lib.mkIf config.boot.plymouth.enable {
    initrd.systemd.enable = true;
    plymouth = {
      theme = "graphide";
      themePackages = [ theme ];
      font = "${medium}";
    };
  };
}
