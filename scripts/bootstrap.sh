#!/usr/bin/env bash
# Synchronize a host checkout after cloning or pulling.
set -euo pipefail

usage() {
  cat <<'USAGE'
Usage: ./scripts/bootstrap.sh [--core]

Trust mise.toml, install the locked tools, then sync the workspace dependencies and Git hooks.

Options:
  --core      Install only the Core environment, without the Qubex and Slack plugins. This also
              removes plugin packages that an earlier run installed.
  -h, --help  Show this help and exit.

To sync again after pulling, run `mise run sync`, or `mise run sync -- --core` for Core only.
USAGE
}

setup_task=setup-plugins
while [ "$#" -gt 0 ]; do
  case "$1" in
    --core) setup_task=setup-core ;;
    -h | --help)
      usage
      exit 0
      ;;
    *)
      echo "bootstrap.sh: unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
  shift
done

if ! command -v mise >/dev/null 2>&1; then
  echo "Install mise (https://mise.jdx.dev/) and put it on PATH, then rerun ./scripts/bootstrap.sh." >&2
  exit 127
fi

cd "$(dirname "${BASH_SOURCE[0]}")/.."

# Personal tools have no entries in the project's lockfile.
config_dir="${MISE_CONFIG_DIR:-${XDG_CONFIG_HOME:-$HOME/.config}/mise}"
export MISE_IGNORED_CONFIG_PATHS="${MISE_IGNORED_CONFIG_PATHS:+$MISE_IGNORED_CONFIG_PATHS:}$config_dir"
mise trust mise.toml
mise install --locked
mise exec -- ./scripts/ci.sh "$setup_task"
