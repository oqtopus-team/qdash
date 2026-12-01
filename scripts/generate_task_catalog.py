"""Generate API-facing task metadata by statically parsing task source files."""

from __future__ import annotations

import argparse
from pathlib import Path

from qdash.api.lib.task_catalog import (
    TASK_CATALOG_FILENAME,
    build_task_catalog,
    render_task_catalog,
)

DEFAULT_OUTPUT = Path("src/qdash/workflow/calibtasks") / TASK_CATALOG_FILENAME


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--check",
        action="store_true",
        help="fail when the existing catalog differs from generated metadata",
    )
    args = parser.parse_args()

    output = args.output.resolve()
    rendered = render_task_catalog(build_task_catalog(DEFAULT_OUTPUT.parent.resolve()))
    if args.check:
        if not output.is_file() or output.read_text(encoding="utf-8") != rendered:
            raise SystemExit(f"Task catalog is stale; run: uv run --all-packages {__file__}")
        return

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(rendered, encoding="utf-8")


if __name__ == "__main__":
    main()
