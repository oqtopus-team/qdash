#!/usr/bin/env bash
# Move the host directories of a QDash Docker deployment to the data/ layout.
#
# Releases before the data/ layout kept data in ./calib_data, ./mongo_data/data/db,
# ./postgres_data, and the Qubex tree in ./config/qubex-config (repository checkout) or
# ./qubex-config (deploy/ bundle), with site overrides in ./config.local. Compose now defaults
# to ./data/calib, ./data/mongo/db, ./data/postgres, ./data/plugins/qubex, and ./config.d.
# This script moves the old directories there and rewrites the old default paths in .env.
#
# Every check runs before the first change: a refusal leaves every directory and .env as they
# were. Self-contained: it needs only bash and POSIX tools (no python3, uv, or task), so it runs
# in a prebuilt deploy/ directory too, and it keeps to the bash 3.2 that macOS ships.
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: migrate-layout.sh [--dry-run | --execute] [--dir PATH] [--skip-running-check]

Move the host directories of a QDash Docker deployment to the data/ layout:

  ./config.local          -> ./config.d
  ./calib_data            -> ./data/calib
  ./mongo_data/data/db    -> ./data/mongo/db
  ./postgres_data         -> ./data/postgres
  ./qubex-config          -> ./data/plugins/qubex
  ./config/qubex-config   -> ./data/plugins/qubex

and rewrite the old default paths in .env (saved first to .env.bak).

Options:
  --dry-run             Print the plan and any refusal without changing anything (the default).
  --execute             Move the directories and rewrite .env.
  --dir PATH            Docker Compose project directory, where .env lives (default: .).
  --skip-running-check  Do not ask Docker whether the stack's containers are running. Use it
                        only after stopping them, on a host without the docker CLI.
  -h, --help            Show this help.

When QDASH_HOME (shell or .env) names another directory, Compose mounts the defaults there, so the
script refuses to move a legacy directory here whose own variable is unset. It never moves a
directory that QDASH_HOME is in or is reached through.

A directory moves only when it holds files and its new location is absent or empty; nothing is
ever overwritten or deleted. The script reads only .env, so it refuses when COMPOSE_ENV_FILES or
COMPOSE_DISABLE_ENV_FILE makes Compose read other settings. It also refuses, before changing
anything, when a legacy path is a symlink or a file, when the shell exports a legacy path, when
.env uses syntax it cannot rewrite safely, when data/mongo holds files outside an empty
data/mongo/db, or when a move would fail. Before --execute, stop the stack with its optional
profiles, such as tunnel: docker compose --profile '*' down.
EOF
}

die_usage() {
  printf 'migrate-layout.sh: %s\n' "$1" >&2
  usage >&2
  exit 2
}

mode=""
project_dir="."
skip_running_check=0

while [ $# -gt 0 ]; do
  case "$1" in
  --dry-run | --execute)
    new_mode="${1#--}"
    if [ -n "$mode" ] && [ "$mode" != "$new_mode" ]; then
      die_usage "--dry-run and --execute cannot be combined"
    fi
    mode="$new_mode"
    ;;
  --dir)
    [ $# -ge 2 ] || die_usage "--dir needs a path"
    project_dir="$2"
    shift
    ;;
  --dir=*) project_dir="${1#--dir=}" ;;
  --skip-running-check) skip_running_check=1 ;;
  -h | --help)
    usage
    exit 0
    ;;
  *) die_usage "unknown argument: $1" ;;
  esac
  shift
done
[ -n "$mode" ] || mode="dry-run"

start_dir="$(pwd -P)"
if [ ! -d "$project_dir" ]; then
  printf 'migrate-layout.sh: %s is not a directory\n' "$project_dir" >&2
  exit 2
fi
cd "$project_dir"
abs_dir="$(pwd -P)"
env_file=".env"
tab="$(printf '\t')"
nl=$'\n'

tmp_file=""
cleanup() {
  if [ -n "$tmp_file" ]; then
    rm -f "$tmp_file"
  fi
}
trap cleanup EXIT

say() { printf '%s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }

# Paths inside the project are kept relative to it without ./.
# disp PATH names PATH for the operator: ./PATH from the project directory, or absolute when
# the script runs from elsewhere (--dir). q PATH quotes that for a command to copy.
disp() {
  if [ "$abs_dir" = "$start_dir" ]; then
    printf './%s' "$1"
  else
    printf '%s/%s' "$abs_dir" "$1"
  fi
}
q() { printf '%q' "$(disp "$1")"; }

errors=""
notes=""
add_error() { errors="${errors}  - $1${nl}"; }
add_note() { notes="${notes}  - $1${nl}"; }

# content_state PATH: 0 when the directory PATH holds anything besides .gitkeep placeholders
# and empty directories, 1 when it is absent or empty, 2 when it cannot be read.
content_state() {
  local path="$1" found status=0
  [ -d "$path" ] || return 1
  found="$(find "$path" -mindepth 1 ! -type d ! -name .gitkeep -print -quit 2>/dev/null)" ||
    status=$?
  if [ -n "$found" ]; then
    return 0
  fi
  if [ "$status" -ne 0 ]; then
    return 2
  fi
  return 1
}

state_of() {
  local rc=0
  content_state "$1" || rc=$?
  printf '%s' "$rc"
}

# prefixes REL: each leading part of REL, one per line (a, a/b, a/b/c).
prefixes() {
  local rel="$1" acc="" part
  local IFS=/
  for part in $rel; do
    acc="${acc:+$acc/}$part"
    printf '%s\n' "$acc"
  done
}

# real_chain REL: refuse a symlink or non-directory at REL or any part of it, and an existing
# directory above REL that this user cannot search, under which REL would look absent. Prints
# KIND:PATH (symlink, file, or locked) and returns 1, or returns 0.
real_chain() {
  local rel="$1" part
  while IFS= read -r part; do
    [ -n "$part" ] || continue
    if [ -L "$part" ]; then
      printf 'symlink:%s' "$part"
      return 1
    fi
    if [ -e "$part" ] && [ ! -d "$part" ]; then
      printf 'file:%s' "$part"
      return 1
    fi
    [ -e "$part" ] || return 0
    if [ "$part" != "$rel" ] && [ ! -x "$part" ]; then
      printf 'locked:%s' "$part"
      return 1
    fi
  done <<<"$(prefixes "$rel")"
  return 0
}

# chain_problem KIND:PATH: why real_chain refused PATH, for a message.
chain_problem() {
  case "$1" in
  symlink:*) printf 'is a symlink' ;;
  file:*) printf 'is not a directory' ;;
  locked:*) printf 'cannot be searched by this user (no execute permission), so what lies below it is unknown' ;;
  esac
}

# .env parsing. Compose reads KEY=VALUE with optional export, quotes, and interpolation.
assignment_re='^[[:space:]]*(export[[:space:]]+)?([A-Za-z_][A-Za-z0-9_]*)[[:space:]]*=[[:space:]]*(.*)$'
managed_vars="QDASH_HOME QDASH_CONFIG_OVERRIDE_DIR QDASH_CONFIG_OVERRIDE_PATH CALIB_DATA_PATH MONGO_DATA_PATH POSTGRES_DATA_PATH QUBEX_CONFIG_PATH CONFIG_PATH"
is_managed() {
  case " $managed_vars " in
  *" $1 "*) return 0 ;;
  esac
  return 1
}

# strip_value RAW: the value of a .env right-hand side, without quotes or a trailing comment.
strip_value() {
  local raw="$1"
  case "$raw" in
  \"*)
    raw="${raw#\"}"
    printf '%s' "${raw%%\"*}"
    ;;
  \'*)
    raw="${raw#\'}"
    printf '%s' "${raw%%\'*}"
    ;;
  *)
    # An unquoted value ends at a # that follows whitespace.
    printf '%s' "$raw" | sed -E 's/[[:space:]]+#.*$//; s/[[:space:]]+$//'
    ;;
  esac
}

# interpolates RAW: whether Compose would expand a $ in this right-hand side.
interpolates() {
  case "$1" in
  \'*) return 1 ;;
  *'$'*) return 0 ;;
  esac
  return 1
}

# The .env syntax this script refuses to rewrite: a byte order mark, KEY: VALUE lines for the
# managed variables, and quoted values spanning lines.
# closes_cleanly REST QUOTE ESCAPES: whether REST, the text after an opening QUOTE, closes it on
# this line with only blanks or a comment after it. With ESCAPES=1 a quote right after a
# backslash does not close the value, as Compose reads both quote kinds; with 0 it does.
closes_cleanly() {
  local rest="$1" quote="$2" escapes="$3" i=0 c prev="" tail
  while [ "$i" -lt "${#rest}" ]; do
    c="${rest:i:1}"
    if [ "$c" = "$quote" ] && { [ "$escapes" = 0 ] || [ "$prev" != "\\" ]; }; then
      tail="${rest:i+1}"
      if [[ $tail =~ ^[[:space:]]*(#.*)?$ ]]; then
        return 0
      fi
      return 1
    fi
    prev="$c"
    i=$((i + 1))
  done
  return 1
}

# quote_spans_lines RAW: whether a quoted right-hand side may continue on the next line. A
# single-quoted value must close cleanly whether or not a backslash escapes a quote in it.
quote_spans_lines() {
  local raw="$1" quote
  case "$raw" in
  \"*) quote='"' ;;
  \'*) quote="'" ;;
  *) return 1 ;;
  esac
  closes_cleanly "${raw:1}" "$quote" 1 || return 0
  if [ "$quote" = "'" ]; then
    closes_cleanly "${raw:1}" "$quote" 0 || return 0
  fi
  return 1
}

# The .env syntax this script refuses to rewrite: a byte order mark, KEY: VALUE lines for the
# managed variables, and a quoted value of any variable, in either form, that may span lines.
# Compose reads the lines inside such a value as part of it, which a line-by-line rewrite cannot.
any_assignment_re='^[[:space:]]*(export[[:space:]]+)?([A-Za-z_][A-Za-z0-9_.-]*)[[:space:]]*([=:])[[:space:]]*(.*)$'
check_env_syntax() {
  local line number=0 name separator raw
  [ -f "$env_file" ] || return 0
  if [ "$(head -c 3 "$env_file" | LC_ALL=C od -An -tx1 | tr -d ' \n')" = "efbbbf" ]; then
    add_error "$(disp "$env_file") starts with a UTF-8 byte order mark. Save it without one, then run again."
  fi
  while IFS= read -r line || [ -n "$line" ]; do
    number=$((number + 1))
    [[ $line =~ ^[[:space:]]*(#|$) ]] && continue
    [[ $line =~ $any_assignment_re ]] || continue
    name="${BASH_REMATCH[2]}"
    separator="${BASH_REMATCH[3]}"
    raw="${BASH_REMATCH[4]}"
    if [ "$separator" = ":" ] && is_managed "$name"; then
      add_error "$(disp "$env_file") line $number: $name uses the KEY: VALUE form. Write it as $name=VALUE, then run again."
    fi
    if quote_spans_lines "$raw"; then
      add_error "$(disp "$env_file") line $number: the quoted value of $name continues on the next line or does not close cleanly, which this script cannot rewrite safely. Put it on one line, or migrate by hand."
    fi
  done <"$env_file"
}

# This script plans from .env and rewrites only .env, so refuse when the shell makes Compose read
# other env files. As in Compose, COMPOSE_ENV_FILES wins over COMPOSE_DISABLE_ENV_FILE.
check_env_selection() {
  local rest="${COMPOSE_ENV_FILES:-}," name named=0
  while [ -n "$rest" ]; do
    name="${rest%%,*}"
    rest="${rest#*,}"
    [ -n "$name" ] || continue
    named=1
    case "$name" in
    .env | ./.env | "$abs_dir/.env") ;;
    *)
      add_error "COMPOSE_ENV_FILES=$COMPOSE_ENV_FILES makes Compose read other settings than $(disp "$env_file"), the only file this script reads. If the stack does not use it, unset COMPOSE_ENV_FILES and run again; otherwise move the directories by hand to those \`docker compose config\` lists."
      return 0
      ;;
    esac
  done
  [ "$named" = 0 ] && [ -f "$env_file" ] || return 0
  case "${COMPOSE_DISABLE_ENV_FILE:-}" in
  1 | t | T | true | TRUE | True)
    add_error "COMPOSE_DISABLE_ENV_FILE=$COMPOSE_DISABLE_ENV_FILE makes Compose ignore $(disp "$env_file"), which this script reads. If the stack does not use it, unset COMPOSE_DISABLE_ENV_FILE and run again; otherwise move the directories by hand to those \`docker compose config\` lists."
    ;;
  esac
}

# file_raw NAME: the right-hand side of the last assignment of NAME in .env; returns 1 if none.
file_raw() {
  local name="$1" line raw="" found=1
  [ -f "$env_file" ] || return 1
  while IFS= read -r line || [ -n "$line" ]; do
    if [[ $line =~ $assignment_re ]] && [ "${BASH_REMATCH[2]}" = "$name" ]; then
      raw="${BASH_REMATCH[3]}"
      found=0
    fi
  done <"$env_file"
  printf '%s' "$raw"
  return "$found"
}

# normalize PATH: a path relative to the project directory without ./ or a trailing slash.
normalize() {
  local value="$1"
  while [ "${#value}" -gt 1 ] && [ "${value%/}" != "$value" ]; do
    value="${value%/}"
  done
  case "$value" in
  "$abs_dir"/*) value="${value#"$abs_dir"/}" ;;
  ./*) value="${value#./}" ;;
  esac
  printf '%s' "$value"
}

# The layout. Bash 3.2 has no associative arrays, so each attribute is a function.
categories="override calib mongo postgres qubex"
cat_vars() {
  case "$1" in
  override) echo "QDASH_CONFIG_OVERRIDE_DIR QDASH_CONFIG_OVERRIDE_PATH" ;;
  calib) echo "CALIB_DATA_PATH" ;;
  mongo) echo "MONGO_DATA_PATH" ;;
  postgres) echo "POSTGRES_DATA_PATH" ;;
  qubex) echo "QUBEX_CONFIG_PATH CONFIG_PATH" ;;
  esac
}
cat_target() {
  case "$1" in
  override) echo "config.d" ;;
  calib) echo "data/calib" ;;
  mongo) echo "data/mongo/db" ;;
  postgres) echo "data/postgres" ;;
  qubex) echo "data/plugins/qubex" ;;
  esac
}
cat_legacy() {
  case "$1" in
  override) echo "config.local" ;;
  calib) echo "calib_data" ;;
  mongo) echo "mongo_data/data/db" ;;
  postgres) echo "postgres_data" ;;
  qubex) echo "qubex-config config/qubex-config" ;;
  esac
}
cat_new_var() {
  set -- $(cat_vars "$1")
  echo "$1"
}

is_legacy_of() {
  local category="$1" value="$2" legacy
  for legacy in $(cat_legacy "$category"); do
    [ "$value" = "$legacy" ] && return 0
  done
  return 1
}

# Where Compose roots the default directories: ${QDASH_HOME:-.}, the shell before .env.
# home_state is project, elsewhere, or unknown (a .env value that uses a variable).
home_value=""
home_source=""
home_state="project"
# QDASH_HOME as an absolute path, when home_state is elsewhere.
home_path=""
# The deepest existing directory at or above QDASH_HOME, with symlinks resolved. Empty when
# QDASH_HOME is set but this user cannot resolve it, so home_steps may be incomplete.
home_real="$abs_dir"
# Every path the kernel passes through to reach QDASH_HOME, one per line.
home_steps=""

# clean_path PATH: the absolute PATH without ., .., and repeated slashes. Docker cleans a
# bind source this way, before it follows symlinks.
clean_path() {
  local rest="$1/" part out=""
  while [ -n "$rest" ]; do
    part="${rest%%/*}"
    rest="${rest#*/}"
    case "$part" in
    "" | .) ;;
    ..) out="${out%/*}" ;;
    *) out="$out/$part" ;;
    esac
  done
  printf '%s' "${out:-/}"
}

# resolve_existing PATH: the physical path of the absolute PATH or its closest existing ancestor.
# Returns 1 at a dangling symlink, a file, or a directory this user cannot enter, beyond which
# the path may lead anywhere.
resolve_existing() {
  local path="$1"
  until (CDPATH="" cd "$path") 2>/dev/null; do
    if [ -L "$path" ] || [ -e "$path" ]; then
      return 1
    fi
    path="$(dirname "$path")"
  done
  (CDPATH="" cd "$path" && pwd -P)
}

# traversed PATH: every path the kernel passes through to reach the clean absolute PATH, one per
# line. A symlink target is walked component by component, because the kernel enters a directory
# before a .. leaves it again: calib_data/../site needs calib_data.
traversed() {
  local rest="${1#/}/" current="" part target hops=0
  while [ -n "$rest" ]; do
    part="${rest%%/*}"
    rest="${rest#*/}"
    case "$part" in
    "" | .) continue ;;
    ..)
      current="${current%/*}"
      continue
      ;;
    esac
    printf '%s\n' "$current/$part"
    if [ -L "$current/$part" ]; then
      hops=$((hops + 1))
      # A loop, which resolve_existing reports.
      [ "$hops" -le 40 ] || return 0
      target="$(readlink "$current/$part")" || return 0
      case "$target" in
      /*) current="" ;;
      esac
      rest="$target/$rest"
    else
      current="$current/$part"
    fi
  done
}

# home_within DIRECTORY: whether QDASH_HOME is DIRECTORY, lies below it, or is reached through it,
# such as through a symlink in DIRECTORY to a home elsewhere.
home_within() {
  local path
  while IFS= read -r path; do
    if [ -n "$path" ] && [ "$path" -ef "$1" ]; then
      return 0
    fi
  done <<<"$home_steps"
  return 1
}

read_home() {
  local raw="" path
  if home_value="$(printenv QDASH_HOME)"; then
    home_source="shell"
  elif raw="$(file_raw QDASH_HOME)"; then
    home_source=".env"
    home_value="$(strip_value "$raw")"
  fi
  [ -n "$home_value" ] || return 0
  if [ "$home_source" = ".env" ] && interpolates "$raw"; then
    home_state="unknown"
    home_real=""
    return 0
  fi
  path="$home_value"
  case "$path" in
  "~" | "~/"*) path="${HOME:-}${path#"~"}" ;;
  esac
  if ! [ "$path" -ef . ]; then
    home_state="elsewhere"
  fi
  case "$path" in
  /*) ;;
  *) path="$abs_dir/$path" ;;
  esac
  path="$(clean_path "$path")"
  home_path="$path"
  home_steps="$(traversed "$path")"
  home_real="$(resolve_existing "$path")" || home_real=""
}

# Planned moves, as "source<TAB>destination" lines, and the categories whose .env lines move.
moves=""
rewrite_categories=""
add_move() { moves="${moves}$1${tab}$2${nl}"; }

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

# check_mongo_root [LEGACY]: refuse when data/mongo of the Compose home holds files beside an absent
# or empty db, which Compose mounts: a database that an earlier default or a manual move left there,
# or the marker of a native instance. LEGACY is a legacy database directory that holds files too.
# One that cannot be read counts: it may be the database itself.
check_mongo_root() {
  local legacy="${1:-}" root="data/mongo" label first status=0
  label="$(disp "$root")"
  # A legacy directory given by its variable moves into the project, wherever the home is.
  if [ "$home_state" = elsewhere ] && [ -z "$legacy" ]; then
    root="${home_path%/}/data/mongo"
    label="$root"
  fi
  # The trailing slash follows a link.
  if [ -d "$root" ]; then
    [ "$(state_of "$root/db/")" = 1 ] || return 0
  else
    out_of_reach "$root" || return 0
  fi
  # db is left out because it may be a link to an empty directory.
  first="$(CDPATH="" cd "$root" 2>/dev/null &&
    find . -mindepth 1 -path ./db -prune -o ! -type d ! -name .gitkeep -print -quit 2>/dev/null)" ||
    status=$?
  [ -n "$first" ] || [ "$status" -ne 0 ] || return 0
  if [ -z "$first" ]; then
    add_error "$label cannot be inspected by this user, so it may hold MongoDB files outside $label/db, which Compose now mounts. Make it and the directories above it readable and searchable, or run this script as a user who can read it. Otherwise set MONGO_DATA_PATH in .env to the database directory, then run again."
  elif [ -e "$root/qdash-mongod.json" ]; then
    add_error "$label belongs to a native qdash server start instance (it holds qdash-mongod.json), which Docker Compose cannot share. Set QDASH_HOME to another directory, then run again."
  elif [ -n "$legacy" ]; then
    add_error "$(disp "$legacy") holds files, but so does $label, outside $label/db; it may be another MongoDB database. Keep one: move the files of the other out of the way by hand, or set MONGO_DATA_PATH in .env to the directory to use, then run again."
  else
    add_error "$label holds files directly, but Compose now mounts $label/db, which is absent or empty (MONGO_DATA_PATH is not set). Stop the stack (docker compose --profile '*' down) and move those files into $label/db, or set MONGO_DATA_PATH=$label in .env to keep them in place, then run again."
  fi
  return 1
}

plan_category() {
  local category="$1" target var value raw source effective="" effective_var="" source_of=""
  local legacy state bad sources=""
  target="$(cat_target "$category")"

  # The first non-empty variable of Compose's fallback chain wins; the shell before .env.
  for var in $(cat_vars "$category"); do
    if value="$(printenv "$var")"; then
      source="shell"
      raw="$value"
    elif raw="$(file_raw "$var")"; then
      source=".env"
      value="$(strip_value "$raw")"
    else
      continue
    fi
    if [ -n "$value" ]; then
      effective="$value"
      effective_var="$var"
      source_of="$source"
      break
    fi
  done

  # A legacy directory with something in it, which a move or a refusal would concern.
  local touched=0
  for legacy in $(cat_legacy "$category"); do
    if ! real_chain "$legacy" >/dev/null || [ -L "$legacy" ] ||
      { [ -e "$legacy" ] && [ ! -d "$legacy" ]; } || [ "$(state_of "$legacy")" != 1 ]; then
      touched=1
    fi
  done

  if [ -n "$effective" ]; then
    if [ "$source_of" = ".env" ] && interpolates "$raw"; then
      if [ "$touched" = 1 ]; then
        add_error "$effective_var in $(disp "$env_file") uses a variable ($raw), so this script cannot tell which directory it names. Replace it with a plain path, or move the ${category} directory by hand."
      else
        add_note "$effective_var=$raw uses a variable; the ${category} directory is left as it is."
      fi
      return 0
    fi
    effective="$(normalize "$effective")"
    if [ "$source_of" = "shell" ] && is_legacy_of "$category" "$effective"; then
      add_error "the shell exports $effective_var=$value, a legacy directory. Compose reads the shell before .env, so the stack would lose it after the move. Unset it (unset $effective_var) or set it to $(disp "$target"), then run again."
      return 0
    fi
    if [ "$effective" != "$target" ] && ! is_legacy_of "$category" "$effective"; then
      add_note "$effective_var ($source_of) names $value, not a default; the ${category} directory is not moved."
      return 0
    fi
  fi

  if [ "$category" = mongo ] && [ -z "$effective" ]; then
    if [ "$home_state" = unknown ]; then
      add_note "QDASH_HOME in $(disp "$env_file") uses a variable, so its data/mongo was not checked for database files outside data/mongo/db."
    elif [ "$home_state" = elsewhere ] || [ "$touched" = 0 ]; then
      check_mongo_root || return 0
    fi
  fi

  if [ -z "$effective" ] && [ "$home_state" != project ]; then
    if [ "$category" = mongo ] && [ "$(state_of mongo_data)" != 1 ]; then
      touched=1
    fi
    [ "$touched" = 1 ] || return 0
    if [ "$home_state" = unknown ]; then
      add_error "QDASH_HOME in $(disp "$env_file") uses a variable ($home_value), so this script cannot tell where Compose mounts the ${category} directory. Replace it with a plain path, then run again."
    else
      add_error "QDASH_HOME ($home_source) names $home_value, so Compose mounts ${home_value%/}/$target, not $(disp "$target"). Move the legacy ${category} directory there by hand or set $(cat_new_var "$category") in .env to it, or unset QDASH_HOME to migrate within $(disp ""), then run again."
    fi
    return 0
  fi

  for legacy in $(cat_legacy "$category"); do
    if ! bad="$(real_chain "$legacy")"; then
      case "$bad" in
      symlink:*) add_error "$(disp "${bad#symlink:}") is a symlink. This script moves only real directories; move its target by hand, or set $(cat_new_var "$category") in .env to it." ;;
      file:*) add_error "$(disp "${bad#file:}") is not a directory. Move or remove it by hand." ;;
      locked:*) add_error "$(disp "${bad#locked:}") $(chain_problem "$bad"), including $(disp "$legacy"). Fix its permissions or run the moves with sudo, then run again." ;;
      esac
      return 0
    fi
  done
  for legacy in $(cat_legacy "$category"); do
    state="$(state_of "$legacy")"
    if [ "$state" != 1 ]; then
      sources="${sources}${sources:+ }$legacy"
    fi
  done
  if [ "$category" = mongo ] && [ -z "$sources" ] && [ "$(state_of mongo_data)" != 1 ]; then
    add_error "$(disp mongo_data) holds files outside $(disp mongo_data/data/db); move them to $(disp data/mongo/db) by hand, or set MONGO_DATA_PATH in .env."
    return 0
  fi

  set -- $sources
  if [ $# -gt 1 ]; then
    add_error "both $(disp "$1") and $(disp "$2") hold files; keep one, or set $(cat_new_var "$category") in .env to the one to use."
    return 0
  fi
  if [ $# -eq 0 ]; then
    # Nothing to move; a .env that names an empty legacy default still moves to the new one.
    rewrite_categories="$rewrite_categories $category"
    return 0
  fi
  if [ "$(state_of "$target")" != 1 ]; then
    add_error "$(disp "$1") holds files, but $(disp "$target") already exists and is not empty; nothing is overwritten. Compare the two and merge them by hand."
    return 0
  fi
  if ! bad="$(real_chain "$target")"; then
    add_error "$(disp "${bad#*:}"), on the way to the new location $(disp "$target"), $(chain_problem "$bad"). Make it a directory this user can write and search, then run again."
    return 0
  fi
  if [ "$category" = mongo ] && ! check_mongo_root "$1"; then
    return 0
  fi
  if [ -z "$home_real" ]; then
    add_error "QDASH_HOME ($home_source) is $home_value, which this script cannot resolve, so it cannot tell whether $(disp "$1") contains it. Set it to a plain path without dangling symlinks, or run the script as a user who can enter it, then run again."
    return 0
  fi
  if home_within "$1"; then
    add_error "QDASH_HOME ($home_source) names $home_value, inside $(disp "$1") or reached through it. Moving that directory would break the path Compose mounts. Set QDASH_HOME to a path outside it, moving the home by hand if needed, then run again."
    return 0
  fi
  add_move "$1" "$target"
  rewrite_categories="$rewrite_categories $category"
}

# nearest_existing PATH: PATH or its closest ancestor that exists.
nearest_existing() {
  local path="$1"
  while [ ! -e "$path" ] && [ "$path" != "." ] && [ "$path" != "/" ]; do
    path="$(dirname "$path")"
  done
  printf '%s' "$path"
}

# Whether this user can make each move: rename the source out of its parent (and, for a new
# parent, rewrite the directory's .. entry), create or reuse the destination's parent, and clear
# an empty destination of placeholders.
blocked=""
check_permissions() {
  local source destination parent dir
  while IFS="$tab" read -r source destination; do
    [ -n "$source" ] || continue
    parent="$(dirname "$destination")"
    local ok=1
    # A rename needs write and search access to both parents.
    [ -w "$(dirname "$source")" ] && [ -x "$(dirname "$source")" ] || ok=0
    if [ "$(dirname "$source")" != "$parent" ] && [ ! -w "$source" ]; then
      ok=0
    fi
    dir="$(nearest_existing "$parent")"
    [ -w "$dir" ] && [ -x "$dir" ] || ok=0
    if [ -d "$destination" ]; then
      while IFS= read -r dir; do
        [ -n "$dir" ] || continue
        [ -w "$dir" ] || ok=0
      done <<<"$(find "$destination" -type d 2>/dev/null)"
    fi
    [ "$ok" = 1 ] || blocked="${blocked}${source}${tab}${destination}${nl}"
  done <<<"$moves"
}

# sudo_hint SOURCE DESTINATION: commands that make one move by hand, never deleting anything
# but an empty directory. A missing parent is created without sudo where this user can: a root-owned
# ./data would block the moves that need no sudo.
sudo_hint() {
  local source="$1" destination="$2" parent ancestor make_parent="sudo mkdir -p"
  if [ -d "$destination" ]; then
    if [ -z "$(ls -A "$destination" 2>/dev/null)" ] && [ -r "$destination" ]; then
      printf '  sudo rmdir %s && sudo mv %s %s\n' "$(q "$destination")" "$(q "$source")" \
        "$(q "$destination")" >&2
    else
      printf '  # %s holds only placeholders or empty directories; empty it by hand, then:\n' \
        "$(disp "$destination")" >&2
      printf '  sudo rmdir %s && sudo mv %s %s\n' "$(q "$destination")" "$(q "$source")" \
        "$(q "$destination")" >&2
    fi
  else
    parent="$(dirname "$destination")"
    ancestor="$(nearest_existing "$parent")"
    if [ -w "$ancestor" ] && [ -x "$ancestor" ]; then
      make_parent="mkdir -p"
    fi
    printf '  %s %s && sudo mv %s %s\n' "$make_parent" "$(q "$parent")" "$(q "$source")" \
      "$(q "$destination")" >&2
  fi
}

# New text of one .env line, or nothing when the line stays.
rewrite_line() {
  local line="$1" prefix name raw value category legacy_var trailing=""
  [[ $line =~ $assignment_re ]] || return 0
  prefix="${BASH_REMATCH[1]}"
  name="${BASH_REMATCH[2]}"
  raw="${BASH_REMATCH[3]}"
  interpolates "$raw" && return 0
  value="$(normalize "$(strip_value "$raw")")"
  for category in $rewrite_categories; do
    for legacy_var in $(cat_vars "$category"); do
      [ "$legacy_var" = "$name" ] || continue
      is_legacy_of "$category" "$value" || continue
      case "$raw" in
      \"* | \'*) ;;
      *)
        if [[ $raw =~ [[:space:]]+#.*$ ]]; then
          trailing="${BASH_REMATCH[0]}"
        fi
        ;;
      esac
      printf '%s%s=./%s%s' "$prefix" "$(cat_new_var "$category")" "$(cat_target "$category")" "$trailing"
      return 0
    done
  done
}

env_rewrites=""
env_new_content=""
renamed_vars=""
plan_env() {
  local line new number=0 changed=0 old_name new_name
  [ -f "$env_file" ] || return 0
  while IFS= read -r line || [ -n "$line" ]; do
    number=$((number + 1))
    new="$(rewrite_line "$line")"
    if [ -n "$new" ] && [ "$new" != "$line" ]; then
      env_rewrites="${env_rewrites}  line ${number}: ${line} -> ${new}${nl}"
      env_new_content="${env_new_content}${new}${nl}"
      changed=1
      [[ $line =~ $assignment_re ]] && old_name="${BASH_REMATCH[2]}"
      [[ $new =~ $assignment_re ]] && new_name="${BASH_REMATCH[2]}"
      if [ "$old_name" != "$new_name" ]; then
        renamed_vars="$renamed_vars $old_name"
      fi
    else
      env_new_content="${env_new_content}${line}${nl}"
    fi
  done <"$env_file"
  [ "$changed" = 1 ] || env_new_content=""
}

# A renamed variable that other lines still reference would leave them empty.
check_renamed_references() {
  local name line number ref_re
  for name in $renamed_vars; do
    number=0
    ref_re='\$\{?'"$name"'([^A-Za-z0-9_]|$)'
    while IFS= read -r line || [ -n "$line" ]; do
      number=$((number + 1))
      [[ $line =~ ^[[:space:]]*# ]] && continue
      if [[ $line =~ $ref_re ]]; then
        add_error "$(disp "$env_file") line $number refers to \$$name, which this migration renames. Replace the reference with the path, then run again."
      fi
    done <"$env_file"
  done
}

backup=""
check_env_writable() {
  [ -n "$env_new_content" ] || return 0
  if [ -L "$env_file" ]; then
    add_error "$(disp "$env_file") is a symlink; this script rewrites only a regular .env. Make the changes it lists by hand."
    return 0
  fi
  if [ ! -f "$env_file" ] || [ ! -w "$env_file" ]; then
    add_error "$(disp "$env_file") is not a writable regular file; make it writable, or make the changes it lists by hand."
    return 0
  fi
  if [ ! -w . ]; then
    add_error "$(disp .) is not writable, so .env cannot be backed up and replaced."
    return 0
  fi
  backup="$env_file.bak"
  if [ -e "$backup" ] || [ -L "$backup" ]; then
    backup="$env_file.bak.$(date +%Y%m%d%H%M%S)"
    while [ -e "$backup" ] || [ -L "$backup" ]; do
      backup="${backup}.$$"
    done
  fi
}

check_ui_port() {
  local client_url
  [ -f "$env_file" ] || return 0
  file_raw UI_PORT >/dev/null 2>&1 || printenv UI_PORT >/dev/null 2>&1 || return 0
  client_url="$(grep -E '^[[:space:]]*(export[[:space:]]+)?CLIENT_URL[[:space:]]*=' "$env_file" | tail -n 1 || true)"
  case "$client_url" in
  *'localhost:${UI_PORT}'* | *'localhost:$UI_PORT'*)
    warn ".env sets UI_PORT and CLIENT_URL=http://localhost:\${UI_PORT}. QDASH_PORT replaces UI_PORT; rename UI_PORT to QDASH_PORT and remove CLIENT_URL, which defaults to http://localhost:\$QDASH_PORT. This script leaves them unchanged."
    ;;
  esac
}

# Fails closed: without an answer from Docker, nothing moves.
check_not_running() {
  local file found="" output
  for file in compose.yaml compose.yml docker-compose.yaml docker-compose.yml; do
    if [ -f "$file" ]; then
      found="$file"
      break
    fi
  done
  [ -n "$found" ] || return 0
  if ! command -v docker >/dev/null 2>&1; then
    printf 'migrate-layout.sh: the docker CLI is not on PATH, so this script cannot check that the stack in %s is stopped; nothing was moved.\n' "$(disp .)" >&2
    printf "Stop its containers (docker compose --profile '*' down), then run again with --skip-running-check.\n" >&2
    exit 1
  fi
  if ! output="$(docker compose ps --status running -q 2>&1)"; then
    printf 'migrate-layout.sh: could not ask Docker whether the stack is running; nothing was moved:\n%s\n' "$output" >&2
    printf "Stop its containers (docker compose --profile '*' down), then run again with --skip-running-check.\n" >&2
    exit 1
  fi
  if [ -n "$output" ]; then
    printf "migrate-layout.sh: containers of this Compose project are running; nothing was moved. Stop them, including those of optional profiles such as tunnel, with docker compose --profile '*' down, then run again.\n" >&2
    exit 1
  fi
}

check_env_selection
check_env_syntax
read_home
for category in $categories; do
  plan_category "$category"
done
plan_env
check_renamed_references
check_env_writable
[ -n "$errors" ] || check_permissions

say "QDash data layout migration (${mode}) in ${abs_dir}"
if [ -z "$moves" ] && [ -z "$env_rewrites" ] && [ -z "$errors" ]; then
  say "Nothing to migrate: no legacy directory holds files and .env names no legacy default."
fi
if [ -n "$moves" ]; then
  say "Directories to move:"
  while IFS="$tab" read -r source destination; do
    [ -n "$source" ] && say "  $(disp "$source") -> $(disp "$destination")"
  done <<<"$moves"
fi
if [ -n "$env_rewrites" ]; then
  say ".env lines to rewrite (the original is kept as a backup):"
  printf '%s' "$env_rewrites"
fi
if [ -n "$notes" ]; then
  say "Notes:"
  printf '%s' "$notes"
fi
check_ui_port
if [ -n "$errors" ]; then
  printf 'Refusing to migrate; nothing was changed. Resolve these first:\n%s' "$errors" >&2
  exit 1
fi
if [ -n "$blocked" ]; then
  printf 'migrate-layout.sh: permission denied; nothing was moved. Directories the containers\n' >&2
  printf 'created are often owned by root. Move these with sudo:\n' >&2
  while IFS="$tab" read -r source destination; do
    [ -n "$source" ] && sudo_hint "$source" "$destination"
  done <<<"$blocked"
  printf 'then run this script again to move the rest and rewrite .env.\n' >&2
  exit 1
fi

if [ "$mode" = "dry-run" ]; then
  if [ -n "$moves" ] || [ -n "$env_rewrites" ]; then
    say "Dry run: nothing was changed. Stop the stack (docker compose --profile '*' down), then run with --execute."
  fi
  exit 0
fi

if [ -n "$moves" ] && [ "$skip_running_check" = 0 ]; then
  check_not_running
fi

# remove_empty_tree PATH: delete PATH when it holds only .gitkeep files and empty directories.
remove_empty_tree() {
  local path="$1"
  [ -d "$path" ] || return 0
  find "$path" -type f -name .gitkeep -exec rm -f {} + 2>/dev/null || true
  find "$path" -depth -type d -exec rmdir {} \; 2>/dev/null || true
}

move_dir() {
  local source="$1" destination="$2" error
  remove_empty_tree "$destination"
  if [ -e "$destination" ]; then
    printf 'migrate-layout.sh: could not clear the empty %s; stopping here.\n' "$(disp "$destination")" >&2
    sudo_hint "$source" "$destination"
    printf 'then run this script again to move the rest and rewrite .env.\n' >&2
    exit 1
  fi
  if ! error="$(mkdir -p "$(dirname "$destination")" 2>&1 && mv "$source" "$destination" 2>&1)"; then
    printf 'migrate-layout.sh: could not move %s to %s: %s\n' "$(disp "$source")" "$(disp "$destination")" "$error" >&2
    printf 'Move it with sudo:\n' >&2
    sudo_hint "$source" "$destination"
    printf 'then run this script again to move the rest and rewrite .env.\n' >&2
    exit 1
  fi
  say "moved $(disp "$source") -> $(disp "$destination")"
}

mongo_moved=0
while IFS="$tab" read -r source destination; do
  [ -n "$source" ] || continue
  move_dir "$source" "$destination"
  if [ "$source" = "mongo_data/data/db" ]; then
    mongo_moved=1
  fi
done <<<"$moves"
if [ "$mongo_moved" = 1 ]; then
  remove_empty_tree mongo_data
fi

if [ -n "$env_new_content" ]; then
  cp -p "$env_file" "$backup"
  tmp_file="$(mktemp "./.env.migrate-layout.tmp.XXXXXX")"
  # Copy first so the replacement keeps the mode of .env, then swap it in atomically.
  cp -p "$env_file" "$tmp_file"
  printf '%s' "$env_new_content" >"$tmp_file"
  mv -f "$tmp_file" "$env_file"
  tmp_file=""
  say "rewrote $(disp "$env_file") (backup: $(disp "$backup"))"
fi
say "Migration complete."
