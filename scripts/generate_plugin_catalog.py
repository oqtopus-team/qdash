"""Generate the offline plugin catalog and its JSON Schema from checkout manifests."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from qdash.common.plugins.catalog import Catalog, load_catalog

REPO_ROOT = Path(__file__).resolve().parents[1]
CATALOG_DIR = REPO_ROOT / "src/qdash/common/plugins/catalog"


def main() -> int:
    """Regenerate the bundled JSON and its schema, or check both without writing."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    snapshot = load_catalog(REPO_ROOT)
    outputs = {
        "plugins.json": snapshot.model_dump(mode="json"),
        "schema.json": Catalog.model_json_schema(),
    }
    for name, data in outputs.items():
        path = CATALOG_DIR / name
        content = json.dumps(data, indent=2, sort_keys=True) + "\n"
        if args.check:
            if not path.is_file() or path.read_text(encoding="utf-8") != content:
                sys.stderr.write(
                    f"{name} is stale. Run uv run scripts/generate_plugin_catalog.py\n"
                )
                return 1
        else:
            path.write_text(content, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
