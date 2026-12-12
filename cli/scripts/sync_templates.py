"""Copy deploy/compose.yaml and deploy/.env.example into the qdash_cli package.

Run from anywhere: ``uv run python cli/scripts/sync_templates.py``. With ``--check`` it
changes nothing and exits 1 when a bundled copy differs from deploy/.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

CLI_ROOT = Path(__file__).resolve().parents[1]
DEPLOY = CLI_ROOT.parent / "deploy"
TEMPLATES = CLI_ROOT / "src" / "qdash_cli" / "templates"
SOURCES = {
    "compose.yaml": DEPLOY / "compose.yaml",
    "env.example": DEPLOY / ".env.example",
}


def main() -> int:
    """Sync or check the bundled templates and return the exit status."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="report drift without writing")
    args = parser.parse_args()
    stale: list[str] = []
    for name, source in SOURCES.items():
        target = TEMPLATES / name
        content = source.read_text(encoding="utf-8")
        if target.is_file() and target.read_text(encoding="utf-8") == content:
            continue
        stale.append(name)
        if not args.check:
            target.write_text(content, encoding="utf-8")
    if args.check and stale:
        sys.stderr.write(f"out of date: {', '.join(stale)}; run cli/scripts/sync_templates.py\n")
        return 1
    sys.stdout.write(f"{'updated' if stale else 'up to date'}: {', '.join(SOURCES)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
