"""Inspect the installed QDash plugins: ``python -m qdash.common.plugins {list,doctor}``.

``list`` prints the plugin setup and always exits 0. ``doctor`` prints the problems
:func:`~qdash.common.plugins.diagnostics.collect_plugin_diagnostics` finds and exits 1 when any
of them is an error. Both accept ``--json``; ``doctor --check-modules`` also checks that every
module a plugin or ``plugins.yaml`` names can be found, without importing it.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import TYPE_CHECKING

from qdash.common.plugins.diagnostics import (
    collect_plugin_diagnostics,
    format_plugin_doctor,
    format_plugin_list,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m qdash.common.plugins",
        description="Inspect the installed QDash plugins.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="List the plugin setup.")
    listing.add_argument("--json", action="store_true", help="Print the report as JSON.")
    doctor = commands.add_parser("doctor", help="Report plugin problems; exit 1 on an error.")
    doctor.add_argument("--json", action="store_true", help="Print the report as JSON.")
    doctor.add_argument(
        "--check-modules",
        action="store_true",
        help="Also check that every module a plugin or plugins.yaml names can be found.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command in ``argv`` (default: the process arguments) and return its exit code."""
    args = _parser().parse_args(argv)
    is_doctor = args.command == "doctor"
    report = collect_plugin_diagnostics(check_modules=is_doctor and args.check_modules)
    if args.json:
        sys.stdout.write(json.dumps(report.to_dict(), indent=2) + "\n")
    elif is_doctor:
        sys.stdout.write(format_plugin_doctor(report))
    else:
        sys.stdout.write(format_plugin_list(report))
    return 0 if not is_doctor or report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
