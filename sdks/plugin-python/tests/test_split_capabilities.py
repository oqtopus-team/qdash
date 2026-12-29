"""Parameter export, configuration sync, and shared-resource leases are separate capabilities."""

from __future__ import annotations

from dataclasses import FrozenInstanceError, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BackendCapability,
    BaseBackend,
    ConfigSyncCapability,
    ParameterExportCapability,
    ParamsUpdater,
    SharedResourceCapability,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


_ROOT = Path("/config")


@dataclass(frozen=True)
class _RepoSync(ConfigSyncCapability):
    """Keeps one JSON file per chip, unlike the Qubex tree."""

    @property
    @override
    def config_root(self) -> Path | None:
        return _ROOT

    @override
    def files_for_sync(
        self,
        *,
        chip_id: str,
        file_type: str,
        project_id: str | None = None,
        username: str | None = None,
        file_names: Sequence[str] | None = None,
    ) -> tuple[Path, ...]:
        return (_ROOT / f"{chip_id}.json",) if file_type == "all_params" else ()


@dataclass(frozen=True)
class _NoUpdater(ParameterExportCapability):
    @override
    def create_params_updater(self, chip_id: str | None = None) -> ParamsUpdater | None:
        return None


@dataclass(frozen=True)
class _ClusterLease(SharedResourceCapability):
    """A plugin lease that keeps a diagnostic field of its own."""

    queue_timeout_s: float = 0.0


class _LabBackend(BaseBackend):
    name = "lab"
    capabilities: ClassVar[tuple[BackendCapability, ...]] = (_RepoSync(),)

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config

    @override
    def connect(self) -> None:
        pass

    @override
    def get_capabilities(self) -> tuple[BackendCapability, ...]:
        return (
            *self.capabilities,
            _NoUpdater(),
            _ClusterLease(
                resource_keys=("cluster/a",),
                mode="hardware",
                lock_scope="session",
                lock_timeout_s=30.0,
                cross_process=True,
                queue_timeout_s=5.0,
            ),
        )


def test_parameter_export_is_abstract() -> None:
    with pytest.raises(TypeError):
        ParameterExportCapability()  # ty: ignore[abstract-class-instantiation]


def test_config_sync_defaults_to_no_files_and_honors_supports_sync() -> None:
    default = ConfigSyncCapability()
    assert default.config_root is None
    assert default.synced_config_root() is None
    assert default.files_for_sync(chip_id="chip", file_type="all_params") == ()
    assert _RepoSync().synced_config_root() == _ROOT
    unsynced = _RepoSync(supports_sync=False)
    assert unsynced.config_root == _ROOT
    assert unsynced.synced_config_root() is None


def test_a_backend_selects_its_own_files_to_sync() -> None:
    sync = _LabBackend({}).get_capability(ConfigSyncCapability)
    assert sync is not None
    assert sync.files_for_sync(chip_id="chip", file_type="all_params") == (_ROOT / "chip.json",)
    assert sync.files_for_sync(chip_id="chip", file_type="calib_note") == ()


def test_export_and_sync_are_independent_capabilities() -> None:
    assert not issubclass(ParameterExportCapability, ConfigSyncCapability)
    assert not issubclass(ConfigSyncCapability, ParameterExportCapability)
    backend = _LabBackend({})
    assert isinstance(backend.get_capability(ConfigSyncCapability), _RepoSync)
    assert isinstance(backend.get_capability(ParameterExportCapability), _NoUpdater)


def test_shared_resource_defaults_describe_no_lease() -> None:
    lease = SharedResourceCapability()
    assert lease.resource_keys == ()
    assert lease.mode == ""
    assert lease.lock_scope == "execution"
    assert lease.lock_timeout_s == 0.0
    assert lease.cross_process is False
    with pytest.raises(FrozenInstanceError):
        lease.mode = "hardware"  # ty: ignore[invalid-assignment]


def test_a_plugin_lease_is_found_through_the_sdk_type() -> None:
    lease = _LabBackend({}).get_capability(SharedResourceCapability)
    assert isinstance(lease, _ClusterLease)
    assert lease.resource_keys == ("cluster/a",)
    assert lease.mode == "hardware"
    assert lease.lock_scope == "session"
    assert lease.lock_timeout_s == 30.0
    assert lease.cross_process is True
    assert lease.queue_timeout_s == 5.0
