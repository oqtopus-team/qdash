"""The API-side behavior of the ``qibocal_emulator`` backend.

``qdash-qibocal-emulator`` publishes :data:`MANIFEST` in its ``qdash.plugins`` spec. The API
reads it without importing the backend adapter, the task package, Qibocal, or Qibolab, so this
module imports only the standard library and the plugin SDK.

The manifest declares no capabilities, so the backend stays database-only: no configuration
tree, no parameter YAML write-back, and no wiring file. It only names the plugin's sources and
the flow templates the Workflow Editor offers for the backend.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from qdash.plugin_sdk import BackendManifest

FLOW_TEMPLATES_DIR: Final = Path(__file__).resolve().parent / "templates"
"""The emulator's flow templates and their ``templates.json`` index."""


def flow_templates_dir() -> Path:
    """Return the directory of the flow templates this backend contributes."""
    return FLOW_TEMPLATES_DIR


MANIFEST: Final = BackendManifest(
    name="qibocal_emulator",
    label="Qibocal emulator",
    source_dependencies=("qdash_qibocal_emulator",),
    # No bundled_task_module: the API keeps reading the tasks from their sources, which needs
    # no generated task catalog.
    flow_templates_dir_resolver=flow_templates_dir,
    capabilities=(),
)
"""Manifest of the ``qibocal_emulator`` backend: database-only, with its own flow template."""

__all__ = ["FLOW_TEMPLATES_DIR", "MANIFEST", "flow_templates_dir"]
