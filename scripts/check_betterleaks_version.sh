#!/usr/bin/env bash
# Fail before any leak scan when the betterleaks on PATH is not the pinned release.
# Other releases ship different default rules and flag the repository's sample values.
# The expected version comes from the betterleaks entry of mise.toml. The DevContainer
# (BETTERLEAKS_VERSION in .devcontainer/Dockerfile) and flake.nix pin the same release, which
# tests/scripts/test_tool_versions.py enforces; there is intentionally no constant here.
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
mise_toml="$script_dir/../mise.toml"
fix_hint="Run checks and commits with the pinned toolchain: after mise install --locked, use
mise run check or mise exec -- git commit; in the Nix shell, nix develop -c task check or
nix develop -c git commit. The DevContainer also provides the pinned release."

fail() {
  echo "betterleaks version check failed: $1" >&2
  echo "$fix_hint" >&2
  exit 1
}

# Parse mise.toml as TOML so that text in strings or other tables cannot supply the pin. The
# [tools] table must hold exactly one exact "X.Y.Z" (optionally "vX.Y.Z") string under one of the
# keys below; anything else fails closed.
if ! command -v python3 >/dev/null 2>&1; then
  fail "python3 3.11 or later is required to read the pin from $mise_toml"
fi
if ! expected="$(python3 -I - "$mise_toml" <<'PY'
import re
import sys

try:
    import tomllib
except ModuleNotFoundError:
    sys.exit("python3 lacks tomllib; use Python 3.11 or later")

KEYS = ("betterleaks", "github:betterleaks/betterleaks", "aqua:betterleaks/betterleaks")
path = sys.argv[1]
try:
    with open(path, "rb") as file:
        data = tomllib.load(file)
except (OSError, tomllib.TOMLDecodeError) as err:
    sys.exit(f"cannot parse {path}: {err}")
tools = data.get("tools", {})
if not isinstance(tools, dict):
    sys.exit(f"[tools] in {path} is not a table")
pins = {key: tools[key] for key in KEYS if key in tools}
if len(pins) != 1:
    sys.exit(f"[tools] in {path} must pin betterleaks under exactly one of {', '.join(KEYS)}")
((key, value),) = pins.items()
match = re.fullmatch(r"v?(\d+\.\d+\.\d+)", value) if isinstance(value, str) else None
if match is None:
    sys.exit(f'[tools] {key} in {path} must be an exact "X.Y.Z" string, not {value!r}')
print(match.group(1))
PY
)"; then
  fail "cannot read an exact betterleaks = \"X.Y.Z\" pin from the [tools] table of $mise_toml"
fi

if ! command -v betterleaks >/dev/null 2>&1; then
  fail "expected betterleaks $expected, actual: not installed"
fi

if ! output="$(betterleaks version 2>&1)"; then
  fail "expected betterleaks $expected, actual: 'betterleaks version' failed: $output"
fi
actual="$(printf '%s\n' "$output" | grep -Eo '[0-9]+\.[0-9]+\.[0-9]+' | head -n 1 || true)"
if [ -z "$actual" ]; then
  fail "expected betterleaks $expected, actual: unparseable version output: $output"
fi

if [ "$actual" != "$expected" ]; then
  fail "expected betterleaks $expected, actual: $actual ($(command -v betterleaks))"
fi
