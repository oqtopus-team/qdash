"""Import a flow template module by its short name, wherever the template ships.

A backend plugin ships its templates in its package and lists them through its manifest's
``flow_templates_dir_resolver``; core templates would live in ``qdash.workflow.templates``.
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
    """Return the template module ``name``, such as ``simple`` or ``qubex_emulator``.

    A name without an entry in ``PLUGIN_TEMPLATE_MODULES`` is a Qubex template.
    """
    return importlib.import_module(
        PLUGIN_TEMPLATE_MODULES.get(name, f"qdash_qubex.templates.{name}")
    )
