"""Fail when a real-backend pytest run skipped its suite instead of running it.

The ``real_backend`` tests of the emulator plugins call ``pytest.importorskip`` on their backend
library, so an environment where the library fails to install or import still exits 0 with
every test skipped. The real-emulator CI workflow runs pytest with ``--junitxml`` and this
script, which needs only the standard library, then requires that at least one test passed
and that no test skipped because a named backend library could not be imported.

Usage::

    python scripts/check_real_backend_junit.py report.xml --library qibocal --library qibolab
"""

from __future__ import annotations

import argparse
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("report", type=Path, help="the pytest --junitxml report")
    parser.add_argument(
        "--library",
        action="append",
        default=[],
        help="a backend library whose import must not have skipped a test; repeatable",
    )
    return parser.parse_args(argv)


def check(report: Path, libraries: list[str]) -> list[str]:
    """Return the problems found in ``report``; an empty list means the suite really ran."""
    root = ET.parse(report).getroot()
    cases = list(root.iter("testcase"))
    passed = 0
    problems: list[str] = []
    for case in cases:
        tags = {child.tag for child in case}
        skipped = case.find("skipped")
        if skipped is None:
            # pytest's exit status already reports a failure or an error.
            passed += not tags & {"failure", "error"}
            continue
        message = f"{skipped.get('message', '')} {skipped.text or ''}"
        if any(library in message for library in libraries):
            name = f"{case.get('classname', '')}::{case.get('name', '')}"
            problems.append(f"{name} skipped: {message.strip()}")
    if passed == 0:
        problems.append(f"no test passed out of {len(cases)} collected")
    return problems


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    problems = check(args.report, args.library)
    for problem in problems:
        print(f"FAIL {problem}", file=sys.stderr)
    if problems:
        print(
            "The real backend suite did not run; check the backend extra install.", file=sys.stderr
        )
        return 1
    print(f"The real backend suite ran: {args.report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
