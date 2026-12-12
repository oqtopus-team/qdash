"""Generate the API's built-in task catalog manifest from the workflow task sources.

The task sources are parsed statically, never imported. The API serves built-in task
metadata from the written manifest, so it never reads the workflow sources at runtime.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from qdash.api.lib.task_catalog import (
    BUILTIN_TASK_CATALOG_PATH,
    build_task_catalog,
    render_task_catalog,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = REPO_ROOT / "src/qdash/workflow/calibtasks"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, default=BUILTIN_TASK_CATALOG_PATH)
    parser.add_argument(
        "--check",
        action="store_true",
        help="fail when the existing manifest differs from generated metadata",
    )
    args = parser.parse_args()

    output: Path = args.output.resolve()
    rendered = render_task_catalog(build_task_catalog(args.source.resolve()))
    if args.check:
        if not output.is_file() or output.read_text(encoding="utf-8") != rendered:
            raise SystemExit(
                f"Task catalog manifest {output} is stale; run: task generate-task-catalog"
            )
        return

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(rendered, encoding="utf-8")


if __name__ == "__main__":
    main()
