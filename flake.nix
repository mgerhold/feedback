{
  description = "Training feedback | uv";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";
    flake-utils.url = "github:numtide/flake-utils";
    git-hooks.url = "github:cachix/git-hooks.nix";
    git-hooks.inputs.nixpkgs.follows = "nixpkgs";
  };

  outputs = { self, nixpkgs, flake-utils, git-hooks }:
    flake-utils.lib.eachDefaultSystem (system:
      let
        pkgs = import nixpkgs {
          inherit system;
        };
        pre-commit-check = git-hooks.lib.${system}.run {
          src = ./.;
          package = pkgs.prek;
          hooks = {
            ruff-format = {
              enable = true;
              name = "ruff format";
              entry = "uv run ruff format";
              files = "^(app|tests|scripts)/.*\\.py$";
              language = "system";
              before = [ "ruff-check" ];
            };
            ruff-check = {
              enable = true;
              name = "ruff check";
              entry = "uv run ruff check --fix";
              files = "^(app|tests|scripts)/.*\\.py$";
              language = "system";
            };
          };
        };
      in {
        checks.pre-commit-check = pre-commit-check;

        devShells.default = pkgs.mkShell {
          name = "dev";

          packages = with pkgs; [
            git
            python313
            just
            uv
          ] ++ pre-commit-check.enabledPackages;

          shellHook = pre-commit-check.shellHook + ''
            echo ""
            echo "==========| Dev Shell |=========="
            echo "Development environment ready"
            echo ""
            git --version
            just --version
            uv --version
            echo ""
            echo "'just' for available commands."
            echo "================================="
            echo ""
          '';
        };
      });
}
