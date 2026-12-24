"""Opt-in runtime capabilities a backend offers beyond the hardware-neutral ``BaseBackend``.

A backend lists the capabilities it offers in ``BaseBackend.capabilities``, or returns them
from ``BaseBackend.get_capabilities`` when they depend on the backend instance. QDash looks
each one up by type and skips the behavior when the backend offers none, so a minimal
backend implements none of them.

Subclass a capability and override its methods; a subclass may add dataclass fields, since
the base fields are keyword-only. The defaults describe a backend without the behavior: no
calibration note, no configuration repository, no parameter files, no control layout, no
pre-run check, no MUX constraint or wiring file, and no shared lab resource.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from qdash.plugin_sdk.manifest import BackendCapability

if TYPE_CHECKING:
    from pathlib import Path

    from qdash.plugin_sdk.backend import ConfigRepositoryLayout
    from qdash.plugin_sdk.params_updater import ParamsUpdater
    from qdash.plugin_sdk.protocols import MuxMappingProtocol

__all__ = [
    "BeforeTaskRunHook",
    "CalibrationNoteCapability",
    "ConfigSyncCapability",
    "LockScope",
    "ParameterExportCapability",
    "SessionModeCapability",
    "SharedResourceCapability",
    "WiringCapability",
]


@dataclass(frozen=True)
class CalibrationNoteCapability(BackendCapability, ABC):
    """The backend keeps a calibration note that QDash saves and updates during a run."""

    @abstractmethod
    def save_note(
        self,
        username: str,
        chip_id: str,
        calib_dir: str,
        execution_id: str,
        task_manager_id: str,
        project_id: str | None = None,
    ) -> None:
        """Save the calibration note an execution starts from."""

    @abstractmethod
    def update_note(
        self,
        username: str,
        chip_id: str,
        calib_dir: str,
        execution_id: str,
        task_manager_id: str,
        project_id: str | None = None,
        qid: str | None = None,
    ) -> None:
        """Publish the note entries a task wrote; ``qid`` limits them to one target."""


@dataclass(frozen=True)
class ParameterExportCapability(BackendCapability, ABC):
    """The backend writes accepted calibration outputs back to its own parameter files."""

    @abstractmethod
    def create_params_updater(self, chip_id: str | None = None) -> ParamsUpdater | None:
        """The writer for the backend's parameter files, or ``None`` if it has none."""


@dataclass(frozen=True)
class ConfigSyncCapability(BackendCapability):
    """The backend syncs configuration files with the GitHub configuration repository.

    Attributes:
        supports_sync: Whether runs on the backend may pull and push the configuration
            repository. A backend may declare a :attr:`layout` and still set it to ``False``.
    """

    supports_sync: bool = field(default=True, kw_only=True)

    @property
    def layout(self) -> ConfigRepositoryLayout | None:
        """Files the backend syncs with the configuration repository, or ``None``."""
        return None

    def synced_layout(self) -> ConfigRepositoryLayout | None:
        """The layout GitHub pull and push use, or ``None`` when the backend does not sync."""
        return self.layout if self.supports_sync else None


@dataclass(frozen=True)
class SessionModeCapability(BackendCapability):
    """The backend session runs in one of several control layouts."""

    @property
    def default_mode(self) -> str | None:
        """Layout a session uses when the run sets none; ``None`` keeps the backend's."""
        return None

    def task_mode(self, task_name: str) -> str | None:
        """Layout a single-task run of ``task_name`` needs, or ``None`` for any."""
        return None


@dataclass(frozen=True)
class BeforeTaskRunHook(BackendCapability, ABC):
    """The backend checks each task just before it measures."""

    @abstractmethod
    def before_task_run(self, task_name: str, qid: str) -> None:
        """Run just before task ``task_name`` measures ``qid``; raise to refuse the run."""


@dataclass(frozen=True)
class WiringCapability(BackendCapability):
    """The backend reads a wiring file and may drive only some MUX layouts.

    Attributes:
        requires_mux_mapping: Whether an execution needs a resolvable chip topology that
            passes :meth:`validate_mux_mapping` before it reserves hardware. Without it, an
            unusable topology only disables MUX-level scheduling.
    """

    requires_mux_mapping: bool = field(default=False, kw_only=True)

    def validate_mux_mapping(self, mapping: MuxMappingProtocol) -> None:
        """Raise ``MuxMappingError`` if the backend cannot drive ``mapping``.

        ``mapping`` is QDash's ``qdash.common.mux_mapping.MuxMapping``. The default accepts
        any valid mapping.
        """

    def wiring_config_path(self, chip_id: str) -> Path | None:
        """The chip's ``wiring.yaml`` for the schedulers, or ``None`` without one."""
        return None

    def resource_wiring_path(self, chip_id: str) -> Path | None:
        """The chip's ``wiring.yaml`` that execution locks read, or ``None`` without one.

        Without one, a run with MUX targets claims the whole chip. The API's
        ``BackendManifest.wiring_path`` must resolve the same file for the backend,
        because the API reserves the scope a run on it later claims.
        """
        return None


LockScope = Literal["execution", "session"]
"""How long a backend holds its shared-resource lease: one execution or a whole session."""


@dataclass(frozen=True)
class SharedResourceCapability(BackendCapability):
    """The backend coordinates access to shared lab resources through a lease.

    Core and operators read these fields to report which physical resources a backend
    claims; the backend itself acquires and releases the lease. A subclass may add
    diagnostic fields of its own.

    Attributes:
        resource_keys: Stable keys of the physical resources the backend leases, such as an
            instrument address. Empty when the backend leases nothing.
        mode: The backend's run mode, such as ``"hardware"``, or empty when it has one mode.
        lock_scope: Whether the lease covers one execution or a whole backend session.
        lock_timeout_s: Longest wait for the lease, in seconds; ``0.0`` when the backend
            does not report one.
        cross_process: Whether the lease excludes other processes on the host, not only
            other threads in this one.
    """

    resource_keys: tuple[str, ...] = field(default=(), kw_only=True)
    mode: str = field(default="", kw_only=True)
    lock_scope: LockScope = field(default="execution", kw_only=True)
    lock_timeout_s: float = field(default=0.0, kw_only=True)
    cross_process: bool = field(default=False, kw_only=True)
