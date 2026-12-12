#!/usr/bin/env sh
# Install or upgrade the QDash CLI (`qdash`) as a uv tool, installing uv first if needed.
#
#   curl -LsSf https://raw.githubusercontent.com/oqtopus-team/qdash/develop/cli/install.sh | sh
#
# QDASH_CLI_SOURCE  what `uv tool install` installs: a PyPI name (default qdash-cli), a
#                   local path such as ./cli, or a URL such as
#                   git+https://github.com/oqtopus-team/qdash.git#subdirectory=cli
# QDASH_CLI_VERSION version to pin when QDASH_CLI_SOURCE is a PyPI name, such as 0.1.0
set -eu

say() {
    printf '%s\n' "qdash-install: $*"
}

fail() {
    printf '%s\n' "qdash-install: error: $*" >&2
    exit 1
}

find_uv() {
    if command -v uv >/dev/null 2>&1; then
        command -v uv
        return 0
    fi
    for candidate in "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv"; do
        if [ -x "$candidate" ]; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    return 1
}

uv_bin=$(find_uv || true)
if [ -z "$uv_bin" ]; then
    command -v curl >/dev/null 2>&1 || fail "curl is required to install uv"
    say "uv not found; installing it from https://astral.sh/uv"
    curl -LsSf https://astral.sh/uv/install.sh | sh
    uv_bin=$(find_uv || true)
    [ -n "$uv_bin" ] || fail "uv was installed but is not on PATH; open a new shell and rerun"
fi

source_spec=${QDASH_CLI_SOURCE:-qdash-cli}
version=${QDASH_CLI_VERSION:-}
# A PyPA distribution name, such as qdash-cli or qdash.cli, gets the version pin; anything
# else (./cli, /opt/qdash/cli, git+https://..., https://...) is a path or URL for uv as is.
is_distribution_name() {
    printf '%s\n' "$1" | grep -Eq '^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?$'
}

if is_distribution_name "$source_spec"; then
    if [ -n "$version" ]; then
        spec="$source_spec==$version"
    else
        spec=$source_spec
    fi
else
    [ -z "$version" ] || say "ignoring QDASH_CLI_VERSION for a path or URL source"
    spec=$source_spec
fi

say "installing $spec with $uv_bin"
"$uv_bin" tool install --upgrade "$spec"

tool_dir=$("$uv_bin" tool dir --bin 2>/dev/null || printf '%s' "$HOME/.local/bin")
if ! command -v qdash >/dev/null 2>&1; then
    say "add $tool_dir to PATH (or run: $uv_bin tool update-shell)"
fi

cat <<NEXT

QDash CLI installed. Next steps:
  qdash init --local ~/qdash
  qdash doctor ~/qdash
  qdash up ~/qdash
NEXT
