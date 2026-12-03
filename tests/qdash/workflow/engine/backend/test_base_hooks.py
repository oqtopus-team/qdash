"""Tests for the default lifecycle hooks of BaseBackend and the bundled backends."""

from types import SimpleNamespace
from typing import Any, cast

import pytest
from typing_extensions import override

from qdash.workflow.engine.backend.base import BaseBackend
from qdash.workflow.engine.backend.fake import FakeBackend
from qdash.workflow.engine.backend.qubex import QubexBackend
from qdash.workflow.engine.backend.qubex.params_updater import QubexParamsUpdater


class _MinimalBackend(BaseBackend):
    name = "minimal"

    @override
    def connect(self) -> None:
        pass

    @override
    def disconnect(self) -> None:
        pass

    @property
    @override
    def is_connected(self) -> bool:
        return False

    @override
    def version(self) -> str:
        return "0"

    @override
    def get_instance(self) -> object:
        return object()


def _task(backend: str) -> Any:
    return cast("Any", SimpleNamespace(backend=backend))


def test_base_backend_accepts_only_its_own_tasks_by_default() -> None:
    backend = _MinimalBackend()

    assert backend.accepts_task(_task("minimal"))
    assert not backend.accepts_task(_task("qubex"))


def test_base_backend_has_no_params_updater_and_no_op_preparation() -> None:
    backend = _MinimalBackend()

    assert backend.create_params_updater("chip-1") is None
    backend.prepare_for_execution(cast("Any", None), "manager-1")


@pytest.mark.parametrize("backend_class", [QubexBackend, FakeBackend])
@pytest.mark.parametrize(
    ("task_backend", "accepted"), [("qubex", True), ("fake", True), ("x", False)]
)
def test_qubex_compatible_backends_accept_qubex_and_fake_tasks(
    backend_class: type[BaseBackend], task_backend: str, accepted: bool
) -> None:
    backend = cast("Any", backend_class)({"chip_id": "chip-1"})

    assert backend.accepts_task(_task(task_backend)) is accepted


@pytest.mark.parametrize("backend_class", [QubexBackend, FakeBackend])
def test_qubex_compatible_backends_write_qubex_params(backend_class: type[BaseBackend]) -> None:
    backend = cast("Any", backend_class)({"chip_id": "chip-1"})

    assert isinstance(backend.create_params_updater("chip-1"), QubexParamsUpdater)
