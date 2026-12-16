{
  description = "FrostByte — open-source fan & thermal control for Acer Nitro/Predator laptops";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }:
    let
      system = "x86_64-linux";      # every supported laptop
      frostbyte = nixpkgs.legacyPackages.${system}.callPackage ./default.nix { };
    in
    {
      packages.${system} = { inherit frostbyte; default = frostbyte; };
      apps.${system}.default = {
        type = "app";
        program = "${frostbyte}/bin/frostbyte";
      };
    };
}
