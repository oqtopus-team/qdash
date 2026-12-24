"""The ``qubex_emulator`` backend stays in step with the qubex task set.

The backend runs the qubex task implementations on a simulator. These tests fail when
``config/app/plugins.yaml`` lists an emulator task that qubex no longer defines, when a stale
emulator implementation shadows a qubex task, or when the default emulator calibration chain
can no longer resolve the inputs its tasks require from the tasks before them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.common.config.plugins import get_tasks
from qdash.plugin_sdk import BaseTask
from qdash.workflow.calibtasks import ensure_backend_tasks_loaded
from qdash_qubex_emulator.templates.qubex_emulator import QUBEX_EMULATOR_CALIBRATION_TASKS

CHAIN = [call.name for call in QUBEX_EMULATOR_CALIBRATION_TASKS]

if TYPE_CHECKING:
    from qdash.plugin_sdk import InputParameterSpec

# Tasks the emulator package implements itself; everything else must be the qubex class.
EMULATOR_ONLY_TASKS = {"QubexEmulatorBringUp"}


def _registries() -> tuple[dict[str, type[BaseTask]], dict[str, type[BaseTask]]]:
    ensure_backend_tasks_loaded("qubex_emulator")
    return BaseTask.registry["qubex_emulator"], BaseTask.registry["qubex"]


def _required_names(spec: InputParameterSpec, key: str) -> set[str]:
    """Database names that satisfy one declared input."""
    return {spec.parameter_name or key, *spec.parameter_aliases, *spec.fallback_parameter_names}


def test_every_configured_emulator_task_is_the_qubex_implementation_or_a_declared_seed() -> None:
    emulator, qubex = _registries()
    for task_name in get_tasks("qubex_emulator"):
        assert task_name in emulator, (
            f"{task_name} is listed for the qubex_emulator backend but not registered"
        )
        if task_name in EMULATOR_ONLY_TASKS:
            assert task_name not in qubex, f"{task_name} must not shadow a qubex task"
        else:
            assert emulator[task_name] is qubex[task_name], (
                f"{task_name} on the qubex_emulator backend must be the qubex class, not a copy"
            )


def test_emulator_registry_holds_exactly_the_configured_tasks() -> None:
    emulator, _ = _registries()
    assert set(emulator) == set(get_tasks("qubex_emulator"))


def test_emulator_only_tasks_are_listed_for_the_backend() -> None:
    assert set(get_tasks("qubex_emulator")) >= EMULATOR_ONLY_TASKS


def test_template_default_chain_is_available_on_the_backend() -> None:
    assert set(CHAIN) <= set(get_tasks("qubex_emulator"))
    assert CHAIN[0] == "QubexEmulatorBringUp"


def test_default_chain_resolves_every_required_input_from_earlier_tasks() -> None:
    """A fresh emulator project has no stored values: each task's required inputs must come from
    the outputs of the tasks before it (through the declared aliases and fallbacks)."""
    emulator, _ = _registries()
    available: set[str] = set()
    for task_name in CHAIN:
        task_cls = emulator[task_name]
        for key, spec in task_cls.input_spec.items():
            if spec.resolution != "database_required":
                continue
            assert _required_names(spec, key) & available, (
                f"{task_name} requires '{key}', which no earlier task in {CHAIN} produces"
            )
        available |= set(task_cls.output_spec)


def test_bring_up_seeds_what_the_first_qubex_task_requires() -> None:
    emulator, _ = _registries()
    seeded = set(emulator["QubexEmulatorBringUp"].output_spec)
    first_qubex = emulator[CHAIN[1]]
    for key, spec in first_qubex.input_spec.items():
        if spec.resolution == "database_required":
            assert _required_names(spec, key) & seeded, (
                f"QubexEmulatorBringUp does not seed '{key}'"
            )
