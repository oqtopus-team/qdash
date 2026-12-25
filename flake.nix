{
  description = "QDash development shell";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";
    # Pinned so the Nix shell runs the betterleaks release that mise.toml pins
    # (and .devcontainer/Dockerfile mirrors); newer releases add rules that flag
    # the repository's fixed sample credentials.
    nixpkgs-betterleaks.url = "github:NixOS/nixpkgs/f3a6890d30cfd033e21cc4714461c5fd327eb9ea";
    flake-utils.url = "github:numtide/flake-utils";
  };

  outputs =
    {
      self,
      nixpkgs,
      nixpkgs-betterleaks,
      flake-utils,
    }:
    flake-utils.lib.eachDefaultSystem (
      system:
      let
        pkgs = import nixpkgs {
          inherit system;
        };
        betterleaks = nixpkgs-betterleaks.legacyPackages.${system}.betterleaks;

        runtimeLibs = with pkgs; [
          cairo
          glib
          gtk3
          hdf5
          postgresql_14
          stdenv.cc.cc.lib
          zlib
        ];

        # Upstream hadolint release binary, pinned to HADOLINT_VERSION in
        # .devcontainer/Dockerfile and .github/workflows/hadolint.yml so local
        # Dockerfile lint results match CI. nixpkgs lags several releases behind.
        hadolintVersion = "2.17.0";
        hadolintBinaries = {
          aarch64-darwin = {
            name = "macos-arm64";
            sha256 = "bb33421eb8104943f62039656aeb8396a2fbc129a3f83f658217c54ca10c04f2";
          };
          x86_64-darwin = {
            name = "macos-x86_64";
            sha256 = "e72f0589bdc81a19cc83e4f5ca2f8c74be812fc6c158aacc04a3b56cfe944dc4";
          };
          x86_64-linux = {
            name = "linux-x86_64";
            sha256 = "f6b18723466c74b16396a3d9a7018a7822592978a7246ddb6f4e2de1357706b3";
          };
          aarch64-linux = {
            name = "linux-arm64";
            sha256 = "10253e832d05a2a0abeae267260d2b046517b7e6249340f55672b6eb300f6ecf";
          };
        };
        hadolintBinary = hadolintBinaries.${system};
        hadolint = pkgs.stdenvNoCC.mkDerivation {
          pname = "hadolint";
          version = hadolintVersion;
          src = pkgs.fetchurl {
            url = "https://github.com/hadolint/hadolint/releases/download/v${hadolintVersion}/hadolint-${hadolintBinary.name}";
            inherit (hadolintBinary) sha256;
          };
          dontUnpack = true;
          dontConfigure = true;
          dontBuild = true;
          # The Linux release is a static binary and the macOS release is signed.
          dontFixup = true;
          installPhase = ''
            runHook preInstall
            install -Dm0755 "$src" "$out/bin/hadolint"
            runHook postInstall
          '';
          meta = {
            description = "Dockerfile linter";
            homepage = "https://github.com/hadolint/hadolint";
            platforms = builtins.attrNames hadolintBinaries;
          };
        };

        # Official CodeQL bundle (CLI plus precompiled query packs) for
        # `task code-quality-local`. It stays out of the default shell because it
        # is large and distributed under the GitHub CodeQL Terms and Conditions.
        codeqlVersion = "2.27.6";
        codeqlBundles = {
          aarch64-darwin = {
            name = "osx64";
            sha256 = "7240fa82b9ec43d0dc6d00a59f457e639b891f7ec5bc11409d77cf6506a6255f";
          };
          x86_64-darwin = {
            name = "osx64";
            sha256 = "7240fa82b9ec43d0dc6d00a59f457e639b891f7ec5bc11409d77cf6506a6255f";
          };
          x86_64-linux = {
            name = "linux64";
            sha256 = "ebdb5704296af9751b378a03b24fe1f7ede5727455905bb64a9a82939beb1b4b";
          };
          aarch64-linux = {
            name = "linux-arm64";
            sha256 = "4d8da37ad4fc6527c95133c4097353cdc36d59c890be161d8c9efaa8c7381e91";
          };
        };
        codeqlBundle = codeqlBundles.${system};
        codeql = pkgs.stdenv.mkDerivation {
          pname = "codeql-bundle";
          version = codeqlVersion;
          src = pkgs.fetchurl {
            url = "https://github.com/github/codeql-action/releases/download/codeql-bundle-v${codeqlVersion}/codeql-bundle-${codeqlBundle.name}.tar.zst";
            inherit (codeqlBundle) sha256;
          };
          nativeBuildInputs = [ pkgs.zstd ];
          sourceRoot = ".";
          unpackPhase = ''
            runHook preUnpack
            zstd -dc "$src" | tar -x
            runHook postUnpack
          '';
          # The bundle ships its own JVM, extractors, and native tools; patching or
          # stripping them breaks code signatures and relative lookups.
          dontConfigure = true;
          dontBuild = true;
          dontFixup = true;
          dontStrip = true;
          installPhase = ''
            runHook preInstall
            mkdir -p "$out/share" "$out/bin"
            mv codeql "$out/share/codeql"
            # A symlink lets the CLI resolve its bundled qlpacks/ next to the real binary.
            ln -s "$out/share/codeql/codeql" "$out/bin/codeql"
            runHook postInstall
          '';
          meta = {
            description = "GitHub CodeQL CLI bundle with precompiled query packs";
            homepage = "https://github.com/github/codeql-action";
            platforms = builtins.attrNames codeqlBundles;
          };
        };
      in
      {
        devShells.default = pkgs.mkShell {
          packages = with pkgs; [
            bashInteractive
            bun
            curl
            docker-client
            docker-compose
            gcc
            git
            gnumake
            go-task
            jq
            lefthook
            lychee
            lsof
            nodejs_26
            pkg-config
            postgresql_14
            python311
            trufflehog
            uv
          ]
          ++ [
            betterleaks
            hadolint
          ];

          env = {
            UV_LINK_MODE = "copy";
            UV_PYTHON = "${pkgs.python311}/bin/python";
            LD_LIBRARY_PATH = pkgs.lib.makeLibraryPath runtimeLibs;
          };

          shellHook = ''
            export PATH="$HOME/.local/bin:$PWD/ui/node_modules/.bin:$PATH:$PWD/.venv/bin"

            if [ ! -d .venv ]; then
              echo "Run: uv sync --locked --all-groups --all-packages"
            fi

            if [ ! -d ui/node_modules ]; then
              echo "Run: bun install --frozen-lockfile"
            fi
          '';
        };

        # Opt-in shell for `task code-quality-local`: the default shell plus CodeQL.
        devShells.codeql = self.devShells.${system}.default.overrideAttrs (old: {
          nativeBuildInputs = old.nativeBuildInputs ++ [ codeql ];
        });
      }
    );
}
