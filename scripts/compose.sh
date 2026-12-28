#!/bin/sh
# Run docker compose on the source-build stack of this checkout; see source_compose.py.
if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
  echo "compose.sh: python3 on PATH is missing or older than 3.10. Install Python 3.10 or later, or use the pinned one: mise run compose -- ..." >&2
  exit 1
fi
exec python3 "$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)/source_compose.py" "$@"
