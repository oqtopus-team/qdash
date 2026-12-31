"""ExecutionConfig: what an ExecutionRunner needs to run one Execution."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from qdash.common.config.plugins import get_default_backend
from qdash.plugin_sdk import SessionModeCapability
from qdash.workflow.backends.adapters import resolve_backend_class_capability
from qdash.workflow.backends.registry import backend_class
from qdash.workflow.execution.record.record import ExecutionRecord
from qdash.workflow.execution.task.inputs import snapshot_loader
from qdash.workflow.paths import get_path_resolver
from qdash.workflow.planning.task_parameters import normalize_default_run_parameters

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.common.mux_mapping import MuxMapping
    from qdash.workflow.execution.settings import RuntimeSettings
    from qdash.workflow.execution.task.inputs.snapshot_loader import SnapshotParameterLoader


@dataclass
class ExecutionConfig:
    """Configuration of one Execution, resolved before its runner starts.

    Attributes:
        username: Username for the session
        chip_id: Target chip ID
        qids: List of qubit IDs to calibrate
        execution_id: Unique execution identifier (e.g., "20240101-001")
        backend_name: Backend name: 'qubex', 'qubex_emulator', or a registered plugin backend.
            Omitted means the configured default backend, resolved when the
            config is created (``DEFAULT_BACKEND`` or ``plugins.yaml``).
        flow_name: Flow name for display
        tags: Tags for categorization
        note: Additional notes
        muxes: MUX IDs for system-level tasks
        project_id: Project ID for multi-tenancy
        enable_github_pull: Whether to pull config from GitHub
        enable_provenance_tracking: Whether to track data provenance for lineage
        connect_backend: Whether to connect hardware during session initialization
        configuration_mode: Control layout for the session. ``None`` leaves the
            choice to the backend; ``CalibrationRuntime`` fills in the backend's
            ``SessionModeCapability.default_mode`` so its workers inherit one value.
        backend_options: Backend-specific session settings. They reach the
            backend as ``backend_options`` in its session config, merged over
            the backend's deployment-level ``options`` in
            ``config/app/plugins.yaml``; top-level keys here override those
            defaults
        task_parameters: Task-scoped run parameters, input overrides, and
            ``update_calibration_parameters`` in the canonical form of
            :mod:`qdash.workflow.planning.task_parameters`
        default_run_parameters: Shared run fallbacks in the canonical form of
            :mod:`qdash.workflow.planning.task_parameters`.
        mux_mapping: The MUX membership the session planned this Execution with.
            The Qubex backend rejects a layout it cannot drive, and MUX result
            fan-out distributes to its members, so neither reads the chip
            topology again. A chip without a topology is pinned as the legacy
            mapping. None means no mapping was pinned: the Qubex backend
            resolves one before connecting, and a MUX-level task fails with
            ``MuxMappingError`` because fan-out never resolves the topology.
    """

    username: str
    chip_id: str
    qids: list[str]
    execution_id: str
    backend_name: str = field(default_factory=get_default_backend)
    flow_name: str | None = None
    tags: list[str] | None = None
    note: dict[str, Any] | None = None
    muxes: list[int] | None = None
    project_id: str | None = None
    enable_github_pull: bool = True
    enable_provenance_tracking: bool = True
    skip_execution: bool = False  # Isolated worker borrowing its step's Execution
    connect_backend: bool = True  # Parent may delegate all hardware work to isolated workers
    configuration_mode: str | None = None
    backend_options: dict[str, Any] = field(default_factory=dict)
    default_run_parameters: dict[str, Any] = field(
        default_factory=dict
    )  # Shared fallback run parameters for all tasks.
    task_parameters: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    mux_mapping: MuxMapping | None = None

    # Derived paths (computed after initialization)
    calib_data_path: str = field(default="", init=False)
    shared_data_dir: str = field(default="", init=False)

    def __post_init__(self) -> None:
        """Compute derived paths from execution_id."""
        self.default_run_parameters = normalize_default_run_parameters(self.default_run_parameters)
        if self.project_id is None or self.project_id == "":
            raise ValueError("project_id is required for calibration paths")
        resolver = get_path_resolver()
        self.shared_data_dir = str(resolver.shared_data_dir(self.project_id, self.chip_id))
        self.calib_data_path = str(
            resolver.execution_data_dir(self.project_id, self.chip_id, self.execution_id)
        )

        # Set default tags if not provided
        if self.tags is None:
            self.tags = [self.flow_name or "Python Flow Execution"]

        # Set default note if not provided
        if self.note is None:
            self.note = {}


logger = logging.getLogger(__name__)


def build_execution_config(
    settings: RuntimeSettings,
    *,
    qids: list[str],
    execution_id: str,
    note: dict[str, Any],
    worker: bool,
    connect_backend: bool,
    mux_mapping: MuxMapping | None,
    configuration_mode: str | None,
) -> ExecutionConfig:
    """The runner configuration for ``qids`` under ``settings``.

    ``configuration_mode`` overrides the ``default_mode`` of the backend's
    ``SessionModeCapability``; ``None`` keeps that default. A worker
    skips Execution creation because it borrows its owner's.
    """
    return ExecutionConfig(
        username=settings.username,
        chip_id=settings.chip_id,
        qids=qids,
        execution_id=execution_id,
        backend_name=settings.backend_name,
        flow_name=settings.flow_name,
        tags=settings.tags,
        note=note,
        project_id=settings.project_id,
        enable_github_pull=settings.github.pull,
        skip_execution=worker,
        connect_backend=connect_backend,
        default_run_parameters=settings.default_run_parameters,
        task_parameters=settings.task_defaults,
        mux_mapping=mux_mapping,
        configuration_mode=(
            configuration_mode
            if configuration_mode is not None
            else _default_configuration_mode(settings.backend_name)
        ),
    )


def _default_configuration_mode(backend_name: str | None) -> str | None:
    session_mode = resolve_backend_class_capability(
        backend_class(backend_name), SessionModeCapability
    )
    return None if session_mode is None else session_mode.default_mode


def build_snapshot_loader(settings: RuntimeSettings) -> SnapshotParameterLoader | None:
    """The parameter loader of a snapshot re-execution, or ``None`` for a normal run."""
    snapshot = settings.snapshot
    if not snapshot.active:
        return None
    loader = snapshot_loader.SnapshotParameterLoader(
        source_execution_id=snapshot.execution_id,
        project_id=settings.project_id,
        source_task_id=snapshot.task_id,
        snapshot_exempt_tasks=set(snapshot.exempt_tasks),
    )
    logger.info(
        "Created SnapshotParameterLoader for source_task_id=%s, source_execution_id=%s",
        snapshot.task_id,
        snapshot.execution_id,
    )
    return loader


def create_transform_record(
    settings: RuntimeSettings, *, execution_id: str, note: dict[str, Any]
) -> ExecutionRecord:
    """An unsaved, history-only Execution for a transform step: no backend or tasks."""
    name = settings.flow_name or "Python Flow Execution"
    return ExecutionRecord.create(
        username=settings.username,
        execution_id=execution_id,
        calib_data_path=str(
            get_path_resolver().execution_data_dir(
                settings.project_id, settings.chip_id, execution_id
            )
        ),
        chip_id=settings.chip_id,
        name=name,
        tags=settings.tags if settings.tags is not None else [name],
        note=note,
        project_id=settings.project_id,
    )
