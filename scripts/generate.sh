#!/usr/bin/env bash
# The code generators whose output is committed, shared by mise.toml and the DevContainer. Each
# task is a task_<name> function below, with - written as _. The checks that the output is up to
# date are in scripts/ci.sh.
#
# Runs on bash 3.2, the /bin/bash of macOS. Failures rely on errexit, which bash switches off
# inside `if`, `&&`, and `||`: never call a task from one of those.
set -euo pipefail

CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

# A value from the environment wins, even an empty one.
export UV_LINK_MODE="${UV_LINK_MODE-copy}"

list_tasks() {
  cat <<'TASKS'
generate                         Run every generator below except generate-deploy-bundle
generate-plugin-catalog          Generate the offline plugin catalog and its JSON Schema
generate-task-catalog            Generate the API's catalog of the built-in tasks
generate-triage-report-contract  Generate pi-qdash's triage report contract
generate-openapi                 Generate the OpenAPI document from the API
generate-python-schema           Generate the Python client's models from the OpenAPI document
generate-python-sdk              Generate the Python SDK from the OpenAPI document (npx, Docker)
generate-typescript-sdk          Generate the TypeScript SDK from the OpenAPI document (npx, Docker)
generate-ui-client               Generate the UI's client and schemas from the OpenAPI document
generate-client-ts               Generate the TypeScript client from the OpenAPI document
generate-deploy-bundle           Generate the standalone Compose files in deploy/
TASKS
}

usage() {
  cat <<'USAGE'
Usage: scripts/generate.sh TASK [TASK ...]
       scripts/generate.sh --list | --help

Runs the generators in order and stops at the first failure. Works from any directory.

  --list       List the tasks
  -h, --help   Show this help

Tasks:
USAGE
  list_tasks
}

# Runs a command after printing it.
run() {
  printf '==> %s\n' "$*" >&2
  "$@"
}

# Runs a command in a directory of the repository.
run_in() {
  local dir="$1"
  shift
  printf '==> (cd %s) %s\n' "$dir" "$*" >&2
  (cd "$dir" && exec "$@")
}

is_task() {
  case "$1" in
    "" | *[!a-z-]*) return 1 ;;
  esac
  declare -F "task_${1//-/_}" >/dev/null
}

task_generate() {
  task_generate_plugin_catalog
  task_generate_task_catalog
  task_generate_triage_report_contract
  task_generate_openapi
  # The rest reads the OpenAPI document.
  task_generate_python_schema
  task_generate_python_sdk
  task_generate_typescript_sdk
  task_generate_ui_client
  task_generate_client_ts
  run_in ui bun run fmt
  run_in ui bun run lint:fix
}

task_generate_plugin_catalog() {
  run uv run scripts/generate_plugin_catalog.py
}

task_generate_task_catalog() {
  run uv run --all-packages scripts/generate_task_catalog.py
}

task_generate_triage_report_contract() {
  run uv run python scripts/generate_triage_report_contract.py
}

# Runs in a subshell, whose exit removes the temporary file. That file is beside the document, so mv
# replaces the document in one step and any failure before it keeps the old one.
task_generate_openapi() (
  document="$(mktemp docs/oas/.openapi.json.XXXXXX)"
  trap 'rm -f "$document"' EXIT
  echo "==> write docs/oas/openapi.json" >&2
  ENV="test" uv run python -c '
import json, os
from dotenv import load_dotenv

load_dotenv(".env")
os.environ["ENV"] = "test"
from qdash.api.main import app

print(json.dumps(app.openapi(), ensure_ascii=False, indent=2))
' >"$document"
  # mktemp makes the file readable by its owner only.
  chmod 644 "$document"
  mv -f "$document" docs/oas/openapi.json
)

task_generate_python_schema() {
  run uv run python scripts/generate_python_client_models.py
}

task_generate_python_sdk() {
  run uv run python scripts/generate_python_sdk.py
}

task_generate_typescript_sdk() {
  run node sdks/typescript/scripts/generate.mjs
}

task_generate_ui_client() {
  run_in ui bun run generate:api
}

task_generate_client_ts() {
  run_in clients/typescript bun run generate
}

task_generate_deploy_bundle() {
  run python3 scripts/generate_deploy_bundle.py --sync-deploy
}

main() {
  local argument
  for argument in "$@"; do
    case "$argument" in
      -h | --help)
        usage
        return 0
        ;;
      --list)
        list_tasks
        return 0
        ;;
    esac
  done
  if [ "$#" -eq 0 ]; then
    usage >&2
    return 2
  fi
  # Refuse a misspelled name before running anything.
  for argument in "$@"; do
    if ! is_task "$argument"; then
      echo "generate.sh: unknown task '$argument'; run scripts/generate.sh --list" >&2
      return 2
    fi
  done
  for argument in "$@"; do
    "task_${argument//-/_}"
  done
}

main "$@"
