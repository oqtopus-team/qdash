#!/usr/bin/env python3
"""Record and verify every file a build emitted, for the build tasks of scripts/ci.sh.

The fingerprint of a build's sources is taken before it runs, so including the outputs there
would make every successful build look stale once. `write` records the output after the build;
`check` exits non-zero when a recorded file is missing or changed, or a new file appeared.
Stdlib only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path


def digest(directory: Path) -> dict[str, str]:
    return {
        path.relative_to(directory).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("write", "check"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args(argv)

    if args.command == "write":
        files = digest(args.directory)
        if not files:
            print(f"dist_manifest: {args.directory} has no files", file=sys.stderr)
            return 1
        args.manifest.parent.mkdir(parents=True, exist_ok=True)
        args.manifest.write_text(json.dumps(files, indent=0, sort_keys=True), encoding="utf-8")
        return 0

    try:
        recorded = json.loads(args.manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 1
    return 0 if args.directory.is_dir() and digest(args.directory) == recorded else 1


if __name__ == "__main__":
    sys.exit(main())
