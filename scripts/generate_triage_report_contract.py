"""Generate the triage report contract pi-qdash's submit tool reads.

The vocabularies, their definitions, and the bounds of a submitted triage report live in
``src/qdash/datamodel/triage_report.py``. This writes them, as
``triage_report_contract_payload()`` returns them, to
``packages/pi-qdash/extensions/tools/triage-report-contract.json``, so the tool never keeps a
copy of its own. ``--check`` fails when the file differs from a fresh generation.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from qdash.datamodel.triage_report import triage_report_contract_payload

OUTPUT = Path("packages/pi-qdash/extensions/tools/triage-report-contract.json")


def contract_text() -> str:
    """The contract as written to the file: indented JSON with a trailing newline."""
    return json.dumps(triage_report_contract_payload(), ensure_ascii=False, indent=2) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Fail when the file is stale")
    args = parser.parse_args()
    text = contract_text()
    if args.check:
        if not OUTPUT.is_file() or OUTPUT.read_text(encoding="utf-8") != text:
            sys.stderr.write(
                f"{OUTPUT} is stale; run `./scripts/generate.sh generate-triage-report-contract`\n"
            )
            return 1
        return 0
    OUTPUT.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
