#!/usr/bin/env bash
# Synchronize a host checkout after cloning or pulling.
set -euo pipefail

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
mise run setup-plugins
