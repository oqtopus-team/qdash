#!/usr/bin/env bash
# First of all, stop any tracing inherited through SHELLOPTS or bash -x: it would print .env values.
{ set +xv; } 2>/dev/null
# Report what an existing QDash Docker deployment must change before it runs this release.
#
# Inspects the env files, the host data directories, config/ and the override directory, and
# compose.override.yaml. Each finding carries the release that introduced the requirement, so one
# run covers an upgrade across several releases; a new release appends its checks to the sections
# at the end.
#
# Read-only unless --fix is given, which rewrites nothing but the env file, after a backup.
# Self-contained: it needs only bash and POSIX tools (no python3, uv, or Docker) and keeps to the
# bash 3.2 that macOS ships. It never prints the value of a variable, only its name: .env holds
# credentials, and a value may be in the wrong place.
set -euo pipefail
# Bytes, so that a byte order mark or a non-UTF-8 line in .env cannot upset pattern matching.
export LC_ALL=C

usage() {
  cat <<'USAGE'
Usage: check-upgrade.sh [--env-file PATH] [--fix [--dry-run]]

Check a QDash Docker deployment before an upgrade, without changing anything unless --fix is
given. Run it from the Docker Compose project directory (the repository root), where the data
directories live.

Options:
  --env-file PATH  Env file to inspect, instead of those Docker Compose selects: the files
                   COMPOSE_ENV_FILES lists, or .env unless COMPOSE_DISABLE_ENV_FILE is true.
  --fix            First rename the variables of the env file that have a new name and remove
                   those QDash no longer reads, then run the check. When the current directory
                   has a .env.example, also append the variables the env file lacks, always
                   commented out, so none takes effect until you uncomment it. The original is
                   kept as .env.bak, or .env.bak.TIMESTAMP when that exists. Directories, Slack
                   credentials, and every other finding are left to you.
  --dry-run        With --fix: print the planned changes and exit without changing anything.
  -h, --help       Show this help.

--fix leaves a variable alone when the shell sets it, when its new name is set too, or when
another setting or a Compose override still uses it. It refuses to rewrite an env file that is one
of several, disabled, a symlink, not writable, or written in a syntax it cannot edit safely.

In a checkout, mise run check-upgrade runs this script from the repository root; put the options
after --, as in mise run check-upgrade -- --fix --dry-run.

Findings:
  [ERROR]  Fix it before you deploy.
  [WARN]   It does not stop the deployment, but needs attention or cleanup.
The second tag is the QDash release that introduced the requirement, or [general] for a
prerequisite of every release, such as a readable env file and MONGO_VERSION. A variable set in
the shell wins over the env files, as in Docker Compose. Values are never printed.

Exit status: 0 without an [ERROR] finding, 1 with one, on an invalid option, or when --fix refuses
or fails. --fix --dry-run does not run the check, and exits 0 unless --fix would refuse.
USAGE
}

die_usage() {
  printf 'check-upgrade.sh: %s\n' "$1" >&2
  usage >&2
  exit 1
}

env_file=""
fix=0
dry_run=0
while [ $# -gt 0 ]; do
  case "$1" in
  --fix) fix=1 ;;
  --dry-run) dry_run=1 ;;
  --env-file)
    [ $# -ge 2 ] && [ -n "$2" ] || die_usage "--env-file needs a path"
    env_file="$2"
    shift
    ;;
  --env-file=*)
    env_file="${1#--env-file=}"
    [ -n "$env_file" ] || die_usage "--env-file needs a path"
    ;;
  -h | --help)
    usage
    exit 0
    ;;
  *) die_usage "unknown argument: $1" ;;
  esac
  shift
done
[ "$dry_run" = 0 ] || [ "$fix" = 1 ] || die_usage "--dry-run needs --fix: without it, nothing is changed anyway"

abs_dir="$(pwd -P)"
nl=$'\n'

# Findings: error|warn RELEASE PROBLEM REMEDY.
error_count=0
warn_count=0
error_text=""
warn_text=""
error() {
  error_count=$((error_count + 1))
  error_text="${error_text}[ERROR] [$1] $2${nl}        Fix: $3${nl}"
}
warn() {
  warn_count=$((warn_count + 1))
  warn_text="${warn_text}[WARN] [$1] $2${nl}       Fix: $3${nl}"
}

finish() {
  printf '%s%s' "$error_text" "$warn_text"
  if [ "$error_count" -eq 0 ]; then
    printf 'Summary: 0 error(s), %d warning(s) — ready to deploy.\n' "$warn_count"
    exit 0
  fi
  printf 'Summary: %d error(s), %d warning(s).\n' "$error_count" "$warn_count"
  exit 1
}

# The assignments of the env files, in parallel arrays: bash 3.2 has no associative arrays.
env_count=0
env_names=()
env_values=()
env_files=()
env_lines=()
env_literal=() # 1 for a single-quoted value, in which Compose expands no $
# Only --fix reads the rest.
env_colon=() # 1 for the NAME: value form
env_more=()  # the further lines of a quoted value that spans lines
env_bom=0
env_commented=" " # the names of the commented-out assignments, each between spaces
env_doubt=0 # the first line where Compose may see another end of a quoted value than this script

# Compose accepts NAME=value and NAME: value, with an optional export.
assignment_re='^[[:space:]]*(export[[:space:]]+)?([A-Za-z_][A-Za-z0-9_.-]*)[[:space:]]*([=:])[[:space:]]*(.*)$'
commented_re='^[[:space:]]*#[[:space:]]*(export[[:space:]]+)?([A-Za-z_][A-Za-z0-9_.-]*)[[:space:]]*[=:]'
double_quoted_re='^"(([^"\\]|\\.)*)"'
single_quoted_re="^'(([^'\\\\]|\\\\.)*)'"
# The end of a quoted value on a later line. A backslash escapes either quote, as in Compose.
double_closing_re='^([^"\\]|\\.)*"'
single_closing_re="^([^'\\\\]|\\\\.)*'"

# check_quote_end LINE QUOTE TEXT REST: set env_doubt when Compose releases may disagree on where the
# QUOTE of TEXT closes, or when the REST after it is more than a comment.
check_quote_end() {
  local clean='^[[:space:]]*(#.*)?$' doubtful=0
  case "$2$3" in
  \"*'\\"'* | \'*"\\'"*) doubtful=1 ;;
  esac
  [[ $4 =~ $clean ]] || doubtful=1
  if [ "$doubtful" = 1 ] && [ "$env_doubt" = 0 ]; then
    env_doubt="$1"
  fi
}

# read_env_file FILE LABEL: append its assignments. Messages name the file by LABEL.
read_env_file() {
  local file="$1" label="$2" line number=0 name="" raw value literal open_quote="" open_line=0 closing_re bom=$'\xef\xbb\xbf'
  while IFS= read -r line || [ -n "$line" ]; do
    number=$((number + 1))
    line="${line%$'\r'}"
    if [ "$number" = 1 ] && [ "${line#"$bom"}" != "$line" ]; then
      line="${line#"$bom"}"
      env_bom=1
    fi
    if [ -n "$open_quote" ]; then
      # Inside a quoted value that spans lines, nothing is an assignment.
      closing_re="$double_closing_re"
      [ "$open_quote" = '"' ] || closing_re="$single_closing_re"
      env_more[env_count - 1]="${env_more[env_count - 1]}$nl$line"
      if [[ $line =~ $closing_re ]]; then
        check_quote_end "$number" "$open_quote" "$line" "${line:${#BASH_REMATCH[0]}}"
        open_quote=""
      else
        check_quote_end "$number" "$open_quote" "$line" ""
      fi
      continue
    fi
    if [[ $line =~ ^[[:space:]]*(#|$) ]]; then
      if [[ $line =~ $commented_re ]]; then
        env_commented="$env_commented${BASH_REMATCH[2]} "
      fi
      continue
    fi
    [[ $line =~ $assignment_re ]] || continue
    name="${BASH_REMATCH[2]}"
    env_colon[env_count]=0
    [ "${BASH_REMATCH[3]}" = "=" ] || env_colon[env_count]=1
    raw="${BASH_REMATCH[4]}"
    literal=0
    case "$raw" in
    \"*)
      if [[ $raw =~ $double_quoted_re ]]; then
        value="${BASH_REMATCH[1]}"
        check_quote_end "$number" \" "$raw" "${raw:${#BASH_REMATCH[0]}}"
      else
        value="${raw#\"}"
        check_quote_end "$number" \" "$raw" ""
        open_quote='"'
        open_line="$number"
      fi
      ;;
    \'*)
      literal=1
      if [[ $raw =~ $single_quoted_re ]]; then
        value="${BASH_REMATCH[1]}"
        check_quote_end "$number" \' "$raw" "${raw:${#BASH_REMATCH[0]}}"
      else
        value="${raw#\'}"
        check_quote_end "$number" \' "$raw" ""
        open_quote="'"
        open_line="$number"
      fi
      ;;
    # Compose reads NAME= # comment as the comment text; an operator means it as unset.
    \#*) value="" ;;
    *)
      # An unquoted value ends at a # that follows whitespace.
      value="${raw%%[[:space:]]#*}"
      value="${value%"${value##*[![:space:]]}"}"
      ;;
    esac
    env_names[env_count]="$name"
    env_values[env_count]="$value"
    env_files[env_count]="$label"
    env_lines[env_count]="$number"
    env_literal[env_count]="$literal"
    env_more[env_count]=""
    env_count=$((env_count + 1))
  done <"$file"
  if [ -n "$open_quote" ]; then
    error general "$label line $open_line: the quoted value of $name never closes, so Docker Compose refuses the file." \
      "Close the quote, then run this check again."
  fi
}

# load_env_file FILE LABEL REMEDY: read FILE, or report why it cannot be read and finish: without it, the other
# checks would judge settings that Compose never sees.
load_env_file() {
  if [ ! -e "$1" ] || [ -d "$1" ]; then
    error general "$2 is not a file; the remaining checks were skipped." "$3"
    finish
  fi
  if [ ! -r "$1" ]; then
    error general "$2 cannot be read; the remaining checks were skipped." "Make it readable by this user."
    finish
  fi
  read_env_file "$1" "$2"
}

# Read the env files Compose would read, as scripts/check_deploy_config.py selects them. Both
# variables count only in the shell. A file of COMPOSE_ENV_FILES is named by its position, since the
# value of a variable is never printed. env_target names the place for a new setting, and
# migrate_note qualifies advice to run migrate-layout.sh, which reads and rewrites only .env.
env_target=".env"
migrate_note=""
load_env() {
  local rest="${COMPOSE_ENV_FILES:-}," file last=".env" count=0
  if [ -n "$env_file" ]; then
    load_env_file "$env_file" "$env_file" "Pass an existing file to --env-file."
    env_target="$env_file"
    last="$env_file"
    count=1
  else
    while [ -n "$rest" ]; do
      file="${rest%%,*}"
      rest="${rest#*,}"
      [ -n "$file" ] || continue
      count=$((count + 1))
      load_env_file "$file" "COMPOSE_ENV_FILES entry $count" \
        "Create it, or remove it from COMPOSE_ENV_FILES, whose names are separated by commas without spaces."
      last="$file"
      # A later file wins, so a new setting belongs in the last one.
      env_target="the last file in COMPOSE_ENV_FILES"
    done
  fi
  if [ "$count" -eq 0 ]; then
    case "${COMPOSE_DISABLE_ENV_FILE:-}" in
    1 | t | T | true | TRUE | True)
      env_target="the shell environment"
      migrate_note=" COMPOSE_DISABLE_ENV_FILE is set, but migrate-layout.sh reads and updates .env: check its plan against the shell environment."
      return 0
      ;;
    "" | 0 | f | F | false | FALSE | False) ;;
    *)
      error general "COMPOSE_DISABLE_ENV_FILE is not a boolean Docker Compose accepts." \
        "Set it to true or false, or unset it."
      ;;
    esac
    load_env_file .env .env \
      "Run this from the Docker Compose project directory, name the file with --env-file, or create it from .env.example."
  elif [ "$count" -gt 1 ] || ! [ "$last" -ef .env ]; then
    migrate_note=" migrate-layout.sh reads and updates only .env: check its plan, and change the paths in the other env files by hand."
  fi
}

# lookup_file NAME: set value, where (for messages), and literal from the last assignment of NAME in
# the env files, and more to the further lines of a value that spans lines. Returns 1 when the value,
# without those lines, is unset or empty.
lookup_file() {
  local index=$env_count
  value=""
  more=""
  where=""
  literal=1
  while [ "$index" -gt 0 ]; do
    index=$((index - 1))
    if [ "${env_names[index]}" = "$1" ]; then
      value="${env_values[index]}"
      more="${env_more[index]}"
      where="${env_files[index]} line ${env_lines[index]}"
      literal="${env_literal[index]}"
      break
    fi
  done
  [ -n "$value" ]
}

# lookup NAME: lookup_file as Compose resolves NAME: the shell comes first, even when empty there.
lookup() {
  local name="$1"
  # Every name looked up is upper case and the script's own variables are lower case, so a
  # variable that is set here came from the shell.
  if [ -n "${!name+set}" ]; then
    value="${!name}"
    more=""
    where="in the shell"
    literal=1
    [ -n "$value" ]
  else
    lookup_file "$name"
  fi
}

# lookup_first NAME...: lookup of the first non-empty variable of a ${A:-${B}} chain, whose name
# is left in found.
lookup_first() {
  for found in "$@"; do
    if lookup "$found"; then
      return 0
    fi
  done
  found=""
  return 1
}

# expand_value NAME: expand $HOME in the looked-up value; for any other reference, which this
# script does not resolve, add a warning and return 1.
expand_value() {
  local home="${HOME:-}"
  [ "$literal" = 0 ] || return 0
  value="${value//\$\{HOME\}/$home}"
  # shellcheck disable=SC2016 # a literal $HOME, as written in the env file
  case "$value" in
  '$HOME' | '$HOME/'*) value="$home${value#\$HOME}" ;;
  esac
  case "$value" in
  *'$'*)
    warn general "$1 ($where) refers to another variable, so its checks were skipped." \
      "Write the value out, then run this check again, or verify it by hand."
    return 1
    ;;
  esac
}

# absolute PATH: PATH resolved against the project directory, through links when it exists.
absolute() {
  local path="$1"
  # shellcheck disable=SC2088 # a literal ~, as written in the env file
  case "$path" in
  '~') path="${HOME:-}" ;;
  '~/'*) path="${HOME:-}/${path#'~/'}" ;;
  esac
  case "$path" in
  /*) ;;
  *) path="$abs_dir/$path" ;;
  esac
  if [ -d "$path" ]; then
    # A directory this user cannot enter keeps its unresolved path.
    (CDPATH='' cd -- "$path" 2>/dev/null && pwd -P) || printf '%s' "$path"
    return 0
  fi
  while [ "${#path}" -gt 1 ] && [ "${path%/}" != "$path" ]; do
    path="${path%/}"
  done
  printf '%s' "${path//\/.\///}"
}

# occupied PATH: whether the directory PATH holds anything besides .gitkeep placeholders and empty
# directories. One that cannot be read counts: it may hold data, as a database directory owned by
# the container's user does.
occupied() {
  local first status=0
  [ -d "$1" ] || return 1
  first="$(find "$1/" -mindepth 1 ! -type d ! -name .gitkeep -print -quit 2>/dev/null)" || status=$?
  [ -n "$first" ] || [ "$status" -ne 0 ]
}

# find_users NAME...: set users_note to the advice to change a Compose file or a setting that uses one
# of the names together with it, or to nothing.
find_users() {
  local name user reference_where
  users_note=""
  for name in "$@"; do
    if compose_mentions "$name"; then
      users_note=" Change $user together with it, as it may use $name."
    elif still_referenced "$name"; then
      users_note=" Change $reference_where together with it, as it refers to $name."
    else
      continue
    fi
    return 0
  done
}

# renamed RELEASE OLD NEW / removed RELEASE NAME REMEDY: warn when the old variable is set.
renamed() {
  lookup "$2" || return 0
  local old_where="$where" users_note
  if lookup "$3"; then
    find_users "$2"
    warn "$1" "$2 ($old_where) is the earlier name of $3, which is set too." \
      "Keep $3 and remove $2.$users_note"
  else
    # A use of the new name sees it unset so far, so the rename changes that too.
    find_users "$2" "$3"
    warn "$1" "$2 ($old_where) is the earlier name of $3." "Rename it to $3.$users_note"
  fi
}
removed() {
  lookup "$2" || return 0
  local old_where="$where" users_note
  find_users "$2"
  warn "$1" "$2 ($old_where) is no longer read." "$3$users_note"
}

# unused RELEASE REASON NAME...: one warning for all the set variables of a group, without those a
# Compose file of the operator still uses.
unused() {
  local release="$1" reason="$2" name names="" notes="" user users_note
  shift 2
  for name in "$@"; do
    if lookup "$name" && ! compose_mentions "$name"; then
      names="${names}${names:+, }$name"
      find_users "$name"
      notes="$notes$users_note"
    fi
  done
  if [ -n "$names" ]; then
    warn "$release" "Docker Compose no longer uses $names: $reason" "Remove them.$notes"
  fi
}

# file_mentions FILE NAME: whether FILE uses NAME outside comments. One that cannot be read may.
file_mentions() {
  local status=0
  [ -e "$1" ] || return 1
  awk -v name="$2" '
    /^[ \t]*#/ { next }
    $0 ~ ("(^|[^A-Za-z0-9_])" name "([^A-Za-z0-9_]|$)") { found = 1; exit }
    END { exit !found }
  ' "$1" 2>/dev/null || status=$?
  [ "$status" -ne 1 ]
}

# compose_mentions NAME: whether a Compose file of the operator uses NAME, such as an override that
# publishes ${MONGO_PORT} again. The files QDash ships do not count: they accept the new names.
# Leaves the file in user.
compose_mentions() {
  local file rest path separator=":" warnings="$warn_count" text="$warn_text"
  for user in compose.override.yaml compose.override.yml; do
    ! file_mentions "$user" "$1" || return 0
  done
  user="a file in COMPOSE_FILE"
  if lookup COMPOSE_PATH_SEPARATOR; then
    separator="$value"
  fi
  lookup COMPOSE_FILE || return 1
  if ! expand_value COMPOSE_FILE; then
    # Files that cannot be named may use anything. check_compose_file gives the warning.
    warn_count="$warnings"
    warn_text="$text"
    return 0
  fi
  rest="$value$separator"
  while [ -n "$rest" ]; do
    file="${rest%%"$separator"*}"
    rest="${rest#*"$separator"}"
    [ -n "$file" ] || continue
    path="$(absolute "$file")"
    case "$path" in
    "$abs_dir/compose.yaml" | "$abs_dir/deploy/compose.yaml" | \
      "$abs_dir/deploy/compose.build.yaml" | "$abs_dir/deploy/compose.qm.yaml" | \
      "$abs_dir/deploy/compose.qibocal-emulator.yaml" | \
      "$abs_dir/deploy/compose.tergite-emulator.yaml" | \
      "$abs_dir/plugins/qdash-laboneq/deploy/compose.yaml" | \
      "$abs_dir/plugins/qdash-qblox/deploy/compose.yaml" | \
      "$abs_dir/plugins/qdash-qibocal-emulator/deploy/compose.yaml" | \
      "$abs_dir/plugins/qdash-qm/deploy/compose.yaml" | \
      "$abs_dir/plugins/qdash-tergite-emulator/deploy/compose.yaml") continue ;;
    esac
    ! file_mentions "$path" "$1" || return 0
  done
  return 1
}

# external_mongo: whether MONGO_HOST may name a MongoDB outside Compose, whose port the API and the
# worker read from MONGO_PORT. The containers get the env file itself, so its MONGO_HOST counts
# even when the shell sets another, as does one that a Compose file of the operator may set.
external_mongo() {
  local user
  if lookup_file MONGO_HOST && [ "$value" != mongo ]; then
    return 0
  fi
  if lookup MONGO_HOST && [ "$value" != mongo ]; then
    return 0
  fi
  compose_mentions MONGO_HOST
}

check_mongo_version() {
  if ! lookup MONGO_VERSION; then
    error general "MONGO_VERSION is not set, and Docker Compose requires it." \
      "Set it in $env_target to the MongoDB release that wrote your data; 9.0.8 is only for a new installation, never for existing data."
  elif [ "$literal" = 0 ] && [[ $value == *'$'* ]]; then
    # Compose refuses to start when the reference is empty, and this script does not resolve it.
    error general "MONGO_VERSION ($where) refers to another variable, so this check cannot tell which release would run." \
      "Write out the MongoDB release that wrote your data, such as MONGO_VERSION=8.0.4."
  fi
}

# --- v1.12 ---

check_default_backend() {
  lookup DEFAULT_BACKEND && expand_value DEFAULT_BACKEND || return 0
  if [ "$value" = "fake" ]; then
    error v1.12 "DEFAULT_BACKEND=fake ($where) is no longer supported: the simulator backend was renamed." \
      "For the simulator, set DEFAULT_BACKEND=qubex_emulator; real hardware uses qubex. Keep ENV unchanged, so Compose keeps its volumes."
  fi
}

# holds_tasks DIR: whether DIR has a task_catalog.json or a backend directory such as qubex/.
holds_tasks() {
  local child name
  [ ! -f "$1/task_catalog.json" ] || return 0
  for child in "$1"/*/; do
    name="${child%/}"
    name="${name##*/}"
    if [ -d "$child" ] && [[ $name =~ ^[A-Za-z][A-Za-z0-9_]*$ ]]; then
      return 0
    fi
  done
  return 1
}

check_tasks_path() {
  local path problem=""
  lookup_first CALIB_TASKS_PATH CALIBTASKS_PATH && expand_value "$found" || return 0
  path="$(absolute "$value")"
  case "$path" in
  "$abs_dir/src/qdash/workflow/calibtasks" | "$abs_dir/src/qdash/workflow/caltasks")
    problem="names the earlier built-in task directory, which would hide the built-in tasks" ;;
  *)
    if [ ! -d "$path" ]; then
      problem="does not name an existing directory"
    elif [ ! -r "$path" ] || [ ! -x "$path" ]; then
      problem="names a directory this user cannot read"
    elif ! holds_tasks "$path"; then
      problem="names a directory with neither a task_catalog.json nor a backend directory"
    fi
    ;;
  esac
  if [ -n "$problem" ]; then
    error v1.12 "$found ($where) $problem." \
      "Remove $found: the built-in tasks ship in plugins. Add custom tasks with CALIB_TASKS_EXTRA_PATHS."
  elif [ "$found" = CALIBTASKS_PATH ]; then
    renamed v1.12 CALIBTASKS_PATH CALIB_TASKS_PATH
  fi
}

# check_backend_yaml DIR LABEL
check_backend_yaml() {
  [ -n "$1" ] && [ -f "$1/app/backend.yaml" ] || return 0
  if [ ! -f "$1/app/plugins.yaml" ]; then
    error v1.12 "$2/app/backend.yaml is no longer loaded, and there is no plugins.yaml beside it." \
      "Rename it to $2/app/plugins.yaml. Keep site changes to its qubex entry in config.d/plugins/qubex.yaml."
  else
    warn v1.12 "$2/app/backend.yaml is ignored: plugins.yaml beside it replaced it." \
      "Carry site changes to its qubex entry over to config.d/plugins/qubex.yaml, then remove it."
  fi
}

# --- v1.13 ---

# Compose roots data/ and config.d/ at ${QDASH_HOME:-.}. home_dir is empty when QDASH_HOME refers
# to a variable this script does not resolve.
home_dir="$abs_dir"
find_home() {
  lookup QDASH_HOME || return 0
  if expand_value QDASH_HOME; then
    home_dir="$(absolute "$value")"
  else
    home_dir=""
  fi
}

# The override directory Compose mounts. While ./config.local still waits for its move to
# ./config.d, its files are the ones to check. The label never shows a configured path.
override_dir=""
override_label="./config.d"
find_override_dir() {
  if lookup_first QDASH_CONFIG_OVERRIDE_DIR QDASH_CONFIG_OVERRIDE_PATH; then
    override_label="\$$found"
    if expand_value "$found"; then
      override_dir="$(absolute "$value")"
    fi
  elif [ "$home_dir" != "$abs_dir" ]; then
    override_label="\$QDASH_HOME/config.d"
    override_dir="${home_dir:+$home_dir/config.d}"
  elif ! occupied config.d && occupied config.local; then
    override_label="./config.local"
    override_dir="config.local"
  else
    override_dir="config.d"
  fi
}

# check_legacy_dir WHAT TARGET VARIABLES LEGACY...: an earlier default directory that still holds
# files while its variables are unset and the new default is absent or empty.
check_legacy_dir() {
  local what="$1" target="$2" variables="$3" variable="${3%% *}" legacy
  shift 3
  [ -n "$home_dir" ] || return 0
  # shellcheck disable=SC2086 # a list of variable names
  ! lookup_first $variables || return 0
  ! occupied "$home_dir/$target" || return 0
  for legacy in "$@"; do
    occupied "$legacy" || continue
    if [ "$home_dir" = "$abs_dir" ]; then
      error v1.13 "./$legacy still holds the $what, but the default is now ./$target, which is absent or empty ($variable is not set)." \
        "Stop the stack and run bash scripts/migrate-layout.sh --dry-run to preview the move, then --execute to make it. To keep the directory instead, set $variable=./$legacy in $env_target.$migrate_note"
    else
      # Not an error: a home elsewhere is a deliberate choice, and this directory may be a leftover.
      warn v1.13 "./$legacy holds the earlier $what, while QDASH_HOME places the default elsewhere, where $target is absent or empty." \
        "If this deployment still needs it, move it to $target under QDASH_HOME, or set $variable=./$legacy in $env_target."
    fi
    return 0
  done
}

# uses_qubex: whether the deployment runs the qubex backend: DEFAULT_BACKEND, else default_backend
# of plugins.yaml, where the override directory wins, else qubex, the shipped default.
uses_qubex() {
  local file backend
  if lookup DEFAULT_BACKEND; then
    [ "$value" = qubex ]
    return
  fi
  for file in "${override_dir:+$override_dir/app/plugins.yaml}" config/app/plugins.yaml; do
    [ -n "$file" ] && [ -r "$file" ] || continue
    backend="$(sed -n "s/^default_backend:[[:space:]]*[\"']\{0,1\}\([A-Za-z0-9_-]\{1,\}\).*/\1/p" "$file")"
    if [ -n "$backend" ]; then
      [ "$backend" = qubex ]
      return
    fi
  done
}

# On hardware, an empty Qubex directory starts QDash without the chip configuration.
check_qubex_tree() {
  local legacy tree="" problem fix="Put the qubex-config tree (the chip directories) there, or set QUBEX_CONFIG_PATH to where it is."
  uses_qubex || return 0
  for legacy in config/qubex-config qubex-config; do
    if occupied "$legacy"; then
      tree="$legacy"
      break
    fi
  done
  if lookup_first QUBEX_CONFIG_PATH CONFIG_PATH; then
    # expand_value warns about a reference it cannot resolve.
    expand_value "$found" || return 0
    ! occupied "$(absolute "$value")" || return 0
    problem="$found ($where) names a directory that is absent or empty"
    if [ -n "$tree" ]; then
      fix="The tree is still in ./$tree: set QUBEX_CONFIG_PATH=./$tree to keep it there, or run bash scripts/migrate-layout.sh --dry-run to preview its move to ./data/plugins/qubex, then --execute to make it.$migrate_note"
    fi
  else
    # check_legacy_dir already reported a tree that has not moved.
    [ -n "$home_dir" ] && [ -z "$tree" ] || return 0
    ! occupied "$home_dir/data/plugins/qubex" || return 0
    problem="./data/plugins/qubex"
    [ "$home_dir" = "$abs_dir" ] || problem="\$QDASH_HOME/data/plugins/qubex"
    problem="$problem, the default of QUBEX_CONFIG_PATH, is absent or empty"
  fi
  warn v1.13 "$problem, so the qubex backend would start without its chip configuration." "$fix"
}

check_qubex_config_path() {
  lookup CONFIG_PATH || return 0
  local old_where="$where" users_note
  if lookup QUBEX_CONFIG_PATH; then
    find_users CONFIG_PATH
    warn v1.13 "CONFIG_PATH ($old_where) is the earlier name of QUBEX_CONFIG_PATH, which is set too and wins." \
      "Keep QUBEX_CONFIG_PATH and remove CONFIG_PATH.$users_note"
  else
    find_users CONFIG_PATH QUBEX_CONFIG_PATH
    warn v1.13 "CONFIG_PATH ($old_where) is the earlier name of QUBEX_CONFIG_PATH, the Qubex configuration tree (chip directories)." \
      "Rename it and keep its path.$users_note For ./config/qubex-config, you can instead move the tree to ./data/plugins/qubex: bash scripts/migrate-layout.sh --dry-run previews the move, and --execute makes it and updates .env.$migrate_note"
  fi
}

# Edits to the tracked files of config/ can stop git pull, and belong in the override directory.
check_config_edits() {
  local file files root names=""
  command -v git >/dev/null 2>&1 || return 0
  # A git hook exports the repository it runs for; this check is about the current directory.
  root="$(env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE git rev-parse --show-toplevel 2>/dev/null)" || return 0
  [ "$root" -ef . ] || return 0
  # No optional locks: git must not refresh the index either.
  files="$(env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE git --no-optional-locks diff --no-ext-diff \
    --name-only --diff-filter=M HEAD -- config/app config/agent config/domain 2>/dev/null)" || return 0
  while IFS= read -r file; do
    [ -n "$file" ] || continue
    names="${names}${names:+, }$file"
  done <<<"$files"
  if [ -n "$names" ]; then
    warn v1.13 "Tracked configuration files have local edits: $names." \
      "Move the edits to the override directory: Qubex settings of app/workflow.yaml and the qubex entry of app/plugins.yaml to config.d/plugins/qubex.yaml, any other file to the same path under config.d. Then restore the tracked files."
  fi
}

# Compose and a native instance both keep MongoDB in data/mongo/db, so only the files that
# qdash server start writes tell the homes apart.
native_home=0
check_native_home() {
  local marker subject="The project directory is"
  [ -n "$home_dir" ] || return 0
  if lookup QDASH_HOME; then
    subject="QDASH_HOME ($where) names"
  fi
  for marker in data/mongo/qdash-mongod.json config/mongo-credentials.json; do
    [ -e "$home_dir/$marker" ] || continue
    native_home=1
    error v1.13 "$subject the home of a native qdash server start instance: it holds $marker." \
      "Do not share that home with Docker Compose: the native instance runs its own mongod on data/mongo/db with credentials it generated. Set QDASH_HOME to a directory of its own."
    return 0
  done
}

# out_of_reach PATH: whether PATH, which is not a directory this user sees, may exist after all: a
# directory on the way to it, through links too, cannot be searched, or the links form a loop.
out_of_reach() {
  local path="$1" target hops=0
  while [ ! -e "$path" ]; do
    if [ -L "$path" ]; then
      hops=$((hops + 1))
      [ "$hops" -le 40 ] || return 0
      target="$(readlink "$path")" || return 0
      case "$target" in
      /*) path="$target" ;;
      *) path="$(dirname "$path")/$target" ;;
      esac
    else
      path="$(dirname "$path")"
    fi
  done
  [ -d "$path" ] && [ ! -x "$path" ]
}

# MongoDB files directly in data/mongo, where development builds before v1.13 kept them.
check_mongo_root() {
  local root="$home_dir/data/mongo" label="./data/mongo" first status=0
  [ -n "$home_dir" ] && [ "$native_home" = 0 ] || return 0
  ! lookup MONGO_DATA_PATH || return 0
  if [ "$home_dir" != "$abs_dir" ]; then
    label="\$QDASH_HOME/data/mongo"
  fi
  if [ -d "$root" ]; then
    ! occupied "$root/db" || return 0
  else
    out_of_reach "$root" || return 0
  fi
  # As in occupied, a directory that cannot be read counts: it may be the database itself. db is
  # left out because it may be a link to an empty directory.
  first="$(CDPATH='' cd -- "$root" 2>/dev/null &&
    find . -mindepth 1 -path ./db -prune -o ! -type d ! -name .gitkeep -print -quit 2>/dev/null)" ||
    status=$?
  if [ -z "$first" ]; then
    [ "$status" -ne 0 ] || return 0
    error v1.13 "$label cannot be inspected by this user, so it may hold MongoDB files outside $label/db, the new default (MONGO_DATA_PATH is not set)." \
      "Make it and the directories above it readable and searchable, or run this check as a user who can read it. Otherwise set MONGO_DATA_PATH in $env_target to the database directory."
    return 0
  fi
  error v1.13 "$label holds files directly, but the MongoDB default is now $label/db, which is absent or empty (MONGO_DATA_PATH is not set)." \
    "Stop the stack and move those files into $label/db. To keep them in place instead, set MONGO_DATA_PATH in $env_target to the path of $label."
}

check_client_url() {
  local reference='\$\{?UI_PORT([^A-Za-z0-9_]|$)'
  lookup CLIENT_URL && [ "$literal" = 0 ] || return 0
  if [[ $value =~ $reference ]]; then
    warn v1.13 "CLIENT_URL ($where) refers to UI_PORT, which QDASH_PORT replaces." \
      "Remove CLIENT_URL when it is only the localhost address, its default, or refer to QDASH_PORT."
  fi
}

# lookup_trimmed NAME: lookup of the whole value, with all its lines, but without the whitespace
# around it, as the API reads it. Sets multiline to 1 when it was written on several lines.
lookup_trimmed() {
  local from_quote=$'["\']*'
  lookup "$1" || [ -n "$more" ] || return 1
  # The further lines still hold the closing quote and what follows it.
  # shellcheck disable=SC2295 # a pattern
  value="$value${more%$from_quote}"
  multiline=0
  [[ $value != *"$nl"* ]] || multiline=1
  value="${value#"${value%%[![:space:]]*}"}"
  value="${value%"${value##*[![:space:]]}"}"
  [ -n "$value" ]
}

# on_one_line NAME: whether the value of lookup_trimmed was on one line; warn when it was not.
on_one_line() {
  [ "$multiline" = 1 ] || return 0
  warn v1.13 "$1 ($where) spans several lines, which can keep Remote MCP through Cloudflare Access off." \
    "Put the whole value on a single line."
  return 1
}

# The API turns Cloudflare Managed OAuth off without a message unless every setting is valid. Keep
# these rules the same as access_config in src/qdash/api/lib/cloudflare_access.py.
check_cloudflare_mcp() {
  local name found="" missing="" web="" mcp="" off="so Remote MCP through Cloudflare Access stays off"
  local issuer_re='^https://[a-z0-9-]+\.cloudflareaccess\.com$' aud_re='^[a-f0-9]{64}$'
  # The API ignores the case of CLIENT_URL.
  local url_re='^[Hh][Tt][Tt][Pp][Ss]://[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+/?$'
  for name in QDASH_CF_ISSUER QDASH_CF_WEB_AUD QDASH_CF_MCP_AUD; do
    if ! lookup_trimmed "$name"; then
      missing="${missing}${missing:+, }$name"
      continue
    fi
    found="${found}${found:+, }$name"
    # Both warn when they fail.
    on_one_line "$name" || continue
    expand_value "$name" || continue
    case "$name" in
    QDASH_CF_ISSUER)
      [[ $value =~ $issuer_re ]] ||
        warn v1.13 "$name ($where) is not a Cloudflare Access team address, $off." \
          "Write it as https://your-team.cloudflareaccess.com, in lower case and without a trailing slash or path."
      continue
      ;;
    QDASH_CF_WEB_AUD) web="$value" ;;
    QDASH_CF_MCP_AUD) mcp="$value" ;;
    esac
    [[ $value =~ $aud_re ]] ||
      warn v1.13 "$name ($where) is not an Application Audience (AUD) tag, $off." \
        "Copy the tag of the Cloudflare Access application: 64 characters, only 0-9 and a-f."
  done
  [ -n "$found" ] || return 0
  if [ -n "$missing" ]; then
    warn v1.13 "$found is set without $missing, $off." \
      "Set QDASH_CF_ISSUER, QDASH_CF_WEB_AUD, and QDASH_CF_MCP_AUD in $env_target, or remove all three."
  fi
  if [ -n "$web" ] && [ "$web" = "$mcp" ]; then
    warn v1.13 "QDASH_CF_WEB_AUD and QDASH_CF_MCP_AUD are the same, $off." \
      "Use two Cloudflare Access applications, one for the web UI and one for MCP, and set the AUD tag of each."
  fi
  if ! lookup_trimmed CLIENT_URL; then
    warn v1.13 "CLIENT_URL is not set, but the QDASH_CF_* settings need it, $off." \
      "Set CLIENT_URL in $env_target to the public address of QDash, such as https://qdash.example.com."
  elif on_one_line CLIENT_URL && expand_value CLIENT_URL && ! [[ $value =~ $url_re ]]; then
    warn v1.13 "CLIENT_URL ($where) is not a public HTTPS address, which the QDASH_CF_* settings need, $off." \
      "Write it as https://qdash.example.com: https, a full host name, and no port or path."
  fi
}

check_compose_file() {
  local separator=":" entry path has_root=0 has_build=0 files
  [ -f deploy/compose.build.yaml ] || return 0
  if lookup COMPOSE_PATH_SEPARATOR; then
    separator="$value"
  fi
  lookup COMPOSE_FILE && expand_value COMPOSE_FILE || return 0
  files="${value//"$separator"/$nl}"
  while IFS= read -r entry; do
    [ -n "$entry" ] || continue
    path="$(absolute "$entry")"
    case "$path" in
    "$abs_dir/compose.yaml") has_root=1 ;;
    "$abs_dir/deploy/compose.build.yaml") has_build=1 ;;
    esac
  done <<<"$files"
  if [ "$has_root" = 1 ] && [ "$has_build" = 0 ]; then
    warn v1.13 "COMPOSE_FILE ($where) lists compose.yaml without deploy/compose.build.yaml, so Docker Compose runs the published images instead of building this checkout." \
      "Add deploy/compose.build.yaml right after compose.yaml."
  fi
}

# scan_override FILE: KIND LINE NAME for each outdated part of a Compose override file. Services
# count only as direct children of services:, since a volume may still use such a name.
scan_override() {
  awk '
    { sub(/\r$/, "") }
    /^[ \t]*#/ { next }
    { sub(/[ \t]#.*$/, "") }
    /^[ \t]*$/ { next }
    {
      match($0, /^ */)
      indent = RLENGTH
      text = $0
      gsub(/["\047,\[\]]/, " ", text)
      key = text
      sub(/^ +/, "", key)
      if (indent == 0) {
        in_services = (key ~ /^services *:/)
        child = 0
      } else if (in_services) {
        if (child == 0) child = indent
        if (indent == child && key ~ /^(ui|deployment-service|calibration-migration|mongo-express|agent-runtime-auth|agent-exec) *:/) {
          sub(/ *:.*$/, "", key)
          print "service", NR, key
        }
      }
      if (match(text, /src\/qdash\/(api|workflow)\/Dockerfile/))
        print "dockerfile", NR, substr(text, RSTART, RLENGTH)
      if (text ~ /(^|[ \/])start_worker\.py( |$)/) print "command", NR, "start_worker.py"
      if (text ~ /(^| )main:app( |$)/) print "command", NR, "main:app"
    }
  ' "$1"
}

check_compose_override() {
  local file kind line name findings
  for file in compose.override.yaml compose.override.yml; do
    [ -f "$file" ] || continue
    if [ ! -r "$file" ]; then
      warn general "$file cannot be read, so it was not checked." "Make it readable, then run this check again."
      continue
    fi
    findings="$(scan_override "$file")"
    while read -r kind line name; do
      case "$kind" in
      service)
        if [ "$name" = agent-exec ]; then
          warn v1.12 "$file line $line overrides the agent-exec service, which was renamed." \
            "Rename it to agent-sandbox, or remove it."
        else
          warn v1.12 "$file line $line overrides the $name service, which was removed." \
            "Remove that service from $file."
        fi
        ;;
      dockerfile)
        warn v1.13 "$file line $line names $name, which was removed." \
          "Build from ./Dockerfile with target: api or target: worker."
        ;;
      command)
        warn v1.13 "$file line $line runs $name, which the images no longer contain." \
          "Remove the command override, or use qdash worker start (worker) or qdash server start --external --no-ui --server gunicorn (API)."
        ;;
      esac
    done <<<"$findings"
  done
}

check_workflow_yaml() {
  if [ -n "$override_dir" ] && [ -f "$override_dir/app/workflow.yaml" ]; then
    warn v1.13 "$override_label/app/workflow.yaml still works, but the Qubex settings (seed_import, params_updater, github) moved to the qubex plugin." \
      "Move them under config: in plugins/qubex.yaml of the override directory (config.d/plugins/qubex.yaml by default), which wins over app/workflow.yaml."
  fi
}

# --- --fix ---

# OLD:NEW for a rename and OLD: for a removal, each of which changes nothing else about the
# deployment. The other SLACK_* names stay manual: under their new names they could start
# notifications that an earlier setting kept silent. OLLAMA_* and VLLM_* need new values.
fixes="QDASH_COPILOT_PROFILE:QDASH_AGENT_PROFILE COPILOT_CONFIG_PATH:AGENT_CONFIG_PATH
  NEXT_PUBLIC_DEFAULT_THEME:DEFAULT_THEME AGENT_EXEC_SOCKET:AGENT_SANDBOX_SOCKET
  AGENT_EXEC_MEMORY_LIMIT:AGENT_SANDBOX_MEMORY_LIMIT AGENT_EXEC_CPU_LIMIT:AGENT_SANDBOX_CPU_LIMIT
  UI_PORT:QDASH_PORT CONFIG_PATH:QUBEX_CONFIG_PATH
  QDASH_CONFIG_OVERRIDE_PATH:QDASH_CONFIG_OVERRIDE_DIR
  MONGO_PORT: MONGO_EXPRESS_PORT: POSTGRES_PORT: PREFECT_PORT: DEPLOYMENT_SERVICE_PORT:
  NEXT_PUBLIC_API_URL: NEXT_PUBLIC_PREFECT_URL: NEXT_PUBLIC_COPILOT_ENABLED: INTERNAL_API_URL:
  NEXT_ALLOWED_DEV_ORIGINS: SLACK_APP_TOKEN: SLACK_FORUM_CHANNEL_ID: SLACK_FORUM_NOTIFICATION:
  SLACK_AGENT_NOTIFICATION:"

# The other names QDash no longer reads, which the operator migrates by hand, besides every OLLAMA_*
# and VLLM_* name.
manual_names="CALTASKS_PATH CALIBTASKS_PATH
  SLACK_BOT_TOKEN SLACK_CHANNEL_ID SLACK_AGENT_CHANNEL_ID SLACK_WEBHOOK_URL"

fix_target=""  # the env file to rewrite, as a path that no command takes for an option
fix_label=""   # its name in messages, which is not the path when COMPOSE_ENV_FILES gave it
fix_planned="" # the chosen entries of fixes, each between spaces
fix_actions=""
fix_notes=""
fix_content=""
fix_templates="" # the commented lines to append from .env.example
fix_template_actions=""
fix_tmp=""
fix_backup=""
add_fix_note() { fix_notes="${fix_notes}  - $1${nl}"; }

refuse_fix() {
  printf 'check-upgrade.sh: --fix changed nothing: %s\n' "$1" >&2
  exit 1
}

# An interrupted or failed rewrite leaves neither a partial file nor a needless backup.
# shellcheck disable=SC2329 # invoked by the trap in apply_fixes
cleanup_fix() {
  [ -z "$fix_tmp" ] || rm -f "$fix_tmp"
  [ -z "$fix_backup" ] || rm -f "$fix_backup"
}

select_fix_target() {
  local rest="${COMPOSE_ENV_FILES:-}," file count=0
  fix_target=".env"
  fix_label=".env"
  if [ -n "$env_file" ]; then
    fix_target="$env_file"
    fix_label="$env_file"
  else
    while [ -n "$rest" ]; do
      file="${rest%%,*}"
      rest="${rest#*,}"
      [ -n "$file" ] || continue
      count=$((count + 1))
      fix_target="$file"
      fix_label="COMPOSE_ENV_FILES entry 1"
    done
    [ "$count" -le 1 ] ||
      refuse_fix "COMPOSE_ENV_FILES names several files. Name the one to rewrite with --env-file."
    case "${COMPOSE_DISABLE_ENV_FILE:-}" in
    "" | 0 | f | F | false | FALSE | False) ;;
    *) refuse_fix "COMPOSE_DISABLE_ENV_FILE is set, so Docker Compose may not read the env file. Name the file to rewrite with --env-file." ;;
    esac
  fi
  case "$fix_target" in
  /*) ;;
  *) fix_target="./$fix_target" ;;
  esac
}

# planned NAME: whether a fix of NAME is planned; leaves its new name, empty for a removal, in new.
planned() {
  new=""
  case "$fix_planned" in
  *" $1:"*)
    new="${fix_planned#*" $1:"}"
    new="${new%% *}"
    ;;
  *) return 1 ;;
  esac
}

# refers TEXT NAME: whether TEXT holds $NAME or ${NAME...}.
refers() {
  local reference='\$\{?'"$2"'([^A-Za-z0-9_]|$)'
  [[ $1 =~ $reference ]]
}

# follow_port TEXT: TEXT with its references to UI_PORT turned to QDASH_PORT, in followed. One after
# a backslash or another $ stays, as it may be literal text.
follow_port() {
  local reference='^(.*[^$\\])?(\$\{?)UI_PORT([^A-Za-z0-9_].*)?$'
  followed="$1"
  while [[ $followed =~ $reference ]]; do
    followed="${BASH_REMATCH[1]}${BASH_REMATCH[2]}QDASH_PORT${BASH_REMATCH[3]}"
  done
}

# still_referenced NAME: whether a setting that stays in the env files refers to NAME, apart from a
# CLIENT_URL that would follow the new name of UI_PORT. Leaves its place in reference_where.
still_referenced() {
  local index=0 name text new
  while [ "$index" -lt "$env_count" ]; do
    name="${env_names[index]}"
    if [ "${env_literal[index]}" = 0 ] && { ! planned "$name" || [ -n "$new" ]; }; then
      text="${env_values[index]}${env_more[index]}"
      if [ "$1" = UI_PORT ] && [ "$name" = CLIENT_URL ]; then
        follow_port "$text"
        text="$followed"
      fi
      if refers "$text" "$1"; then
        reference_where="${env_files[index]} line ${env_lines[index]}"
        return 0
      fi
    fi
    index=$((index + 1))
  done
  return 1
}

# in_env_file NAME: whether the env file assigns NAME, even an empty value.
in_env_file() {
  local index=0
  while [ "$index" -lt "$env_count" ]; do
    [ "${env_names[index]}" != "$1" ] || return 0
    index=$((index + 1))
  done
  return 1
}

# Choose the fixes: of the variables the check warns about, those no one else depends on.
choose_fixes() {
  local entry old new user reference_where changed=1
  fix_planned=" "
  for entry in $fixes; do
    old="${entry%%:*}"
    new="${entry#*:}"
    lookup "$old" || continue
    if [ -n "${!old+set}" ]; then
      add_fix_note "$old comes from the shell environment. Change it where it is exported."
    elif [ -n "$new" ] && { [ -n "${!new+set}" ] || in_env_file "$new"; }; then
      add_fix_note "$old was not renamed: $new is already set. Keep the one you need."
    elif compose_mentions "$old"; then
      add_fix_note "$old was kept: $user may use it. Change both by hand."
    elif [ -n "$new" ] && compose_mentions "$new"; then
      # The file has seen $new unset so far, and may have a default of its own for that.
      add_fix_note "$old was not renamed: $user may use $new, which the rename would set. Change both by hand."
    elif [ "$old" = MONGO_PORT ] && external_mongo; then
      add_fix_note "MONGO_PORT was kept: MONGO_HOST may name another MongoDB server, whose port it is."
    else
      fix_planned="$fix_planned$entry "
    fi
  done
  # A setting that stays because of a reference may itself hold one.
  while [ "$changed" = 1 ]; do
    changed=0
    for entry in $fix_planned; do
      old="${entry%%:*}"
      new="${entry#*:}"
      if still_referenced "$old"; then
        add_fix_note "$old was kept: $reference_where refers to it. Change both by hand."
      elif [ -n "$new" ] && still_referenced "$new"; then
        add_fix_note "$old was not renamed: $reference_where refers to $new, which the rename would set. Change both by hand."
      else
        continue
      fi
      fix_planned="${fix_planned/ $entry / }"
      changed=1
    done
  done
}

# choose_templates: the variables of ./.env.example that the env file neither sets nor mentions in a
# comment. Each is appended commented out, so that --fix never turns a setting on. A value that spans
# lines is skipped, commented out or not: none of its lines may pass for a name, which is printed.
choose_templates() {
  local line number=0 text name raw prose quote quoted_re open_quote="" open_line=0 seen=" " bom=$'\xef\xbb\xbf'
  local template_re='^[[:space:]]*(#[[:space:]]*)?((export[[:space:]]+)?([A-Za-z_][A-Za-z0-9_.-]*)[[:space:]]*([=:])[[:space:]]*(.*))$'
  local env_doubt=0 # check_quote_end sets this one, not that of the env file
  [ ! -L .env.example ] && [ -f .env.example ] && [ -r .env.example ] || return 0
  while IFS= read -r line || [ -n "$line" ]; do
    number=$((number + 1))
    line="${line%$'\r'}"
    [ "$number" != 1 ] || line="${line#"$bom"}"
    if [ -n "$open_quote" ]; then
      quoted_re="$double_closing_re"
      [ "$open_quote" = '"' ] || quoted_re="$single_closing_re"
      [[ $line =~ $quoted_re ]] || continue
      check_quote_end "$number" "$open_quote" "$line" "${line:${#BASH_REMATCH[0]}}"
      [ "$env_doubt" = 0 ] || break
      open_quote=""
      continue
    fi
    [[ $line =~ $template_re ]] || continue
    text="${BASH_REMATCH[2]}"
    name="${BASH_REMATCH[4]}"
    raw="${BASH_REMATCH[6]}"
    # A comment such as "Note: ..." is prose, not a template.
    prose=0
    [ -z "${BASH_REMATCH[1]}" ] || [ "${BASH_REMATCH[5]}" = "=" ] || prose=1
    quote=""
    case "$raw" in
    \"*) quote='"' quoted_re="$double_quoted_re" ;;
    \'*) quote="'" quoted_re="$single_quoted_re" ;;
    esac
    if [ -n "$quote" ] && ! [[ $raw =~ $quoted_re ]]; then
      open_quote="$quote"
      open_line="$number"
      continue
    fi
    [ "$prose" = 0 ] || continue
    if [ -n "$quote" ]; then
      open_line="$number"
      check_quote_end "$number" "$quote" "$raw" "${raw:${#BASH_REMATCH[0]}}"
      [ "$env_doubt" = 0 ] || break
    fi
    case "$seen$env_commented" in
    *" $name "*) continue ;;
    esac
    # An outdated example may still hold a name that QDash no longer reads.
    case "$name" in
    OLLAMA_* | VLLM_*) continue ;;
    esac
    case " $fixes $manual_names " in
    *[[:space:]]"$name"[:[:space:]]*) continue ;;
    esac
    # The new name of a variable that this run renames.
    case "$fix_planned" in
    *":$name "*) continue ;;
    esac
    ! in_env_file "$name" || continue
    seen="$seen$name "
    fix_templates="$fix_templates# $text$nl"
    fix_template_actions="$fix_template_actions  append commented template for $name from .env.example$nl"
  done <.env.example
  if [ -n "$open_quote" ] || [ "$env_doubt" != 0 ]; then
    add_fix_note "The variables of .env.example from line $open_line on were not compared: the end of the quoted value there is unclear."
  fi
}

# append_templates: add the chosen templates to the end of fix_content.
append_templates() {
  [ -n "$fix_templates" ] || return 0
  case "$fix_content" in
  "" | *"$nl$nl") ;;
  *"$nl") fix_content="$fix_content$nl" ;;
  *) fix_content="$fix_content$nl$nl" ;;
  esac
  fix_content="$fix_content# Added from .env.example by check-upgrade.sh --fix$nl$fix_templates"
  fix_actions="$fix_actions$fix_template_actions"
}

# write_fixes: the new text of the env file in fix_content, and what changes in fix_actions.
write_fixes() {
  local line end number=0 index=0 name new text original="" part head tail
  local name_re='^([[:space:]]*(export[[:space:]]+)?)([A-Za-z_][A-Za-z0-9_.-]*)(.*)$'
  local value_re='^([^=]*=[[:space:]]*)(.*)$'
  while :; do
    end="$nl"
    # A last line without a newline stays without one.
    IFS= read -r line || { [ -n "$line" ] || break; end=""; }
    number=$((number + 1))
    original="$original$line$end"
    if [ "$index" -ge "$env_count" ] || [ "${env_lines[index]}" != "$number" ]; then
      fix_content="$fix_content$line$end"
      continue
    fi
    name="${env_names[index]}"
    text="$line"
    if planned "$name"; then
      if [ -n "$new" ]; then
        [[ $line =~ $name_re ]]
        text="${BASH_REMATCH[1]}$new${BASH_REMATCH[4]}"
        fix_actions="$fix_actions  line $number: rename $name to $new$nl"
      else
        text=""
        end=""
        fix_actions="$fix_actions  line $number: remove $name, which is no longer read$nl"
        case "$name" in
        SLACK_FORUM_* | SLACK_AGENT_NOTIFICATION)
          fix_actions="${fix_actions%"$nl"} (QDASH_SLACK_EVENTS selects the events to post)$nl" ;;
        esac
      fi
    elif [ "$name" = CLIENT_URL ] && [ "${env_literal[index]}" = 0 ] && planned UI_PORT &&
      refers "${env_values[index]}${env_more[index]}" UI_PORT; then
      # Only the value: a comment after it stays as it is.
      if [[ $line =~ $value_re ]]; then
        head="${BASH_REMATCH[1]}"
        tail="${BASH_REMATCH[2]}"
        if [[ $tail =~ $double_quoted_re ]]; then
          part="${BASH_REMATCH[0]}"
        else
          part="${tail%%[[:space:]]#*}"
        fi
        follow_port "$part"
        text="$head$followed${tail:${#part}}"
      fi
      fix_actions="$fix_actions  line $number: refer to QDASH_PORT instead of UI_PORT in CLIENT_URL$nl"
    else
      fix_content="$fix_content$line$end"
      index=$((index + 1))
      continue
    fi
    [ "${env_colon[index]}" = 0 ] ||
      refuse_fix "$fix_label line $number writes $name in the NAME: value form. Write it as NAME=value, then run again."
    [ -z "${env_more[index]}" ] ||
      refuse_fix "$fix_label line $number gives $name a quoted value that spans lines. Put it on one line, then run again."
    fix_content="$fix_content$text$end"
    index=$((index + 1))
  done <"$fix_target"
  # Bash cannot hold every byte, such as the NULs of a UTF-16 file.
  printf '%s' "$original" | cmp -s - "$fix_target" ||
    refuse_fix "$fix_label is not plain text. Save it as UTF-8, then run again."
}

check_fix_safety() {
  [ "$error_count" = 0 ] ||
    refuse_fix "$fix_label has a quoted value that never closes. Close it, then run again."
  [ "$env_bom" = 0 ] ||
    refuse_fix "$fix_label starts with a UTF-8 byte order mark. Save it without one, then run again."
  [ "$env_doubt" = 0 ] ||
    refuse_fix "$fix_label line $env_doubt has a quoted value whose end is ambiguous. Simplify its quotes and backslashes, or make the changes by hand."
  [ ! -L "$fix_target" ] ||
    refuse_fix "$fix_label is a symlink. Name the file it points to with --env-file."
  [ -f "$fix_target" ] && [ -w "$fix_target" ] ||
    refuse_fix "$fix_label is not a writable regular file."
  [ -w "${fix_target%/*}/" ] && [ -x "${fix_target%/*}/" ] ||
    refuse_fix "the directory of $fix_label is not writable, so the file cannot be backed up and replaced."
}

# note_path OLD NEW WHAT TARGET LEGACY...: after a rename, say that the directory did not move.
note_path() {
  local old="$1" name="$2" what="$3" target="$4" path="" legacy new
  shift 4
  planned "$old" && lookup "$old" || return 0
  if expand_value "$old"; then
    path="$(absolute "$value")"
  fi
  if [ "$path" = "$(absolute "$target")" ] ||
    { [ -n "$home_dir" ] && [ "$path" = "$(absolute "$home_dir/$target")" ]; }; then
    return 0
  fi
  for legacy in "$@"; do
    if [ "$path" = "$(absolute "$legacy")" ]; then
      add_fix_note "$name keeps the earlier default path of the $what; --fix moves no files. To move it to the recommended ./$target, stop the stack and run bash scripts/migrate-layout.sh --dry-run to preview the move, then --execute to make it.$migrate_note"
      return 0
    fi
  done
  add_fix_note "$name keeps your existing custom path of the $what; --fix moves no files. The recommended default is ./$target, if you want to relocate it later."
}

apply_fixes() {
  local suffix=".bak" backup
  if [ -e "$fix_target$suffix" ] || [ -L "$fix_target$suffix" ]; then
    suffix=".bak.$(date +%Y%m%d%H%M%S)"
    while [ -e "$fix_target$suffix" ] || [ -L "$fix_target$suffix" ]; do
      suffix="$suffix.$$"
    done
  fi
  trap cleanup_fix EXIT
  # The messages of these commands would name a file of COMPOSE_ENV_FILES.
  fix_backup="$fix_target$suffix"
  cp -p "$fix_target" "$fix_backup" 2>/dev/null || refuse_fix "the backup of $fix_label could not be written."
  # Beside the target, so that the final rename is atomic, under a name .gitignore covers. Copying
  # first gives it the mode of the target.
  if ! { fix_tmp="$(mktemp "${fix_target%/*}/.env.bak.tmp.XXXXXX" 2>/dev/null)" &&
    cp -p "$fix_target" "$fix_tmp" 2>/dev/null &&
    printf '%s' "$fix_content" 2>/dev/null >"$fix_tmp"; }; then
    refuse_fix "the new $fix_label could not be written."
  fi
  # From here on the backup may be the only copy of the original.
  backup="$fix_backup"
  fix_backup=""
  if ! mv -f "$fix_tmp" "$fix_target" 2>/dev/null; then
    fix_backup="$backup"
    refuse_fix "$fix_label could not be replaced."
  fi
  fix_tmp=""
  if [ "$fix_label" = "COMPOSE_ENV_FILES entry 1" ]; then
    printf 'Fixed %s (backup: the same path with %s appended):\n%s' "$fix_label" "$suffix" "$fix_actions"
  else
    printf 'Fixed %s (backup: %s):\n%s' "$fix_label" "$fix_label$suffix" "$fix_actions"
  fi
}

fix_env() {
  select_fix_target
  # It reports a file that is missing or cannot be read, and exits.
  load_env
  choose_fixes
  choose_templates
  if [ "$fix_planned" != " " ] || [ -n "$fix_templates" ]; then
    check_fix_safety
    write_fixes
    append_templates
    find_home
    note_path CONFIG_PATH QUBEX_CONFIG_PATH "Qubex configuration tree" data/plugins/qubex \
      config/qubex-config qubex-config
    note_path QDASH_CONFIG_OVERRIDE_PATH QDASH_CONFIG_OVERRIDE_DIR "configuration overrides" \
      config.d config.local
  fi
  if [ -z "$fix_actions" ]; then
    printf 'No automatic fix applies to %s; it was not changed.\n' "$fix_label"
  elif [ "$dry_run" = 1 ]; then
    printf 'Planned fixes for %s (dry run, nothing was changed):\n%s' "$fix_label" "$fix_actions"
  else
    apply_fixes
  fi
  [ -z "$fix_notes" ] || printf 'Notes:\n%s' "$fix_notes"
  if [ "$dry_run" = 1 ]; then
    [ -z "$fix_actions" ] || printf 'Run again without --dry-run to apply the fixes.\n'
    exit 0
  fi
  printf '\nRemaining findings:\n'
  # The check starts over from the file as it is now.
  fix_planned=""
  env_count=0
  error_count=0
  warn_count=0
  error_text=""
  warn_text=""
}

[ "$fix" = 0 ] || fix_env

load_env
find_home
find_override_dir

check_mongo_version

removed v1.5 CALTASKS_PATH "Remove it. Add custom tasks with CALIB_TASKS_EXTRA_PATHS."

for name in OLLAMA_BASE_URL OLLAMA_API_KEY VLLM_BASE_URL VLLM_API_KEY; do
  removed v1.10 "$name" \
    "Configure the endpoint with the OPENAI_COMPATIBLE_BASE_URL_* and OPENAI_COMPATIBLE_API_KEY_* pairs (base URLs include /v1), then remove it."
done
unused_ports=""
if lookup MONGO_PORT && ! external_mongo; then
  unused_ports=MONGO_PORT
fi
# shellcheck disable=SC2086 # a variable name or nothing
unused v1.10 "these services publish no host port. Use /api and /prefect on the QDash port." \
  $unused_ports MONGO_EXPRESS_PORT POSTGRES_PORT PREFECT_PORT DEPLOYMENT_SERVICE_PORT
# compose.yaml of v1.10.0 fixed the first one to /api and dropped the others.
unused v1.10 "the browser reaches the API and Prefect through Caddy, on the QDash port." \
  NEXT_PUBLIC_API_URL NEXT_PUBLIC_PREFECT_URL NEXT_PUBLIC_COPILOT_ENABLED INTERNAL_API_URL

for pair in QDASH_COPILOT_PROFILE:QDASH_AGENT_PROFILE COPILOT_CONFIG_PATH:AGENT_CONFIG_PATH; do
  renamed v1.11 "${pair%%:*}" "${pair#*:}"
done

check_default_backend
check_tasks_path
check_backend_yaml config ./config
check_backend_yaml "$override_dir" "$override_label"
for name in SLACK_BOT_TOKEN SLACK_CHANNEL_ID SLACK_AGENT_CHANNEL_ID SLACK_WEBHOOK_URL; do
  removed v1.12 "$name" "Rename it to QDASH_$name, or remove it to keep Slack silent."
done
removed v1.12 SLACK_FORUM_CHANNEL_ID \
  "Remove it: Forum events post to QDASH_SLACK_CHANNEL_ID; select events with QDASH_SLACK_EVENTS."
for name in SLACK_FORUM_NOTIFICATION SLACK_AGENT_NOTIFICATION; do
  removed v1.12 "$name" "Remove it, and list the events to post in QDASH_SLACK_EVENTS."
done
removed v1.12 SLACK_APP_TOKEN "Remove it: the qdash-slack plugin needs no app token."
renamed v1.12 NEXT_PUBLIC_DEFAULT_THEME DEFAULT_THEME
for name in SOCKET MEMORY_LIMIT CPU_LIMIT; do
  renamed v1.12 "AGENT_EXEC_$name" "AGENT_SANDBOX_$name"
done
removed v1.12 NEXT_ALLOWED_DEV_ORIGINS "Remove it: the UI no longer runs on Next.js."

check_native_home
check_mongo_root
check_legacy_dir "MongoDB data" data/mongo/db MONGO_DATA_PATH mongo_data/data/db mongo_data
check_legacy_dir "PostgreSQL data" data/postgres POSTGRES_DATA_PATH postgres_data
check_legacy_dir "calibration data" data/calib CALIB_DATA_PATH calib_data
check_legacy_dir "configuration overrides" config.d \
  "QDASH_CONFIG_OVERRIDE_DIR QDASH_CONFIG_OVERRIDE_PATH" config.local
check_legacy_dir "Qubex configuration tree" data/plugins/qubex \
  "QUBEX_CONFIG_PATH CONFIG_PATH" config/qubex-config qubex-config
check_qubex_tree
check_qubex_config_path
renamed v1.13 UI_PORT QDASH_PORT
renamed v1.13 QDASH_CONFIG_OVERRIDE_PATH QDASH_CONFIG_OVERRIDE_DIR
check_client_url
check_cloudflare_mcp
check_compose_file
check_compose_override
check_workflow_yaml
check_config_edits

finish
