#!/usr/bin/env bash
# The setup, check, test, build, and docs tasks shared by the CI workflows, mise.toml, and
# scripts/check_fast.py. Each task is a task_<name> function below, with - written as _. The
# generators are in scripts/generate.sh.
#
# Runs on bash 3.2, the /bin/bash of macOS. Failures rely on errexit, which bash switches off
# inside `if`, `&&`, and `||`: never call a task from one of those. To read the status of a task,
# start it in the background and `wait` for it.
set -euo pipefail

CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
ROOT="$PWD"

# A value from the environment wins, even an empty one.
export UV_LINK_MODE="${UV_LINK_MODE-copy}"

FORCE=""
# The arguments after check-affected.
CHECK_FAST_ARGS=()
# The build tasks that already ran, each between spaces; dependents share one build.
BUILT=" "
# Temporary files. The outermost ci.sh process creates the directory, hands it to its jobs, and
# removes it after they ended.
WORK_DIR=""
# Set while check-lanes runs: where jobs write their logs, and how many may run (0: no limit).
JOB_DIR=""
JOB_LIMIT=0

PYTHON_TESTS=(
  tests/ clients/python/tests/ sdks/python/tests/ sdks/plugin-python/tests/
  plugins/qdash-qubex/tests/ plugins/qdash-qubex-emulator/tests/ plugins/qdash-slack/tests/
)

PYTHON_COVERAGE=(
  --cov=src/qdash --cov=clients/python/src/qdash/client --cov=sdks/python/src/qdash/sdk
  --cov=sdks/plugin-python/src/qdash/plugin_sdk --cov=plugins/qdash-qubex/src/qdash_qubex
  --cov=plugins/qdash-qubex-emulator/src/qdash_qubex_emulator
  --cov=plugins/qdash-slack/src/qdash_slack
)

# The tasks that may run side by side.
UI_JOBS=(ci-ui-test ci-ui-static)
PYTHON_JOBS=(check-lint-python ci-typecheck check-test-python check-sdks-generated)
TYPESCRIPT_JOBS=(ci-ts-lint test-client-ts check-sdk-ts-package ci-pi-packages ci-agent-runtime)

list_tasks() {
  cat <<'EOF'
setup-core                      Install the Core environment (no plugins, no Docker)
setup-plugins                   Install every workspace package, dependency group, and extra
install-git-hooks               Install the lefthook pre-commit hook
upgrade-uv-lock                 Upgrade the packages in uv.lock and sync the environment
lint                            Lint and format Python, the UI, and the TypeScript packages (auto-fix)
lint-python                     Lint and format Python (auto-fix)
lint-ui                         Lint and format the UI (auto-fix)
lint-ts                         Lint and format the TypeScript packages outside ui/ (auto-fix)
lint-dockerfiles                Lint every tracked Dockerfile with hadolint
test                            Run all Python tests
test-fast                       Run all Python tests, stopping at the first failure
test-parallel                   Run all Python tests on every core
test-coverage                   Run all Python tests with a terminal and HTML coverage report
test-api                        Run the API router tests
test-workflow                   Run the workflow engine and Qubex plugin tests
test-repository                 Run the workflow repository tests
test-compatibility              Run the frozen historical plugin compatibility suite
test-client                     Run the Python client tests
test-sdk                        Run the Python SDK tests
test-plugin-sdk                 Run the Python plugin SDK tests
test-ui                         Run the UI tests
sync-python                     Sync the uv environment with every workspace package
ci                              Run ci-lint, ci-typecheck, and ci-test
ci-lint                         Check Python linting and generated files
ci-typecheck                    Run ty type checking
ci-test                         Run all Python tests with coverage
check-lint-python               Run ci-lint without the Fern SDK check
check-test-python               Run all Python tests without coverage
check-sdk-codegen-quality       Check the names and imports of the generated SDKs
check-plugin-sdk-api            Check the plugin SDK API against its baseline
update-plugin-sdk-api-baseline  Rewrite the plugin SDK API baseline (review the diff)
check-locks                     Check that uv.lock is up to date
check-deploy-bundle             Check that the Compose files in deploy/ are up to date
check-python-sdk-generated      Check that the generated Python SDK is up to date (npx, Docker)
check-typescript-sdk-generated  Check that the generated TypeScript SDK is up to date (npx, Docker)
check-sdks-generated            Check both generated SDKs, one after the other
check-betterleaks-version       Check that betterleaks is the release pinned in mise.toml
scan-leaks                      Scan the full Git history for leaks
scan-leaks-staged               Scan staged files for leaks
scan-leaks-local                Scan tracked files and commits not in LEAKS_BASE for leaks
scan-secrets                    Scan the Git history for verified secrets with TruffleHog
scan-secrets-all                Scan the Git history for verified and unverified secrets
build-client-ts                 Build the local TypeScript client and SDK
build-client-ts-package         Build the TypeScript client
build-sdk-ts-package            Build the TypeScript SDK
test-client-ts                  Check the TypeScript client
test-sdk-ts                     Check the generated TypeScript SDK, then the SDK package
check-sdk-ts-package            Check the TypeScript SDK package
ci-ts-lint                      Check the TypeScript packages outside ui/ (no auto-fix)
ci-pi-packages                  Check the pi packages and the MCP server
ci-agent-runtime                Check agent-runtime
ci-ui                           Run the UI tests, static checks, and audit
ci-ui-test                      Run the UI tests
ci-ui-static                    Run the UI static checks and audit
ci-ui-build                     Build the UI for production
knip                            Check for unused exports, dependencies, and files in the UI
knip-fix                        Remove unused exports and dependencies from the UI
build-docs                      Build the documentation site
check-docs                      Build the docs, then check, lint, and type check them
check-docs-links                Build the docs, then check links and anchors
check-docs-mermaid              Build the docs, then render every Mermaid diagram in Chromium
docs-video                      Render the demo video, README GIF, and poster (ffmpeg)
drawio-export                   Export docs/diagrams/*.drawio to PNG (draw.io CLI, xvfb-run)
check-core                      Run the Docker-free Core checks in a Core-only environment
check-lanes                     Run the read-only checks of check in parallel
check                           Run the full pre-push check
check-affected                  Check affected areas before a push from the DevContainer
EOF
}

usage() {
  cat <<'EOF'
Usage: scripts/ci.sh [--force] [--done TASK] TASK [TASK ...]
       scripts/ci.sh check-affected [ARG ...]
       scripts/ci.sh --list | --help

Runs the tasks in order and stops at the first failure. Works from any directory. Everything after
check-affected goes to scripts/check_fast.py, such as --dry-run.

  --force      Run build and generation checks even when their inputs have not changed
  --done TASK  Treat the build task TASK as already run, when the caller ran it itself
  --job DIR    Run as a job of the ci.sh process that owns DIR (set by the script itself)
  --list       List the tasks
  -h, --help   Show this help

Tasks:
EOF
  list_tasks
}

# --- Running commands ---

# Runs a command after printing it, as a CI log needs to show which one failed.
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

run_task() {
  case "$BUILT" in
    *" $1 "*) return 0 ;;
  esac
  "task_${1//-/_}"
  case "$1" in
    build-*) BUILT="$BUILT$1 " ;;
  esac
}

# Waits for every process, then returns the first failure.
wait_all() {
  local pid code status=0
  for pid in "$@"; do
    code=0
    wait "$pid" || code=$?
    [ "$status" -ne 0 ] || status=$code
  done
  return "$status"
}

# Runs tasks side by side. A failure does not stop the others.
run_parallel() {
  local name pids=()
  for name in "$@"; do
    run_job "$name" &
    pids+=("$!")
  done
  wait_all "${pids[@]}"
}

# Runs tasks in a new ci.sh process that handles signals as usual. Bash starts background jobs
# with SIGINT and SIGQUIT ignored, bash 3.2 cannot undo that, and the tests of a job inherit it.
# Python itself ignores SIGPIPE and SIGXFSZ, so those are reset too.
run_job_process() {
  local built arguments=(--job "$WORK_DIR")
  [ -z "$FORCE" ] || arguments+=(--force)
  for built in $BUILT; do
    arguments+=(--done "$built")
  done
  python3 -c '
import os, signal, sys
for name in ("SIGINT", "SIGQUIT", "SIGPIPE", "SIGXFSZ"):
    signal.signal(getattr(signal, name), signal.SIG_DFL)
os.execv(sys.argv[1], sys.argv[1:])
' "$ROOT/scripts/ci.sh" "${arguments[@]}" "$@"
}

# Runs one task of run_parallel. Under check-lanes it waits for a free slot and prints the task's
# output in one piece when the task ends.
run_job() {
  local name="$1" log code=0 result="passed"
  if [ -z "$JOB_DIR" ]; then
    run_job_process "$name"
    return
  fi
  log="$JOB_DIR/$name.log"
  # Descriptor 9 holds one line per free slot, and 8 one line while nobody prints.
  [ "$JOB_LIMIT" -eq 0 ] || read -r _ <&9
  printf '==> [%s] started\n' "$name" >&2
  run_job_process "$name" >"$log" 2>&1 8>&- 9>&- &
  wait "$!" || code=$?
  [ "$JOB_LIMIT" -eq 0 ] || echo >&9
  [ "$code" -eq 0 ] || result="failed (exit $code)"
  read -r _ <&8
  {
    printf '==> [%s] %s\n' "$name" "$result"
    cat "$log"
  } || true
  echo >&8
  [ "$code" -eq 0 ] || echo "$name" >>"$JOB_DIR/failed"
  return "$code"
}

# --- Stopping jobs ---

# Prints the parent and the ID of every process that has not ended; a stopped parent leaves its
# ended children behind as zombies. The DevContainer has no ps, but Linux has /proc, where a
# process that ends meanwhile only makes grep fail.
process_parents() {
  if [ -r /proc/self/status ]; then
    { grep -EHs '^(State|PPid):' /proc/[0-9]*/status || true; } \
      | awk -F '[/: \t]+' '
          $5 == "State" { state = $6 }
          $5 == "PPid" && state !~ /^[ZX]/ { print $6, $3 }'
  else
    ps -A -o ppid=,pid=,stat= | awk '$3 !~ /^Z/ { print $1, $2 }'
  fi
}

# Terminates processes and all their descendants, and nothing else in the process group. Each
# generation is paused before its children are listed, so none can start a process unseen.
#
# The deepest generation is terminated first, and its parents only after it ended, so no process
# loses its parent while others are paused. (On macOS, SIGTERM ends even a paused process.) Otherwise
# macOS may send SIGHUP to the whole process group: in the session of launchd, where CI runners
# start their commands, it takes a group for orphaned once enough members adopted by launchd ended,
# and hangs up an orphaned group that has a stopped member.
#
# Each generation has at least 5 seconds to clean up, or 2 once one had to be killed.
stop_tree() {
  local generations=() generation="$*" grace=5 deadline
  while [ -n "$generation" ]; do
    # shellcheck disable=SC2086 # A list of process IDs, here and below.
    kill -STOP $generation 2>/dev/null || true
    generations=("$generation" ${generations[@]+"${generations[@]}"})
    generation="$(process_parents \
      | awk -v parents=" $generation " 'index(parents, " " $1 " ") { printf "%s ", $2 }')"
  done
  for generation in "${generations[@]}"; do
    # shellcheck disable=SC2086
    kill -TERM $generation 2>/dev/null || true
    # shellcheck disable=SC2086
    kill -CONT $generation 2>/dev/null || true
    deadline=$((SECONDS + grace))
    while any_alive "$generation"; do
      # SECONDS counts whole seconds, so -ge could cut the last one short.
      if [ "$SECONDS" -gt "$deadline" ]; then
        # shellcheck disable=SC2086
        kill -KILL $generation 2>/dev/null || true
        grace=2
        break
      fi
      sleep 0.05
    done
  done
}

# Whether any process of a space-separated list has not ended.
any_alive() {
  [ -n "$(process_parents | awk -v pids=" $1 " 'index(pids, " " $2 " ")')" ]
}

# Ends this shell on a signal together with the background jobs it started.
stop() {
  local children
  # On Ctrl-C every ci.sh process of the group stops its jobs at once, and tools end in any order,
  # so macOS may still send the SIGHUP described above. The commands below ignore it as well.
  trap '' HUP INT TERM
  # The IDs come one per line; stop_tree expects spaces between them.
  children="$(jobs -pr | tr '\n' ' ')"
  children="${children% }"
  [ -z "$children" ] || stop_tree "$children"
  exit "$1"
}

# Subshells drop the traps of their parent, so one that starts jobs calls this again.
stop_jobs_on_signals() {
  trap 'stop 129' HUP
  trap 'stop 130' INT
  trap 'stop 143' TERM
}

# --- Skipping work whose inputs have not changed ---

# Prints one hash over the names and contents of the files at the given paths.
fingerprint() {
  local hash=(sha256sum)
  command -v sha256sum >/dev/null 2>&1 || hash=(shasum -a 256)
  find "$@" -type f ! -path '*/__pycache__/*' -exec "${hash[@]}" {} + | LC_ALL=C sort | "${hash[@]}"
}

# Whether the task last passed with this fingerprint. .task/ is ignored by Git, so a fresh
# checkout, as in CI, always runs the task.
is_fresh() {
  [ -z "$FORCE" ] && [ "$(cat ".task/ci/$1" 2>/dev/null)" = "$2" ]
}

forget() {
  rm -f ".task/ci/$1"
}

remember() {
  mkdir -p .task/ci
  printf '%s\n' "$2" >".task/ci/$1"
}

check_resources() {
  python3 "$ROOT/scripts/check_resources.py" "$@"
}

# --- Setup ---

task_setup_core() {
  # An exact sync: it also removes plugin packages a previous setup-plugins installed.
  run uv sync --locked
  # The UI, runtime, pi packages, TypeScript client, and SDK share the root bun.lock.
  run bun install --frozen-lockfile
  run_task install-git-hooks
}

task_setup_plugins() {
  run uv sync --locked --all-groups --all-packages --all-extras
  # Create the host directory Compose mounts, so Docker does not create it owned by root.
  # The rest of the setup does not need it, so a path this user cannot create only warns.
  # shellcheck disable=SC2016 # The inner sh expands these, with the settings of the env files.
  python3 "$ROOT/scripts/run_with_compose_env.py" \
    QUBEX_CONFIG_PATH CONFIG_PATH QDASH_HOME -- sh -c '
    dir="${QUBEX_CONFIG_PATH:-${CONFIG_PATH:-${QDASH_HOME:-.}/data/plugins/qubex}}"
    case "$dir" in "~/"*) dir="$HOME/${dir#"~/"}" ;; esac
    mkdir -p "$dir" || echo "warning: create $dir by hand before you start Compose" >&2'
  run bun install --frozen-lockfile
  run_task install-git-hooks
}

# Hooks live in the shared git directory, so one install covers every linked worktree.
task_install_git_hooks() {
  if ! git rev-parse --git-dir >/dev/null 2>&1; then
    echo "Not a git checkout: skipping lefthook install"
  elif ! command -v lefthook >/dev/null 2>&1; then
    echo "lefthook is not on PATH: skipping the pre-commit leak scan hook" >&2
  else
    lefthook install
  fi
}

task_upgrade_uv_lock() {
  run uv sync --all-groups --all-packages --all-extras --no-cache --upgrade
}

# --- Linting and formatting with auto-fix ---

task_lint() {
  run_task lint-python
  run_task lint-ui
  run_task lint-ts
}

task_lint_python() {
  run uv run ruff check --fix --quiet .
  run uv run ruff format --quiet .
}

task_lint_ui() {
  run_in ui bun run fmt
  run_in ui bun run lint:fix
}

task_lint_ts() {
  run bun run fmt:ts
  run bun run lint:ts:fix
}

# --- Python ---

check_generated_files() {
  run uv run scripts/generate_plugin_catalog.py --check
  run_task check-deploy-bundle
  run uv run --all-packages scripts/generate_task_catalog.py --check
  run uv run python scripts/generate_python_client_models.py --check
  run_task check-sdk-codegen-quality
}

check_python_source() {
  run_task check-plugin-sdk-api
  run uv run ruff check .
  run uv run ruff format --check .
}

task_ci_lint() {
  check_generated_files
  run_task check-python-sdk-generated
  check_python_source
}

# ci-lint without the Fern SDK check, which check-sdks-generated runs.
task_check_lint_python() {
  check_generated_files
  check_python_source
}

task_ci_typecheck() {
  local package
  # scripts/check_fast.py keeps the same paths in TYPECHECK_ROOTS.
  run uv run ty check \
    src/qdash/common src/qdash/datamodel src/qdash/dbmodel src/qdash/repository \
    src/qdash/runtime src/qdash/cli src/qdash/api src/qdash/workflow \
    clients/python/src/qdash/client sdks/python/src/qdash/sdk sdks/python/src/qdash/calibration \
    sdks/plugin-python/src/qdash/plugin_sdk \
    clients/python/tests sdks/python/tests sdks/plugin-python/tests tests
  # Each of these has its own ty settings. qdash-slack is checked against the plugin SDK alone.
  # The starter example, the Qibocal and Tergite emulators, and the Quantum Machines, LabOne Q,
  # and Qblox backends sit outside the workspace; the settings of the emulators and backends
  # ignore the runtime modules that need their optional extras.
  for package in \
    plugins/qdash-qubex plugins/qdash-qubex-emulator plugins/qdash-slack \
    examples/minimal-backend-plugin \
    plugins/qdash-qibocal-emulator plugins/qdash-tergite-emulator \
    plugins/qdash-qm plugins/qdash-laboneq plugins/qdash-qblox; do
    run_in "$package" uv run --project ../.. ty check src tests
  done
}

task_ci_test() {
  local xdist
  xdist="$(check_resources --pytest-xdist-args)"
  # shellcheck disable=SC2086 # The script prints several arguments.
  run uv run pytest "${PYTHON_TESTS[@]}" $xdist -v --tb=short \
    "${PYTHON_COVERAGE[@]}" --cov-report=xml --cov-report=term
}

# The tests of ci-test. -q keeps the log to the failures instead of a line per test. No test uses
# the coverage or typeguard plugins; not loading them saves each xdist worker about 0.6 s.
task_check_test_python() {
  local xdist
  xdist="$(check_resources --pytest-xdist-args)"
  # shellcheck disable=SC2086 # The script prints several arguments.
  run uv run pytest "${PYTHON_TESTS[@]}" $xdist -q --tb=short -p no:cov -p no:typeguard
}

task_ci() {
  run_task ci-lint
  run_task ci-typecheck
  run_task ci-test
}

task_test() {
  local xdist
  xdist="$(check_resources --pytest-xdist-args)"
  # shellcheck disable=SC2086 # The script prints several arguments.
  run uv run pytest "${PYTHON_TESTS[@]}" $xdist -v
}

task_test_fast() {
  local xdist
  xdist="$(check_resources --pytest-xdist-args)"
  # shellcheck disable=SC2086 # The script prints several arguments.
  run uv run pytest "${PYTHON_TESTS[@]}" $xdist -v -x --tb=short
}

task_test_parallel() {
  run uv run pytest "${PYTHON_TESTS[@]}" -v -n auto --dist loadgroup
}

task_test_coverage() {
  run uv run pytest "${PYTHON_TESTS[@]}" "${PYTHON_COVERAGE[@]}" \
    --cov-report=term --cov-report=html
}

task_test_api() {
  run uv run pytest tests/qdash/api/ -v
}

task_test_workflow() {
  run uv run pytest tests/qdash/workflow/ plugins/qdash-qubex/tests/ \
    plugins/qdash-qubex-emulator/tests/ -v
}

task_test_repository() {
  run uv run pytest tests/qdash/workflow/execution/repository/ -v
}

task_test_compatibility() {
  run uv run pytest tests/compatibility/ -v
}

task_test_client() {
  run uv run pytest clients/python/tests/ -v
}

task_test_sdk() {
  run uv run --package qdash-sdk pytest sdks/python/tests/ -v
}

task_test_plugin_sdk() {
  run uv run --package qdash-plugin-sdk pytest sdks/plugin-python/tests/ -v
}

task_check_sdk_codegen_quality() {
  run uv run python scripts/codegen/validate_sdk.py --check
}

task_check_plugin_sdk_api() {
  run uv run python scripts/check_plugin_sdk_api.py --check
}

task_update_plugin_sdk_api_baseline() {
  run uv run python scripts/check_plugin_sdk_api.py --update-baseline
}

# One uv.lock covers the API, workflow, and dev dependencies of the workspace.
task_check_locks() {
  run uv lock --check
}

task_check_deploy_bundle() {
  run python3 "$ROOT/scripts/generate_deploy_bundle.py" --check
}

task_check_python_sdk_generated() {
  local inputs
  inputs="$(fingerprint docs/oas/openapi.json sdks/python/fern scripts/generate_python_sdk.py \
    scripts/codegen uv.lock sdks/python/src/qdash/sdk/_generated)"
  if is_fresh check-python-sdk-generated "$inputs"; then
    echo "check-python-sdk-generated is up to date" >&2
    return 0
  fi
  forget check-python-sdk-generated
  run uv run python scripts/generate_python_sdk.py --check
  remember check-python-sdk-generated "$inputs"
}

task_check_typescript_sdk_generated() {
  local inputs
  inputs="$(fingerprint docs/oas/openapi.json sdks/typescript/fern \
    sdks/typescript/scripts/generate.mjs sdks/typescript/src/_generated)"
  if is_fresh check-typescript-sdk-generated "$inputs"; then
    echo "check-typescript-sdk-generated is up to date" >&2
    return 0
  fi
  forget check-typescript-sdk-generated
  run node sdks/typescript/scripts/generate.mjs --check
  remember check-typescript-sdk-generated "$inputs"
}

# One after the other, so the two Fern Docker runs never overlap.
task_check_sdks_generated() {
  run_task check-python-sdk-generated
  run_task check-typescript-sdk-generated
}

task_lint_dockerfiles() {
  if ! command -v hadolint >/dev/null 2>&1; then
    echo "hadolint is not installed. Run with the mise toolchain (mise exec -- ./scripts/ci.sh lint-dockerfiles) or in the DevContainer." >&2
    exit 1
  fi
  git ls-files -z -- Dockerfile 'Dockerfile.*' '*/Dockerfile' '*/Dockerfile.*' \
    | xargs -0 hadolint
}

# --- Secret scanning ---

task_check_betterleaks_version() {
  run bash scripts/check_betterleaks_version.sh
}

task_scan_leaks() {
  run_task check-betterleaks-version
  GIT_CONFIG_COUNT=1 \
    GIT_CONFIG_KEY_0=safe.directory \
    GIT_CONFIG_VALUE_0="$PWD" \
    betterleaks git "$(git rev-parse --absolute-git-dir)" --config .betterleaks.toml --verbose
}

task_scan_leaks_staged() {
  run bash scripts/scan_staged_leaks.sh --verbose
}

# The script reads LEAKS_BASE, origin/develop when unset.
task_scan_leaks_local() {
  run bash scripts/scan_local_leaks.sh
}

task_scan_secrets() {
  run trufflehog git file://. --only-verified --fail --exclude-paths=.trufflehog-exclude-paths.txt
}

task_scan_secrets_all() {
  run trufflehog git file://. --fail --exclude-paths=.trufflehog-exclude-paths.txt
}

# --- TypeScript packages, pi packages, and agent-runtime ---

task_build_client_ts() {
  run_parallel build-client-ts-package build-sdk-ts-package
}

# Builds a package when a source changed, or when a file the last build wrote is missing or
# changed, which dist_manifest.py checks.
build_ts_package() {
  local name="$1" dir="$2" script="$3" manifest="$4" inputs
  # The build scripts are defined in the root package.json.
  inputs="$(fingerprint "$dir/src" "$dir/package.json" "$dir"/tsconfig*.json \
    "$dir/vite.config.ts" package.json bun.lock)"
  if is_fresh "$name" "$inputs" \
    && python3 scripts/dist_manifest.py check "$dir/dist" "$manifest"; then
    echo "$name is up to date" >&2
    return 0
  fi
  forget "$name"
  run bun run "$script"
  run python3 scripts/dist_manifest.py write "$dir/dist" "$manifest"
  remember "$name" "$inputs"
}

task_build_client_ts_package() {
  build_ts_package build-client-ts-package clients/typescript build:client \
    .task/dist/qdash-client.json
}

task_build_sdk_ts_package() {
  build_ts_package build-sdk-ts-package sdks/typescript build:sdk .task/dist/qdash-sdk.json
}

task_test_client_ts() {
  run_in clients/typescript bun run check
}

task_test_sdk_ts() {
  run_task check-typescript-sdk-generated
  run_task check-sdk-ts-package
}

task_check_sdk_ts_package() {
  run_in sdks/typescript bun run check
}

task_ci_ts_lint() {
  run bun run fmt:ts:check
  run bun run lint:ts
}

task_ci_pi_packages() {
  local package
  run_task build-client-ts
  for package in pi-qdash pi-qcaleval qdash-mcp; do
    run bun run --filter "@oqtopus-team/$package" check
    run bun run --filter "@oqtopus-team/$package" test
  done
  run node --test .github/scripts/pi-package-release.test.mjs \
    .github/scripts/client-release.test.mjs .github/scripts/sdk-package-release.test.mjs
}

task_ci_agent_runtime() {
  local workers
  run_task build-client-ts
  workers="$(check_resources --field agent_runtime_workers)"
  # Splits the test files over several bun test processes; the suites mostly wait on I/O.
  run_in agent-runtime bun scripts/run-tests.mjs "--workers=$workers"
  run_in agent-runtime bun run check
}

# --- UI ---

# The static checks finish while Vitest runs instead of after it.
task_ci_ui() {
  run_parallel "${UI_JOBS[@]}"
}

task_ci_ui_test() {
  local workers
  workers="$(check_resources --field vitest_workers)"
  run_in ui bun run test:run "--maxWorkers=$workers"
}

task_test_ui() {
  run_in ui bun run test:run
}

task_ci_ui_static() {
  # routes:generate writes src/routeTree.gen.ts, which the typecheck reads; Vitest does not
  # import it.
  run_in ui bun run routes:generate
  run_in ui bun run typecheck
  run_in ui bun run lint
  run_in ui bun run fmt:check
  run_in ui bun run knip
  # Bun <1.4 cannot read the current lockfile format, even when other UI commands succeed.
  # The audit covers every package in the root bun.lock, not only the UI's.
  # The wrapper adds time-limited advisory exceptions and fails once any of them expires.
  run_in ui node --test ../.github/scripts/audit-exceptions.test.mjs
  run_in ui node ../.github/scripts/audit-exceptions.mjs -- bunx bun@1.4.0 audit
}

task_ci_ui_build() {
  run_in ui bun run build
}

task_knip() {
  run_in ui bun run knip
}

task_knip_fix() {
  run_in ui bun run knip:fix
}

# --- Docs ---

task_build_docs() {
  run_in docs bun run docs:build
}

task_check_docs() {
  run_task build-docs
  run_in docs bun run docs:check
  run_in docs bun run docs:lint
  run_in docs bun run docs:typecheck
}

task_check_docs_links() {
  run_task build-docs
  check_built_links
}

task_check_docs_mermaid() {
  run_task build-docs
  run_in docs bunx playwright install --only-shell chromium
  run_in docs bun run docs:check-mermaid
}

task_docs_video() {
  local dir=docs/demos/video video=docs/demos/video/out/qdash-demo.mp4 public=docs/public
  run_in "$dir" bun install
  run_in "$dir" bun run render
  mkdir -p "$public/videos"
  run ffmpeg -v error -y -i "$video" \
    -vf "fps=10,scale=720:-1:flags=lanczos,split[s0][s1];[s0]palettegen=max_colors=96:stats_mode=diff[p];[s1][p]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle" \
    -loop 0 "$public/images/qdash-demo.gif"
  run ffmpeg -v error -y -i "$video" -vf "scale=1280:-2" -c:v libx264 -preset slow -crf 26 \
    -pix_fmt yuv420p -movflags +faststart -c:a aac -b:a 128k "$public/videos/qdash-demo.mp4"
  run ffmpeg -v error -y -ss 6.5 -i "$video" -frames:v 1 -vf "scale=1280:-2" \
    "$public/images/qdash-demo-poster.png"
}

task_drawio_export() {
  local file display=10
  for file in docs/diagrams/*.drawio; do
    run xvfb-run -n "$display" drawio --no-sandbox --export --format png --embed-diagram \
      --scale 2 --output "$file.png" "$file"
    display=$((display + 1))
  done
}

check_built_links() {
  local links="$WORK_DIR/links" entry file
  mkdir "$links" "$links/source" "$links/site"
  # Pages link to site paths without the base (/user-guide/...) and embed assets with it
  # (/qdash/images/...); resolve both against the built site. With prepared docs versions, the
  # pages of the working tree are served under /develop/.
  for entry in docs/dist/develop/* docs/dist/*; do
    if [ -e "$entry" ] && [ ! -e "$links/source/$(basename "$entry")" ]; then
      ln -s "$ROOT/$entry" "$links/source/$(basename "$entry")"
    fi
  done
  ln -s "$ROOT/docs/dist" "$links/source/qdash"
  # Matches isDocsMarkdown in .github/scripts/docs-link-inputs.mjs.
  git ls-files --cached --others --exclude-standard docs \
    | while IFS= read -r file; do
      case "$file" in
        docs/src/content/docs/*.md | docs/src/content/docs/*.mdx | \
          docs/src/content/docs-*/*.md | docs/src/content/docs-*/*.mdx | docs/demos/*.md | \
          docs/CONTRIBUTING.md | docs/CODE_OF_CONDUCT.md | docs/SECURITY.md)
          if [ -f "$file" ]; then
            printf '%s\n' "$file"
          fi
          ;;
      esac
    done >"$links/inputs"
  run lychee --config lychee.toml --root-dir "$links/source" --files-from "$links/inputs"
  ln -s "$ROOT/docs/dist" "$links/site/qdash"
  run lychee --config lychee.toml --offline --scheme file --include-fragments=full \
    --root-dir "$links/site" -- 'docs/dist/**/*.html'
}

# --- Aggregate checks ---

task_check_core() {
  local xdist
  xdist="$(check_resources --pytest-xdist-args)"
  # Return the environment to Core only: check and setup-plugins install the plugins.
  run uv sync --locked
  run uv run --no-sync python scripts/verify_core_without_qubex.py
  run uv run --no-sync ruff check .
  run uv run --no-sync ruff format --check .
  run uv run --no-sync python scripts/codegen/validate_sdk.py --check
  run uv run --no-sync python scripts/check_plugin_sdk_api.py --check
  run_task check-deploy-bundle
  run uv run --no-sync ty check \
    src/qdash/common src/qdash/datamodel src/qdash/dbmodel src/qdash/repository \
    src/qdash/runtime src/qdash/cli src/qdash/api src/qdash/workflow \
    clients/python/src/qdash/client sdks/python/src/qdash/sdk sdks/python/src/qdash/calibration \
    sdks/plugin-python/src/qdash/plugin_sdk sdks/python/tests sdks/plugin-python/tests
  # The API and workflow suites, and the two ignored files, exercise the Qubex plugins;
  # verify_core_without_qubex.py covers what core needs from those layers.
  # shellcheck disable=SC2086 # check_resources.py prints several arguments.
  run uv run --no-sync pytest \
    sdks/python/tests sdks/plugin-python/tests tests/compatibility tests/docs tests/infra \
    tests/scripts tests/qdash/agent tests/qdash/common tests/qdash/datamodel \
    tests/qdash/dbmodel tests/qdash/repository tests/qdash/runtime tests/qdash/cli \
    --ignore=tests/infra/test_plugin_boundary_guardrails.py \
    --ignore=tests/scripts/test_generate_task_catalog.py \
    $xdist -q --tb=short -p no:cov -p no:typeguard
}

task_check() {
  # Fail fast on the wrong scanner before the slower checks run.
  run_task check-betterleaks-version
  check_after_scanner_guard
}

check_after_scanner_guard() (
  # On failure, name a stale Bun install as the likely cause after all other output.
  trap 'hint_stale_deps "$?"' EXIT
  # Auto-fixes write files, so they finish before any read-only check starts.
  run_task lint
  run_task check-lanes
  # Scan the tree last so no check is still writing files while it is copied.
  run_task scan-leaks-local
)

# `mise run check` on a host runs the same plan with the locked check-full as its full check.
task_check_affected() {
  run python3 "$ROOT/scripts/check_fast.py" --push container \
    ${CHECK_FAST_ARGS[@]+"${CHECK_FAST_ARGS[@]}"}
}

# Read-only, and never changes the exit status of the failing check.
hint_stale_deps() {
  if [ "$1" -ne 0 ]; then
    python3 "$ROOT/scripts/check_bun_deps.py" --hint-only || true
  fi
}

# The number of jobs at a time follows the host's CPU and RAM budget: low-spec hosts run one,
# standard hosts two, high-spec hosts all at once. The run continues after a failure and exits
# non-zero if any check fails.
task_check_lanes() (
  stop_jobs_on_signals
  exports="$(check_resources --shell)"
  eval "$exports"
  check_resources --summary
  JOB_LIMIT="$QDASH_CHECK_CONCURRENCY"
  # At most every job of the four lanes runs at once. More slots would change nothing, and a pipe
  # holds only a few thousand of them before writing to it blocks.
  jobs_at_once=$((${#PYTHON_JOBS[@]} + ${#TYPESCRIPT_JOBS[@]} + ${#UI_JOBS[@]} + 1))
  [ "$JOB_LIMIT" -le "$jobs_at_once" ] || JOB_LIMIT=$jobs_at_once
  JOB_DIR="$WORK_DIR/lanes"
  mkdir "$JOB_DIR"
  mkfifo "$JOB_DIR/printer" "$JOB_DIR/slots"
  exec 8<>"$JOB_DIR/printer" 9<>"$JOB_DIR/slots"
  echo >&8
  for ((slot = 0; slot < JOB_LIMIT; slot++)); do
    echo >&9
  done

  pids=()
  for lane in lane_python lane_typescript lane_ui lane_dockerfiles; do
    "$lane" &
    pids+=("$!")
  done
  status=0
  wait_all "${pids[@]}" || status=$?
  if [ -s "$JOB_DIR/failed" ]; then
    echo "Failed checks: $(paste -sd ' ' "$JOB_DIR/failed")" >&2
  fi
  exit "$status"
)

lane_python() {
  # Sync the uv environment once, as the --all-packages run in check-lint-python would, so the
  # parallel uv runs below do not race on the sync. It takes well under a second when the
  # environment is already in sync.
  run_parallel sync-python
  # The lint and generator checks and the slow Fern checks run beside the tests and ty.
  run_parallel "${PYTHON_JOBS[@]}"
}

task_sync_python() {
  run uv run --all-packages python -c ""
}

lane_typescript() {
  # Build the local client and SDK once before anything reads their dist/ output.
  run_task build-client-ts
  run_parallel "${TYPESCRIPT_JOBS[@]}"
}

lane_ui() {
  run_task ci-ui
}

lane_dockerfiles() {
  run_parallel lint-dockerfiles
}

# Runs the tasks in a job of their own. Bash handles a signal only between foreground commands but
# at once while it waits for a job, so this process can always stop the tasks and clean up.
supervise() {
  WORK_DIR="$(mktemp -d)"
  trap 'rm -rf "$WORK_DIR"' EXIT
  stop_jobs_on_signals
  run_job_process "$@" <&0 &
  wait_all "$!"
}

main() {
  local name tasks=()
  while [ "$#" -gt 0 ]; do
    case "$1" in
      -h | --help)
        usage
        return 0
        ;;
      --list)
        list_tasks
        return 0
        ;;
      --force) FORCE=1 ;;
      --job)
        shift
        WORK_DIR="${1-}"
        if [ ! -d "$WORK_DIR" ]; then
          echo "ci.sh: --job needs the directory of the calling ci.sh" >&2
          return 2
        fi
        ;;
      --done)
        shift
        case "${1-}" in
          build-client-ts | build-client-ts-package | build-sdk-ts-package | build-docs)
            BUILT="$BUILT$1 "
            ;;
          *)
            echo "ci.sh: --done needs a build task, not '${1-}'" >&2
            return 2
            ;;
        esac
        ;;
      check-affected)
        tasks+=("$1")
        shift
        CHECK_FAST_ARGS=("$@")
        break
        ;;
      *) tasks+=("$1") ;;
    esac
    shift
  done
  if [ "${#tasks[@]}" -eq 0 ]; then
    usage >&2
    return 2
  fi
  # Refuse a misspelled name before running anything.
  for name in "${tasks[@]}"; do
    if ! is_task "$name"; then
      echo "ci.sh: unknown task '$name'; run scripts/ci.sh --list" >&2
      return 2
    fi
  done
  if [ -z "$WORK_DIR" ]; then
    # Bash before 4.4 treats an empty array as unset.
    supervise "${tasks[@]}" ${CHECK_FAST_ARGS[@]+"${CHECK_FAST_ARGS[@]}"}
    return
  fi
  stop_jobs_on_signals
  for name in "${tasks[@]}"; do
    run_task "$name"
  done
}

main "$@"
