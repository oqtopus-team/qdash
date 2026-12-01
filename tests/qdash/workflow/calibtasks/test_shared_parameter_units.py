"""Guard every registered task against drifting from the shared parameter units.

``task_catalog.json`` lists output names only, so the guard reads the specs from the task
classes themselves.
"""

import qdash.workflow.calibtasks  # noqa: F401  # registers every backend's tasks
from qdash.common.parameters import SHARED_PARAMETERS
from qdash.workflow.calibtasks.base import BaseTask


def _registered_tasks() -> list[tuple[str, type[BaseTask]]]:
    return [
        (f"{backend}:{name}", task_class)
        for backend, tasks in sorted(BaseTask.registry.items())
        for name, task_class in sorted(tasks.items())
    ]


def test_registry_covers_both_backends() -> None:
    assert {"qubex", "fake"} <= set(BaseTask.registry)


def test_shared_outputs_declare_the_canonical_unit() -> None:
    mismatches = [
        f"{task}.{name}: {spec.unit!r} != {SHARED_PARAMETERS[name].unit!r}"
        for task, task_class in _registered_tasks()
        for name, spec in task_class.output_spec.items()
        if name in SHARED_PARAMETERS and spec.unit != SHARED_PARAMETERS[name].unit
    ]

    assert mismatches == []


def test_shared_coupling_outputs_use_the_coupling_role() -> None:
    mismatches = [
        f"{task}.{name}"
        for task, task_class in _registered_tasks()
        for name, spec in task_class.output_spec.items()
        if name in SHARED_PARAMETERS
        and SHARED_PARAMETERS[name].entity_type == "coupling"
        and spec.qid_role != "coupling"
    ]

    assert mismatches == []
