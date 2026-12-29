"""A concrete task names its backend; intermediate task bases may leave it unset."""

from __future__ import annotations

import pytest

from qdash.plugin_sdk import BaseTask


def test_base_task_has_no_default_backend() -> None:
    assert BaseTask.backend == ""


def test_intermediate_base_may_leave_the_backend_unset() -> None:
    class IntermediateBase(BaseTask):
        name = ""

    assert IntermediateBase.backend == ""


def test_concrete_task_without_backend_is_rejected() -> None:
    with pytest.raises(ValueError, match="MyTask must define a non-empty 'backend'"):
        type("MyTask", (BaseTask,), {"name": "MyTask", "task_type": "qubit"})


def test_concrete_task_with_non_string_backend_is_rejected() -> None:
    with pytest.raises(ValueError, match="must define a non-empty 'backend'"):
        type("MyTask", (BaseTask,), {"name": "MyTask", "backend": None, "task_type": "qubit"})


@pytest.mark.parametrize("name", [["MyTask"], None, False, 0, [], {}])
def test_a_name_that_is_not_a_string_is_rejected(name: object) -> None:
    with pytest.raises(ValueError, match=r"MyTask must define its 'name' .* as a string"):
        type("MyTask", (BaseTask,), {"name": name, "backend": "lab", "task_type": "qubit"})


def test_defining_a_task_registers_it_nowhere() -> None:
    before = dict(vars(BaseTask))

    class MyTask(BaseTask):
        name = "MyTask"
        backend = "my_backend"
        task_type = "qubit"

    assert MyTask.backend == "my_backend"
    assert (
        vars(BaseTask).items()
        >= {name: value for name, value in before.items() if not name.startswith("_abc")}.items()
    )
    assert not hasattr(BaseTask, "registry")


def test_concrete_task_inherits_backend_from_its_base() -> None:
    class LabTask(BaseTask):
        name = ""
        backend = "lab_backend"

    class Probe(LabTask):
        name = "Probe"
        task_type = "qubit"

    assert Probe.backend == "lab_backend"
