"""The ``qdash.plugins`` spec of ``qdash-qm``.

This module imports only the plugin SDK and :mod:`qdash_qm.manifest`. The manifest declares no
API-side capabilities, so the API treats the backend as database-only; it contributes the
backend's flow template to the Workflow Editor. The worker imports the adapter and the task
package the spec names only when it builds the backend and loads its tasks, and the API imports
the task package only when it lists the tasks of the declared catalog.
"""

from __future__ import annotations

from dataclasses import fields
from typing import Final

from qdash.plugin_sdk import BackendSpec, PluginSpec, SchedulerSpec
from qdash_qm.manifest import MANIFEST

__all__ = ["PLUGIN", "REQUIRED_SDK_API_VERSION"]

_PLANNERS: Final = (("qm-cluster", "qdash_qm.schedulers:QMTargetPlanner"),)
"""The Workflow Core V2 target planner, imported only when a step asks for it."""


def _target_planners(
    spec: type[SchedulerSpec], planners: tuple[tuple[str, str], ...]
) -> tuple[SchedulerSpec, ...]:
    """The ``SchedulerSpec`` of each ``(name, target)`` planner, declared a target planner;
    none on a plugin SDK whose ``SchedulerSpec`` has no ``kind`` yet (the 1.3.0 contract this
    plugin requires), so the plugin and its backend still load there."""
    if "kind" not in {field.name for field in fields(spec)}:
        return ()
    return tuple(spec(name=name, target=target, kind="target_planner") for name, target in planners)


REQUIRED_SDK_API_VERSION: Final[str] = "1.3.0"
"""The ``qdash-plugin-sdk`` contract this plugin was built against, as a literal.

Raise it only when the plugin adopts a newer contract. Its backends and manifests inherit it.
"""

PLUGIN: Final = PluginSpec(
    id="qm",
    name="QDash Quantum Machines backend",
    version="0.0.1",
    sdk_api_version=REQUIRED_SDK_API_VERSION,
    description=(
        "Runs native QUA calibration programs on a shared Quantum Machines cluster described "
        "by QuAM state and wiring (experimental)."
    ),
    backends=(
        BackendSpec(
            name="qm",
            adapter="qdash_qm.backend:QMBackend",
            manifest=MANIFEST,
            task_modules=("qdash_qm.tasks",),
            task_catalog="qdash_qm.tasks:TASK_CATALOG",
        ),
    ),
    schedulers=_target_planners(SchedulerSpec, _PLANNERS),
)
