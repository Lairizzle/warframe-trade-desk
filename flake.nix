{
  description = "Warframe Trade Desk - local Python application packaged for NixOS";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" ];
      forAllSystems = nixpkgs.lib.genAttrs systems;
    in
    {
      packages = forAllSystems (system:
        let
          pkgs = import nixpkgs { inherit system; };
          pythonEnv = pkgs.python3.withPackages (ps: with ps; [
            fastapi
            uvicorn
            httpx
            python-multipart
            jinja2
          ]);
          app = pkgs.stdenvNoCC.mkDerivation {
            pname = "warframe-trade-desk";
            version = "0.5.1";
            src = ./app-src;
            dontBuild = true;
            dontConfigure = true;

            nativeBuildInputs = [ pkgs.makeWrapper ];

            installPhase = ''
              runHook preInstall
              install -d $out/share/warframe-trade-desk $out/bin
              cp -r "$src"/. $out/share/warframe-trade-desk/
              makeWrapper ${pythonEnv}/bin/python $out/bin/warframe-trade-desk \
                --add-flags "-m app" \
                --set PYTHONPATH "$out/share/warframe-trade-desk" \
                --set PYTHONDONTWRITEBYTECODE "1"
              runHook postInstall
            '';

            meta = with pkgs.lib; {
              description = "Local Warframe inventory and Warframe.market listing manager";
              homepage = "https://warframe.market/";
              license = licenses.mit;
              platforms = platforms.linux;
              mainProgram = "warframe-trade-desk";
            };
          };
        in
        {
          default = app;
          warframe-trade-desk = app;
        });

      homeManagerModules.default = { pkgs, ... }: {
        home.packages = [ self.packages.${pkgs.stdenv.hostPlatform.system}.default ];
      };
    };
}
