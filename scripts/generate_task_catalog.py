"""Generate the task catalogs that plugins ship with their bundled task packages.

The sources are the task packages that the installed backend manifests name in
``bundled_task_module``, such as ``qdash_qubex.tasks`` and ``qdash_qubex_emulator.tasks``.
They are parsed statically, never imported, and each backend's tasks are written to the
catalog file its manifest's ``bundled_task_catalog_resolver`` returns, inside the plugin.
``--source`` names the directory whose modules task constants may import from. The API
serves the bundled tasks from the written catalogs, so it never reads these sources at
runtime.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from qdash.api.lib.task_catalog import (
    TASK_CATALOG_VERSION,
    TaskCatalog,
    build_task_catalog,
    bundled_task_catalog_paths,
    bundled_task_directories,
    bundled_task_modules,
    render_task_catalog,
    task_inheritance,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = REPO_ROOT / "src/qdash/workflow/calibtasks"


def render_backend_catalogs(source: Path) -> dict[Path, str]:
    """Return the rendered catalog of each bundled backend, keyed by the file it belongs in.

    Raises
    ------
    SystemExit
        If a bundled task package or its catalog path cannot be located, or ``source``
        holds a backend directory that no plugin ships a catalog for.

    """
    modules = bundled_task_modules()
    packages = bundled_task_directories()
    outputs = bundled_task_catalog_paths()
    missing = sorted(modules.keys() - packages.keys())
    if not modules or missing:
        listed = ", ".join(modules[backend] for backend in missing) or "of the workspace plugins"
        raise SystemExit(
            f"Cannot locate the bundled task packages {listed}; run this script with "
            "`uv run --all-packages`"
        )
    catalog = build_task_catalog(source, packages, task_inheritance())
    unowned = sorted(catalog["backends"].keys() - outputs.keys())
    if unowned:
        raise SystemExit(
            f"No plugin ships a task catalog for the backends {unowned}; set the manifest's "
            "bundled_task_module and bundled_task_catalog_resolver"
        )
    rendered: dict[Path, str] = {}
    for backend, tasks in catalog["backends"].items():
        document: TaskCatalog = {"version": TASK_CATALOG_VERSION, "backends": {backend: tasks}}
        rendered[outputs[backend].resolve()] = render_task_catalog(document)
    return rendered


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument(
        "--check",
        action="store_true",
        help="fail when a shipped catalog differs from generated metadata",
    )
    args = parser.parse_args()

    rendered = render_backend_catalogs(args.source.resolve())
    if args.check:
        stale = sorted(
            str(path)
            for path, text in rendered.items()
            if not path.is_file() or path.read_text(encoding="utf-8") != text
        )
        if stale:
            raise SystemExit(
                f"Task catalogs {', '.join(stale)} are stale; "
                "run: ./scripts/generate.sh generate-task-catalog"
            )
        return

    for path, text in rendered.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
