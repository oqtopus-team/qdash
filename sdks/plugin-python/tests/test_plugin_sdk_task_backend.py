"""A concrete task names its backend; intermediate task bases may leave it unset."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from qdash.plugin_sdk import BaseTask

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture(autouse=True)
def restore_registry() -> Iterator[None]:
    saved = {backend: dict(tasks) for backend, tasks in BaseTask.registry.items()}
    yield
    BaseTask.registry.clear()
    BaseTask.registry.update(saved)


def test_base_task_has_no_default_backend() -> None:
    assert BaseTask.backend == ""


def test_intermediate_base_without_backend_is_not_registered() -> None:
    before = {backend: dict(tasks) for backend, tasks in BaseTask.registry.items()}

    class IntermediateBase(BaseTask):
        name = ""

    assert IntermediateBase.backend == ""
    assert BaseTask.registry == before


def test_concrete_task_without_backend_is_rejected() -> None:
    with pytest.raises(ValueError, match="MyTask must define a non-empty 'backend'"):

        class MyTask(BaseTask):
            name = "MyTask"
            task_type = "qubit"


def test_concrete_task_with_non_string_backend_is_rejected() -> None:
    with pytest.raises(ValueError, match="must define a non-empty 'backend'"):

        class MyTask(BaseTask):
            name = "MyTask"
            backend = None  # ty: ignore[invalid-assignment]
            task_type = "qubit"


def test_concrete_task_registers_under_its_backend() -> None:
    class MyTask(BaseTask):
        name = "MyTask"
        backend = "my_backend"
        task_type = "qubit"

    assert BaseTask.registry["my_backend"]["MyTask"] is MyTask


def test_concrete_task_inherits_backend_from_its_base() -> None:
    class LabTask(BaseTask):
        name = ""
        backend = "lab_backend"

    class Probe(LabTask):
        name = "Probe"
        task_type = "qubit"

    assert BaseTask.registry["lab_backend"]["Probe"] is Probe
