"""The ``qdash.plugins`` spec of ``qdash-qubex``.

This module imports only the plugin SDK and :mod:`qdash_qubex.manifest`, so the API reads
the spec without the backend adapter or the ``qubex`` library. The worker imports the adapter
and the task package that the spec names when it builds the backend and loads its tasks.
"""

from __future__ import annotations

from dataclasses import fields
from typing import Final

from qdash.plugin_sdk import BackendSpec, PluginSpec, SchedulerSpec
from qdash_qubex.manifest import MANIFEST

__all__ = ["PLUGIN", "REQUIRED_SDK_API_VERSION"]

_PLANNERS: Final = (
    ("qubex-cr", "qdash_qubex.schedulers:QubexCRTargetPlanner"),
    ("qubex-local-slot", "qdash_qubex.schedulers:QubexLocalSlotTargetPlanner"),
    ("qubex-checkerboard", "qdash_qubex.schedulers:QubexCheckerboardTargetPlanner"),
)
"""The Workflow Core V2 target planners, imported only when a step asks for one."""


def _target_planners(
    spec: type[SchedulerSpec], planners: tuple[tuple[str, str], ...]
) -> tuple[SchedulerSpec, ...]:
    """The ``SchedulerSpec`` of each ``(name, target)`` planner, declared a target planner;
    none on a plugin SDK whose ``SchedulerSpec`` has no ``kind`` yet, so the plugin and its
    backend still load there."""
    if "kind" not in {field.name for field in fields(spec)}:
        return ()
    return tuple(spec(name=name, target=target, kind="target_planner") for name, target in planners)


REQUIRED_SDK_API_VERSION: Final[str] = "1.5.0"
"""The ``qdash-plugin-sdk`` contract this plugin was built against, as a literal.

Raise it only when the plugin adopts a newer contract. Its backends and manifests inherit it.
"""

PLUGIN: Final = PluginSpec(
    id="qubex",
    name="QDash Qubex backend",
    version="0.1.0",
    sdk_api_version=REQUIRED_SDK_API_VERSION,
    description="Runs the Qubex calibration tasks on hardware driven by the Qubex library.",
    # The workflow settings an operator sets in config.d/plugins/qubex.yaml.
    config_schema="qdash_qubex.config.plugin_config:QubexPluginConfig",
    backends=(
        BackendSpec(
            name="qubex",
            adapter="qdash_qubex.backend:QubexBackend",
            manifest=MANIFEST,
            task_modules=("qdash_qubex.tasks",),
        ),
    ),
    schedulers=_target_planners(SchedulerSpec, _PLANNERS),
)
