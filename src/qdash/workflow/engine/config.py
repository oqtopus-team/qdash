"""Calibration configuration for workflows."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from qdash.common.config.plugins import get_default_backend
from qdash.workflow.engine.task_parameters import normalize_default_run_parameters
from qdash.workflow.paths import get_path_resolver

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.common.mux_mapping import MuxMapping
    from qdash.plugin_sdk import BaseTask


@dataclass
class CalibConfig:
    """Configuration for a calibration session.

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
            choice to the backend; ``ExecutionRuntime`` fills in the backend's
            ``SessionModeCapability.default_mode`` so its workers inherit one value.
        backend_options: Backend-specific session settings. They reach the
            backend as ``backend_options`` in its session config, merged over
            the backend's deployment-level ``options`` in
            ``config/app/plugins.yaml``; top-level keys here override those
            defaults
        task_parameters: Task-scoped run parameters, input overrides, and
            ``update_calibration_parameters`` in the canonical form of
            :mod:`qdash.workflow.engine.task_parameters`
        default_run_parameters: Shared run fallbacks in the canonical form of
            :mod:`qdash.workflow.engine.task_parameters`.
        mux_mapping: The MUX membership the session planned this Execution with.
            The Qubex backend rejects a layout it cannot drive, and MUX result
            fan-out distributes to its members, so neither reads the chip
            topology again. A chip without a topology is pinned as the legacy
            mapping. None means no mapping was pinned: the Qubex backend
            resolves one before connecting, and a MUX-level task fails with
            ``MuxMappingError`` because fan-out never resolves the topology.
        project_tasks: The classes of the tasks the project defines, by name. They are not
            in ``BaseTask.registry``; task lookups consult them before the installed tasks.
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
    # Kept for API compatibility; a rejected or failed-R² result never updates backend params.
    force_update_params: bool = False
    configuration_mode: str | None = None
    backend_options: dict[str, Any] = field(default_factory=dict)
    default_run_parameters: dict[str, Any] = field(
        default_factory=dict
    )  # Shared fallback run parameters for all tasks.
    task_parameters: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    mux_mapping: MuxMapping | None = None
    project_tasks: Mapping[str, type[BaseTask]] = field(default_factory=dict)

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
