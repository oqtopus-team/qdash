"""Import a flow template module by its short name, wherever the template ships.

Core templates live in ``qdash.workflow.templates``; a backend plugin ships its own in its
package and lists them through its manifest's ``flow_templates_dir_resolver``.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from types import ModuleType

PLUGIN_TEMPLATE_MODULES: Final[dict[str, str]] = {
    "qubex_emulator": "qdash_qubex_emulator.templates.qubex_emulator",
}


def import_template(name: str) -> ModuleType:
    """Return the template module ``name``, such as ``simple`` or ``qubex_emulator``."""
    return importlib.import_module(
        PLUGIN_TEMPLATE_MODULES.get(name, f"qdash.workflow.templates.{name}")
    )
