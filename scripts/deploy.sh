#!/bin/sh
# Check the configuration, pull the task knowledge, then build and start the Docker Compose stack
# of this checkout. `mise run deploy`, `mise run deploy-local`, and their Taskfile namesakes run it.
set -eu

usage() {
  cat <<'USAGE'
Usage: deploy.sh [--tunnel] [--] [ARG...]

Build the images of this checkout and start its Docker Compose stack, after checking the
configuration and pulling the task knowledge of KNOWLEDGE_REPO_URL, if set.

Options:
  --tunnel    Start the services of the tunnel profile too, next to those of COMPOSE_PROFILES.
  -h, --help  Show this help.

Any other ARG goes to docker compose up, such as --force-recreate or a service name; put -- before
one that this script would read itself. Select Compose files and env files with COMPOSE_FILE and
COMPOSE_ENV_FILES, which the checks read too.
USAGE
}

# Take this script's options out of the arguments and keep the others, in order.
tunnel=0
literal=0
remaining=$#
while [ "$remaining" -gt 0 ]; do
  argument="$1"
  shift
  remaining=$((remaining - 1))
  if [ "$literal" = 0 ]; then
    case "$argument" in
    --tunnel)
      tunnel=1
      continue
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    --)
      literal=1
      continue
      ;;
    esac
  fi
  set -- "$@" "$argument"
done

if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
  echo "deploy.sh: python3 on PATH is missing or older than 3.10. Install Python 3.10 or later, or use the pinned one: mise run deploy" >&2
  exit 1
fi

root="$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)"
cd "$root"

if [ -f config/app/backend.yaml ] && [ ! -f config/app/plugins.yaml ]; then
  echo "config/app/backend.yaml is no longer loaded; rename it to config/app/plugins.yaml" >&2
  exit 1
fi
python3 "$root/scripts/check_deploy_config.py"

python3 "$root/scripts/run_with_compose_env.py" \
  KNOWLEDGE_REPO_URL GITHUB_USER GITHUB_TOKEN -- sh "$root/scripts/knowledge-pull.sh"

# --remove-orphans stops the containers of services a release renamed or removed. The API applies
# migrations before it reports healthy and the worker waits for it, so no restart follows; one
# would run the migrations again.
set -- up -d --build --remove-orphans "$@"
if [ "$tunnel" = 1 ]; then
  # This keeps the operator's COMPOSE_PROFILES, which Compose's --profile replaces.
  set -- --add-profile tunnel "$@"
fi
exec "$root/scripts/compose.sh" "$@"
