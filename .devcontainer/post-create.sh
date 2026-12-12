#!/usr/bin/env bash
set -euo pipefail

sudo mkdir -p \
  "${HOME}/.cache/pip" \
  "${HOME}/.cache/uv" \
  "${HOME}/.cache/ruff" \
  "${HOME}/.cache/pytest" \
  "${HOME}/.cache/coverage" \
  /commandhistory \
  /workspace/qdash/.venv \
  /workspace/qdash/node_modules \
  /workspace/qdash/ui/node_modules
sudo chown -R "$(id -u):$(id -g)" \
  "${HOME}/.cache" \
  /commandhistory \
  /workspace/qdash/.venv \
  /workspace/qdash/node_modules \
  /workspace/qdash/ui/node_modules

cd /workspace/qdash

uv sync --locked --all-groups --all-packages --all-extras

# The UI, runtime, pi packages, TypeScript client, and SDK share the root bun.lock.
bun install --frozen-lockfile

lefthook install
