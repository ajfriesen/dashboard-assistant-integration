{
  description = "Dashboard Assistant Home Assistant integration — dev shell";

  inputs = {
    # Same channel the OS repo pins, so both dev shells resolve from one store.
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";
  };

  outputs =
    { self, nixpkgs }:
    let
      system = "x86_64-linux";
      pkgs = nixpkgs.legacyPackages.${system};
    in
    {
      devShells.${system}.default = pkgs.mkShell {
        packages = [
          # Conventional Commits tooling: `cz commit` for a guided message,
          # `cz check` to lint one. Versioning/changelog itself is handled by
          # release-please in CI (see .github/workflows/release-please.yml); this
          # is purely to author and validate the commit messages it reads.
          pkgs.commitizen

          # Lint and format (`ruff check`, `ruff format`); config in ruff.toml.
          # CI pins the same version in .github/workflows/test.yml.
          pkgs.ruff

          # The test suite (`pytest`). Home Assistant's own Python package set,
          # so `homeassistant` and its pytest plugin are the versions nixpkgs
          # builds and tests together, rather than whatever pip resolves.
          # `withPackages` would hand over the stock set, so the packages come
          # from HA's overridden one instead.
          (
            let
              hassPython = pkgs.home-assistant.python3Packages;
            in
            hassPython.python.withPackages (_: [
              hassPython.pytest
              hassPython.homeassistant
              hassPython.pytest-homeassistant-custom-component
              # The voice assistant's satellite speaks Wyoming (manifest.json);
              # Home Assistant only installs it for its own Wyoming integration.
              hassPython.wyoming
            ]
            # The Bluetooth proxy registers a scanner with Home Assistant's
            # Bluetooth integration (manifest.json dependencies), whose
            # requirements Home Assistant installs only at runtime.
            ++ (pkgs.home-assistant.getPackages "bluetooth") hassPython
            ++ (pkgs.home-assistant.getPackages "usb") hassPython)
          )
        ];

        # Point git at the version-controlled hook (.githooks/commit-msg) so every
        # commit is checked against Conventional Commits locally, not just PRs in
        # CI. Idempotent — safe to re-run on each shell entry.
        shellHook = ''
          if [ -d .git ]; then
            git config core.hooksPath .githooks
          fi
          echo "commitizen ready — 'cz commit' for a guided message, 'cz check' to lint."
        '';
      };

      formatter.${system} = pkgs.nixfmt;
    };
}
