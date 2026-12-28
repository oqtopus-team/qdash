"""Core hands backends a read-only execution view and resolves capabilities instance-first."""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar
from unittest.mock import MagicMock

import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BackendCapability,
    BackendManifest,
    BackendSpec,
    BaseBackend,
    ExecutionConfigProtocol,
    PluginSpec,
    SharedResourceCapability,
)
from qdash.workflow.backends import adapters
from qdash.workflow.backends.adapters import (
    ExecutionConfigView,
    backend_shared_resource,
    resolve_backend_capability,
    to_execution_config_view,
)
from qdash.workflow.backends.factory import create_backend_for_execution
from qdash.workflow.engine.config import ExecutionConfig

if TYPE_CHECKING:
    from collections.abc import Mapping

FACTORY = "qdash.workflow.backends.factory.create_backend"
PROTOCOL_FIELDS = {
    "username",
    "chip_id",
    "calib_data_path",
    "execution_id",
    "project_id",
    "shared_data_dir",
}


@dataclass(frozen=True)
class PulseLibrary(BackendCapability):
    """A capability a lab defines for itself."""

    shapes: tuple[str, ...] = ("drag",)


@dataclass(frozen=True)
class Spectroscopy(BackendCapability):
    """A second, unrelated capability."""


class LabBackend(BaseBackend):
    name = "adapter_lab"

    def __init__(self, config: Mapping[str, Any]) -> None:
        self.config = config

    @override
    def connect(self) -> None:
        pass

    @override
    def get_instance(self) -> object:
        return object()


class RuntimeLabBackend(LabBackend):
    capabilities: ClassVar[tuple[BackendCapability, ...]] = (PulseLibrary(shapes=("gauss",)),)


def _config() -> ExecutionConfig:
    return ExecutionConfig(
        username="alice",
        chip_id="chip-1",
        qids=["0"],
        execution_id="exec-1",
        project_id="project-1",
        backend_name="adapter_lab",
    )


def _publish(monkeypatch: pytest.MonkeyPatch, manifest: BackendManifest) -> None:
    backend = BackendSpec(name="adapter_lab", adapter="pkg:Backend", manifest=manifest)
    spec = PluginSpec(
        id="adapter-lab",
        name="Adapter lab",
        version="1",
        sdk_api_version="1.0.0",
        backends=(backend,),
    )
    monkeypatch.setattr(adapters, "iter_backend_specs", lambda: ((spec, backend),))


def test_view_holds_only_the_protocol_fields() -> None:
    config = _config()

    view = to_execution_config_view(config)

    assert {field.name for field in dataclasses.fields(view)} == PROTOCOL_FIELDS
    assert view == ExecutionConfigView(
        username="alice",
        chip_id="chip-1",
        calib_data_path=config.calib_data_path,
        execution_id="exec-1",
        project_id="project-1",
        shared_data_dir=config.shared_data_dir,
    )
    assert view.shared_data_dir.endswith("/projects/project-1/chips/chip-1/shared")
    assert not hasattr(view, "mux_mapping")
    assert not hasattr(view, "default_run_parameters")


def test_view_is_immutable() -> None:
    view = to_execution_config_view(_config())

    with pytest.raises(dataclasses.FrozenInstanceError):
        view.chip_id = "chip-2"  # ty: ignore[invalid-assignment]


def test_view_satisfies_the_execution_config_protocol() -> None:
    view: ExecutionConfigProtocol = to_execution_config_view(_config())

    assert (view.username, view.execution_id, view.project_id) == ("alice", "exec-1", "project-1")


def test_execution_prepares_the_backend_with_the_view(monkeypatch: pytest.MonkeyPatch) -> None:
    config = _config()
    backend = MagicMock()
    monkeypatch.setattr(FACTORY, MagicMock(return_value=backend))

    create_backend_for_execution(config, "manager-1")

    [(view, manager)] = [call.args for call in backend.prepare_for_execution.call_args_list]
    assert isinstance(view, ExecutionConfigView)
    assert not isinstance(view, ExecutionConfig)
    assert view == to_execution_config_view(config)
    assert manager == "manager-1"


def test_runtime_capability_wins_over_the_manifest(monkeypatch: pytest.MonkeyPatch) -> None:
    _publish(
        monkeypatch,
        BackendManifest(name="adapter_lab", capabilities=(PulseLibrary(shapes=("square",)),)),
    )

    resolved = resolve_backend_capability(RuntimeLabBackend({}), PulseLibrary)

    assert resolved == PulseLibrary(shapes=("gauss",))


def test_manifest_capability_is_the_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    _publish(monkeypatch, BackendManifest(name="adapter_lab", capabilities=(Spectroscopy(),)))

    assert resolve_backend_capability(LabBackend({}), Spectroscopy) == Spectroscopy()
    assert resolve_backend_capability(RuntimeLabBackend({}), Spectroscopy) == Spectroscopy()


def test_missing_capability_resolves_to_none(monkeypatch: pytest.MonkeyPatch) -> None:
    _publish(monkeypatch, BackendManifest(name="adapter_lab"))

    assert resolve_backend_capability(LabBackend({}), PulseLibrary) is None


def test_backend_without_a_published_manifest_resolves_to_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(adapters, "iter_backend_specs", tuple)

    assert resolve_backend_capability(LabBackend({}), PulseLibrary) is None


@dataclass(frozen=True)
class InstrumentLease(SharedResourceCapability):
    """A lease subclass that adds a diagnostic field, as backends do."""

    instrument: str = "cluster-a"


class LeasingLabBackend(LabBackend):
    @override
    def get_capabilities(self) -> tuple[BackendCapability, ...]:
        return (
            *self.capabilities,
            InstrumentLease(resource_keys=("10.0.0.5",), mode="hardware", lock_timeout_s=30.0),
        )


def test_shared_resource_declared_on_the_instance(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adapters, "iter_backend_specs", tuple)

    lease = backend_shared_resource(LeasingLabBackend({}))

    assert lease == InstrumentLease(
        resource_keys=("10.0.0.5",), mode="hardware", lock_timeout_s=30.0
    )


def test_shared_resource_falls_back_to_the_manifest(monkeypatch: pytest.MonkeyPatch) -> None:
    manifest_lease = SharedResourceCapability(
        resource_keys=("rack-1",), lock_scope="session", cross_process=True
    )
    _publish(monkeypatch, BackendManifest(name="adapter_lab", capabilities=(manifest_lease,)))

    assert backend_shared_resource(LabBackend({})) == manifest_lease


def test_shared_resource_is_none_without_a_lease(monkeypatch: pytest.MonkeyPatch) -> None:
    _publish(monkeypatch, BackendManifest(name="adapter_lab", capabilities=(Spectroscopy(),)))

    assert backend_shared_resource(LabBackend({})) is None


def test_shared_resource_is_none_for_a_non_backend_session() -> None:
    assert backend_shared_resource(MagicMock()) is None
