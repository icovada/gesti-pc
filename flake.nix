{
  description = "gesti-pc — gestionale per volontari di Protezione Civile (Django + bot Telegram)";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

    pyproject-nix = {
      url = "github:pyproject-nix/pyproject.nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    uv2nix = {
      url = "github:pyproject-nix/uv2nix";
      inputs.pyproject-nix.follows = "pyproject-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    pyproject-build-systems = {
      url = "github:pyproject-nix/build-system-pkgs";
      inputs.pyproject-nix.follows = "pyproject-nix";
      inputs.uv2nix.follows = "uv2nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      pyproject-nix,
      uv2nix,
      pyproject-build-systems,
      ...
    }:
    let
      inherit (nixpkgs) lib;
      forAllSystems = lib.genAttrs [
        "x86_64-linux"
        "aarch64-linux"
      ];

      # Dipendenze Python risolte da uv.lock.
      workspace = uv2nix.lib.workspace.loadWorkspace { workspaceRoot = ./.; };
      overlay = workspace.mkPyprojectOverlay { sourcePreference = "wheel"; };

      # Pacchetti distribuiti solo come sdist che non dichiarano il build system.
      buildSystemOverrides = final: prev: {
        http-ece = prev.http-ece.overrideAttrs (old: {
          nativeBuildInputs =
            (old.nativeBuildInputs or [ ]) ++ final.resolveBuildSystem { setuptools = [ ]; };
        });
      };

      pythonSetFor =
        pkgs:
        (pkgs.callPackage pyproject-nix.build.packages { python = pkgs.python313; }).overrideScope (
          lib.composeManyExtensions [
            pyproject-build-systems.overlays.wheel
            overlay
            buildSystemOverrides
          ]
        );
    in
    {
      packages = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          pythonSet = pythonSetFor pkgs;
          venv = pythonSet.mkVirtualEnv "gesti-pc-env" workspace.deps.default;
        in
        {
          default = self.packages.${system}.gesti-pc;

          gesti-pc = pkgs.stdenvNoCC.mkDerivation {
            pname = "gesti-pc";
            version = "0.1.0";

            src = lib.fileset.toSource {
              root = ./src;
              fileset = lib.fileset.difference ./src (
                lib.fileset.fileFilter (f: f.hasExt "pyc" || f.name == "db.sqlite3") ./src
              );
            };

            nativeBuildInputs = [ pkgs.makeWrapper ];

            installPhase = ''
              runHook preInstall

              app=$out/share/gesti-pc
              mkdir -p $app $out/bin
              cp -r . $app/src

              # Bytecode precompilato: lo store è in sola lettura.
              ${venv}/bin/python -m compileall -q $app/src

              # File statici raccolti a build time, serviti direttamente da nginx.
              STATIC_ROOT=$app/static ${venv}/bin/python $app/src/manage.py collectstatic --noinput -v 0

              makeWrapper ${venv}/bin/python $out/bin/gesti-pc-manage \
                --add-flags $app/src/manage.py \
                --set PYTHONDONTWRITEBYTECODE 1

              makeWrapper ${venv}/bin/gunicorn $out/bin/gesti-pc-gunicorn \
                --add-flags "--chdir $app/src gesti_pc.wsgi:application" \
                --set PYTHONDONTWRITEBYTECODE 1

              runHook postInstall
            '';

            passthru = { inherit venv; };

            meta = {
              description = "Gestionale per volontari di Protezione Civile";
              license = lib.licenses.agpl3Only;
              mainProgram = "gesti-pc-manage";
            };
          };
        }
      );

      nixosModules.default = import ./nix/module.nix self;

      checks.x86_64-linux.nixos = import ./nix/test.nix self {
        pkgs = nixpkgs.legacyPackages.x86_64-linux;
      };
      nixosModules.gesti-pc = self.nixosModules.default;

      devShells = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
        in
        {
          default = pkgs.mkShell {
            packages = [
              pkgs.python313
              pkgs.uv
              pkgs.ruff
            ];
            env = {
              UV_PYTHON_DOWNLOADS = "never";
              UV_PYTHON = pkgs.python313.interpreter;
            };
            shellHook = ''
              unset PYTHONPATH
            '';
          };
        }
      );

      formatter = forAllSystems (system: nixpkgs.legacyPackages.${system}.nixfmt-tree);
    };
}
