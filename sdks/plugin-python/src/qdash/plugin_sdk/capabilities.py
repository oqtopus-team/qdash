"""Opt-in runtime capabilities a backend offers beyond the hardware-neutral ``BaseBackend``.

A backend lists the capabilities it offers in ``BaseBackend.capabilities``, or returns them
from ``BaseBackend.get_capabilities`` when they depend on the backend instance. QDash looks
each one up by type and skips the behavior when the backend offers none, so a minimal
backend implements none of them.

Subclass a capability and override its methods; a subclass may add dataclass fields, since
the base fields are keyword-only. The defaults describe a backend without the behavior: no
calibration note, no configuration repository, no parameter files, no control layout, no
pre-run check, no MUX constraint or wiring file, no shared lab resource, and no batch of
more than one target.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from typing_extensions import override

from qdash.plugin_sdk.batch_runner import _BATCH_MODES
from qdash.plugin_sdk.manifest import BackendCapability

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from qdash.plugin_sdk.batch_runner import BatchMode, BatchTargetKind
    from qdash.plugin_sdk.params_updater import ParamsUpdater
    from qdash.plugin_sdk.protocols import MuxMappingProtocol, TaskDescriptorProtocol

__all__ = [
    "BatchCapability",
    "BeforeTaskRunHook",
    "CalibrationNoteCapability",
    "ConfigSyncCapability",
    "DeferredCalibrationNoteCapability",
    "LockScope",
    "ParameterExportCapability",
    "SessionModeCapability",
    "SharedResourceCapability",
    "WiringCapability",
]


@dataclass(frozen=True)
class CalibrationNoteCapability(BackendCapability, ABC):
    """The backend keeps a calibration note that QDash asks it to update after each task.

    The backend owns the note: it creates the one an execution starts from in
    ``BaseBackend.prepare_for_execution``, and decides in :meth:`update_note` what a task
    publishes.
    """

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
        task: TaskDescriptorProtocol | None = None,
    ) -> None:
        """Publish the note entries a task wrote; ``qid`` limits them to one target.

        QDash calls it for every accepted and rejected result, also when the run does not
        update calibration parameters. ``task`` is the task that ran, so a backend can skip
        one whose own task base class opts out of the note.
        """


@dataclass(frozen=True)
class DeferredCalibrationNoteCapability(CalibrationNoteCapability, ABC):
    """A calibration note whose entries QDash can take from a task and publish later.

    A batched execution publishes a task's entries only once it accepted the result. It calls
    :meth:`extract_note` where the task ran, which may be a worker process, and
    :meth:`publish_note` on the backend of the process that runs the execution. Everywhere else
    :meth:`update_note` does both at once.

    A note maps a category to its entries by label, the shape
    ``CalibrationNoteStore.merge_master_note`` takes. QDash never publishes the entries of a
    result measured with an invalidated input. It reconnects the backend before the next batch,
    so ``BaseBackend.connect`` must start from the published note, not from what the last
    session left.
    """

    @abstractmethod
    def extract_note(
        self,
        *,
        chip_id: str,
        execution_id: str,
        project_id: str | None = None,
        qid: str | None = None,
        task: TaskDescriptorProtocol | None = None,
    ) -> Mapping[str, Any] | None:
        """The entries :meth:`update_note` would publish, or ``None`` for none.

        Reads the connected session and publishes nothing. The result is a picklable copy that
        later tasks do not change.
        """

    @abstractmethod
    def publish_note(
        self,
        *,
        note: Mapping[str, Any],
        username: str,
        chip_id: str,
        execution_id: str,
        project_id: str | None = None,
    ) -> None:
        """Publish what :meth:`extract_note` returned. The backend may not be connected."""

    def clear_note(
        self,
        *,
        parameter_names: Sequence[str],
        username: str,
        chip_id: str,
        execution_id: str,
        project_id: str | None = None,
        qid: str,
    ) -> None:
        """Remove the published entries that ``parameter_names`` of ``qid`` describe.

        QDash calls it for parameters it removed from the database because neither a refused
        result nor the value before it can be used. Notes of single tasks stay. The backend may
        not be connected. The default removes nothing.
        """

    @override
    def update_note(
        self,
        username: str,
        chip_id: str,
        calib_dir: str,
        execution_id: str,
        task_manager_id: str,
        project_id: str | None = None,
        qid: str | None = None,
        task: TaskDescriptorProtocol | None = None,
    ) -> None:
        """Extract the entries and publish them at once."""
        note = self.extract_note(
            chip_id=chip_id, execution_id=execution_id, project_id=project_id, qid=qid, task=task
        )
        if note is not None:
            self.publish_note(
                note=note,
                username=username,
                chip_id=chip_id,
                execution_id=execution_id,
                project_id=project_id,
            )


@dataclass(frozen=True)
class ParameterExportCapability(BackendCapability, ABC):
    """The backend writes accepted calibration outputs back to its own parameter files."""

    @abstractmethod
    def create_params_updater(self, chip_id: str | None = None) -> ParamsUpdater | None:
        """The writer for the backend's parameter files, or ``None`` if it has none.

        QDash may pull the configuration repository after creating the writer, so the writer
        reads parameter files when it is called, not when it is built.
        """


@dataclass(frozen=True)
class ConfigSyncCapability(BackendCapability):
    """The backend syncs configuration files with the GitHub configuration repository.

    QDash moves files between the repository and the checkout at :attr:`config_root`. Which
    files those are, and where they live below it, is up to the backend.

    Attributes:
        supports_sync: Whether runs on the backend may pull and push the configuration
            repository. A backend may declare a :attr:`config_root` and still set it to
            ``False``.
    """

    supports_sync: bool = field(default=True, kw_only=True)

    @property
    def config_root(self) -> Path | None:
        """The local checkout of the configuration repository, or ``None`` without one."""
        return None

    def synced_config_root(self) -> Path | None:
        """The checkout GitHub pull and push use, or ``None`` when the backend does not sync."""
        return self.config_root if self.supports_sync else None

    def files_for_sync(
        self,
        *,
        chip_id: str,
        file_type: str,
        project_id: str | None = None,
        username: str | None = None,
        file_names: Sequence[str] | None = None,
    ) -> tuple[Path, ...]:
        """Write any file the push needs and return the files of ``file_type`` to push.

        QDash follows symbolic links, pushes each file to its place below :attr:`config_root`,
        and refuses the push when one lies outside that checkout or has a name ``file_names``
        does not list. It checks only what this method returns, so check a destination before
        writing to it here. The default has no files.

        Args:
            chip_id: The chip whose files are pushed.
            file_type: What to push: ``"calib_note"`` for the calibration note or
                ``"all_params"`` for the chip's parameter files. Return an empty tuple for a
                type the backend does not keep.
            project_id: The project the calibration belongs to, when the run has one.
            username: The user the run belongs to.
            file_names: The only file names to push, or ``None`` for every file of the type.

        Returns:
            Absolute paths below :attr:`config_root`.

        Raises:
            FileNotFoundError: The files of ``file_type`` should exist but do not.
            ValueError: ``file_names`` holds a name that is not valid for ``file_type``.
        """
        return ()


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


@dataclass(frozen=True)
class BatchCapability(BackendCapability):
    """How many targets the backend measures in one batch, by kind, and which batches it
    forms without being asked.

    The backend's half of the batch bound: a task's ``BatchRunner.batch_spec`` (a
    ``BatchSpec``) bounds a batch further, and QDash takes the smaller bound. A backend
    without this capability runs one target per call. A step that sets ``batch`` decides
    for itself: ``true`` batches every call up to these bounds, ``false`` none. A step that
    leaves it unset batches a call only when its runner's mode is in
    :attr:`auto_batch_modes` and both bounds exceed one.

    Attributes:
        max_one_qubit_batch: The most qubits one batch of a one-qubit task holds.
        max_two_qubit_batch: The most couplings one batch of a two-qubit task holds.
        auto_batch_modes: The batch modes a step that leaves ``batch`` unset gets; empty
            batches nothing unasked.

    Raises:
        ValueError: A bound is below 1, or a mode is unknown.
    """

    max_one_qubit_batch: int = field(default=1, kw_only=True)
    max_two_qubit_batch: int = field(default=1, kw_only=True)
    auto_batch_modes: frozenset[BatchMode] = field(default=frozenset(), kw_only=True)

    def __post_init__(self) -> None:
        for name in ("max_one_qubit_batch", "max_two_qubit_batch"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                msg = f"BatchCapability.{name} must be an int of at least 1, got {value!r}"
                raise ValueError(msg)
        modes = frozenset(self.auto_batch_modes)
        unknown = sorted(str(mode) for mode in modes - _BATCH_MODES)
        if unknown:
            msg = f"BatchCapability.auto_batch_modes lists unknown modes {unknown}"
            raise ValueError(msg)
        object.__setattr__(self, "auto_batch_modes", modes)

    def max_targets_for(self, kind: BatchTargetKind) -> int:
        """The most targets of ``kind`` one batch holds: for ``"any"``, the larger bound."""
        if kind == "one_qubit":
            return self.max_one_qubit_batch
        if kind == "two_qubit":
            return self.max_two_qubit_batch
        return max(self.max_one_qubit_batch, self.max_two_qubit_batch)
