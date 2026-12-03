"""Internal execution runtime: one Execution's lifecycle, hardware and task execution.

``ExecutionRuntime`` is what steps, strategies and workers operate on. It is not a
calibration session: a persistent ``CalibrationSession`` groups runs and holds no
hardware, while a runtime exists for one run, owns its Executions, reservation and
backend connection, and is gone when the run ends. Workflows do not create it:
``CalibrationSession.run`` (and the legacy ``CalibService.run``) and the system flows
build it from typed
:class:`~qdash.workflow.service._internal.settings.SessionSettings`, and an
isolated worker builds it from the :class:`WorkerSpec` its owner hands over.

A session has one of two roles:

- ``SessionRole.OWNER`` creates, starts and closes its Execution and holds the
  hardware reservation (for a pipeline, across all of its steps).
- ``SessionRole.WORKER`` borrows its owner's Execution and reservation. It never
  claims an API-scheduled execution, takes or releases the lock, records a
  terminal status, updates chip history or talks to GitHub.

Every owned Execution is opened and closed by :meth:`ExecutionRuntime.owned_execution`
(a calibration step: backend, tasks, calibration publication) or
:meth:`ExecutionRuntime.transform_execution` (a transform step: history only, no
backend, no tasks, nothing published). Both record success, failure or
cancellation, or leave the Execution open for the Prefect terminal hooks after an
external termination signal. Pipelines are driven by :mod:`.pipeline`; Execution
configuration, calib data access, reservation, topology, task finalization and
publication live in the sibling modules of this package.
"""

from __future__ import annotations

import contextlib
import enum
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping, Sequence

    from qdash.common.execution_resources import ExecutionResourceScope
    from qdash.common.mux_mapping import MuxMapping
    from qdash.datamodel.task_invocation import TaskInvocation
    from qdash.datamodel.task_settings import TaskSettingsDict
    from qdash.repository import MongoExecutionRepository
    from qdash.repository.protocols import (
        ExecutionCounterRepository,
        ExecutionLockRepository,
    )
    from qdash.workflow.engine.backend.base import BaseBackend
    from qdash.workflow.engine.execution.service import ExecutionService
    from qdash.workflow.engine.orchestrator import BatchTaskRunResults, TaskRunResult
    from qdash.workflow.engine.task.context import TaskContext
    from qdash.workflow.service._internal.types import (
        CalibrationPlanDict,
        GitHubPushResultsDict,
        HardwareReservationNoteDict,
        PipelineResultsDict,
    )
    from qdash.workflow.service.plan_approval import ApprovedPlanCheck
    from qdash.workflow.service.steps import Step
    from qdash.workflow.service.targets import Target

from prefect import get_run_logger
from typing_extensions import override

from qdash.common.mux_mapping import MuxMappingSnapshot
from qdash.workflow.engine import CalibOrchestrator
from qdash.workflow.engine.task_parameters import (
    INPUT,
    RUN,
    merge_task_parameters,
    normalize_task_settings,
    validate_task_names,
)
from qdash.workflow.service._internal.lifecycle import (
    is_cancellation,
    is_external_termination,
)
from qdash.workflow.service._internal.runtime import pipeline
from qdash.workflow.service._internal.runtime.execution_config import (
    build_calib_config,
    build_snapshot_loader,
    create_transform_service,
)
from qdash.workflow.service._internal.runtime.execution_data import ExecutionDataAccess
from qdash.workflow.service._internal.runtime.publication import (
    PublicationContext,
    export_calibration_note,
    merge_task_result_calib_data_before_push,
    push_to_github_if_configured,
    sync_backend_params_before_push,
    update_chip_history,
)
from qdash.workflow.service._internal.runtime.reservation import RuntimeReservation
from qdash.workflow.service._internal.runtime.task_finalization import (
    finalize_stale_running_tasks,
    finalize_tasks_on_cancel,
)
from qdash.workflow.service._internal.runtime.topology import RuntimeTopology
from qdash.workflow.service._internal.settings import (
    ReservationScope,
    SessionSettings,
    WorkerLease,
    WorkerSpec,
)
from qdash.workflow.service.github import GitHubIntegration, GitHubPushConfig

logger = logging.getLogger(__name__)


def _with_settings(
    invocation: TaskInvocation | None, settings: Mapping[str, Any]
) -> TaskInvocation | None:
    """Record the effective call settings on a planned call's invocation."""
    if invocation is None:
        return None
    return invocation.model_copy(update={"settings": settings})


def read_flow_run_id_from_context() -> str | None:
    """Return the current Prefect flow run id, if any."""
    try:
        from prefect.context import get_run_context

        ctx = get_run_context()
        flow_run = getattr(ctx, "flow_run", None)
        if flow_run:
            return str(flow_run.id)
    except Exception:
        logger.debug("No Prefect run context available for flow_run_id")
    return None


class SessionRole(enum.Enum):
    """Who owns the Execution and the hardware reservation of a session."""

    OWNER = "owner"
    WORKER = "worker"


@dataclass
class SessionRepositories:
    """Repositories a session uses; ``None`` selects the MongoDB implementation."""

    lock_repo: ExecutionLockRepository | None = None
    counter_repo: ExecutionCounterRepository | None = None
    execution_repo: MongoExecutionRepository | None = None


class ExecutionRuntime(ExecutionDataAccess):
    """The worker-side runtime of one run: its Executions, reservation and task execution.

    Formerly ``CalibSession``; ``CalibSession`` remains an alias for custom steps that
    annotate it.
    """

    def __init__(
        self,
        settings: SessionSettings,
        *,
        lease: WorkerLease | None = None,
        repositories: SessionRepositories | None = None,
        mux_mapping: MuxMapping | None = None,
    ) -> None:
        """Create a session; ``lease`` makes it a worker borrowing its owner's Execution.

        ``mux_mapping`` pins the MUX membership, as a worker receives it from
        its owner; otherwise the chip topology is resolved once on first use.
        A worker must receive it: it never resolves the chip topology itself.

        Raises:
            ValueError: A per-task default names a task the backend does not
                register, or a worker has no MUX mapping from its owner.
        """
        if lease is not None and mux_mapping is None:
            raise ValueError("A worker session needs the MUX mapping its owner resolved")
        validate_task_names(settings.task_defaults, settings.backend_name)
        self.settings = settings
        self.role = SessionRole.WORKER if lease is not None else SessionRole.OWNER
        repositories = repositories or SessionRepositories()
        self._reservation = RuntimeReservation(
            lock_repo=repositories.lock_repo,
            counter_repo=repositories.counter_repo,
            execution_repo=repositories.execution_repo,
            borrowed_scope=(
                lease.reservation.to_scope()
                if lease is not None and lease.reservation is not None
                else None
            ),
        )
        self._topology = RuntimeTopology(
            project_id=settings.project_id, chip_id=settings.chip_id, mux_mapping=mux_mapping
        )

        self.qids: list[str] | None = None
        self.execution_id: str | None = lease.execution_id if lease is not None else None
        # The persisted run and session of the last pipeline (note keys), and the step
        # Executions it opened, oldest first; read by CalibrationSession.run's result.
        self.run_identity: dict[str, str] = {}
        self.run_execution_ids: list[str] = []
        self._initialized = False
        # The open Execution of a transform step, which has no orchestrator.
        self._transform_service: ExecutionService | None = None
        # Version of the plan being run, recorded on each task's invocation.
        self.plan_digest: str | None = None
        self._configuration_mode = settings.configuration_mode
        self._orchestrator: CalibOrchestrator | None = None
        self.github_integration: GitHubIntegration | None = None

    # -- Settings views ------------------------------------------------------

    @property
    def is_worker(self) -> bool:
        return self.role is SessionRole.WORKER

    @property
    def username(self) -> str:
        return self.settings.username

    @property
    def chip_id(self) -> str:
        return self.settings.chip_id

    @property
    def project_id(self) -> str:
        return self.settings.project_id

    @property
    def backend_name(self) -> str:
        return self.settings.backend_name

    @property
    def flow_name(self) -> str | None:
        return self.settings.flow_name

    @property
    def tags(self) -> list[str] | None:
        return self.settings.tags

    @property
    def note(self) -> dict[str, Any] | None:
        return self.settings.note

    @property
    def default_run_parameters(self) -> dict[str, Any]:
        return self.settings.default_run_parameters

    @property
    def task_parameters(self) -> dict[str, dict[str, Any]]:
        """Per-task defaults resolved by QDash (pipeline specs and single-task runs)."""
        return self.settings.task_defaults

    @property
    def configuration_mode(self) -> str | None:
        """The configuration mode in effect, resolved from the backend once initialized."""
        return self._configuration_mode

    @property
    def github_push_config(self) -> GitHubPushConfig:
        return self.settings.github.push

    # -- MUX topology and target admission (see :mod:`.runtime.topology`) ------

    @property
    def mux_mapping(self) -> MuxMapping:
        """MUX membership from the chip topology, resolved once per session.

        An owner keeps it for every step of its run and hands it to its workers
        (:meth:`worker_spec`), so the plan, the reservation, the workers and MUX
        result fan-out all use one mapping even if the chip's topology changes.

        A failed resolution is kept too: every later access raises the same
        error instead of reading the chip topology again.

        Raises:
            MuxMappingError: If the chip's configured topology cannot be used.
        """
        return self._topology.mux_mapping

    @property
    def _mux_mapping(self) -> MuxMapping | None:
        return self._topology.resolved

    @_mux_mapping.setter
    def _mux_mapping(self, value: MuxMapping | None) -> None:
        self._topology.resolved = value

    def _qubex_mux_mapping(self) -> MuxMapping:
        """:attr:`mux_mapping`, checked against the layout Qubex drives."""
        return self._topology.qubex_mux_mapping()

    def resource_scope(self, parameters: dict[str, Any]) -> ExecutionResourceScope:
        """Hardware scope of ``parameters``; the whole chip if the MUX mapping is unusable."""
        return self._topology.resource_scope(parameters)

    def _reject_mux_task_on_standalone(self, task_name: str, qids: list[str]) -> None:
        """Refuse a MUX-level task on qubits the chip topology lists in no MUX."""
        self._topology.reject_mux_task_on_standalone(task_name, qids, self.backend_name)

    def worker_spec(self) -> WorkerSpec:
        """What isolated workers of the current Execution inherit; the only such builder."""
        if self.execution_id is None:
            raise RuntimeError("Workers can only borrow an initialized Execution")
        # A worker must inherit a mapping the owner successfully resolved.
        # Propagate resolution errors rather than allowing a later worker to
        # resolve a different topology after the chip configuration changes.
        mapping = MuxMappingSnapshot.of(self.mux_mapping)
        return WorkerSpec(
            mux_mapping=mapping,
            settings=self.settings.with_configuration_mode(self._configuration_mode).for_worker(),
            lease=WorkerLease(
                execution_id=self.execution_id,
                reservation=(
                    ReservationScope.of(self._reserved_scope)
                    if self._reserved_scope is not None
                    else None
                ),
            ),
        )

    # -- Reservation and Execution identity (see :mod:`.runtime.reservation`) --

    @property
    def _lock_repo(self) -> ExecutionLockRepository | None:
        return self._reservation.lock_repo

    @_lock_repo.setter
    def _lock_repo(self, value: ExecutionLockRepository | None) -> None:
        self._reservation.lock_repo = value

    @property
    def _reserved_scope(self) -> ExecutionResourceScope | None:
        return self._reservation.reserved_scope

    @_reserved_scope.setter
    def _reserved_scope(self, value: ExecutionResourceScope | None) -> None:
        self._reservation.reserved_scope = value

    @property
    def _lock_acquired(self) -> bool:
        return self._reservation.lock_acquired

    @_lock_acquired.setter
    def _lock_acquired(self, value: bool) -> None:
        self._reservation.lock_acquired = value

    def _ensure_execution_id(self) -> str:
        """Adopt the API reservation or mint a history ID, retaining the lock owner."""
        self.execution_id = self._reservation.ensure_execution_id(
            self.execution_id,
            flow_run_id=read_flow_run_id_from_context(),
            may_claim=not self.is_worker,
            project_id=self.project_id,
            chip_id=self.chip_id,
            username=self.username,
        )
        return self.execution_id

    def _acquire_resource_scope(self, scope: ExecutionResourceScope) -> None:
        """Atomically reserve the whole plan, never dropping already held resources."""
        if self.is_worker:
            return
        self._ensure_execution_id()
        self._reservation.acquire(scope, project_id=self.project_id)

    def _validate_resource_scope(self, parameters: dict[str, Any]) -> None:
        """Reject operations beyond the plan, including operations in borrowed workers."""
        self._reservation.validate(parameters, self.resource_scope)

    def _release_lock_if_acquired(self) -> None:
        """Release the execution lock if it was acquired by this session."""
        self._reservation.release_if_acquired(project_id=self.project_id)

    def _initialize(self, qids: list[str], *, connect_backend: bool = True) -> None:
        """Create this session's Execution state and backend for ``qids``.

        An owner reserves ``qids`` first unless it already holds a reservation;
        a worker validates ``qids`` against the reservation it borrows.
        """
        if self._initialized:
            return

        self.qids = qids
        # Reject a MUX layout Qubex cannot drive before any lock, Execution
        # or hardware session exists.
        execution_mux_mapping = (
            self._qubex_mux_mapping()
            if self.backend_name == "qubex"
            else self._topology.usable_mux_mapping()
        )
        flow_run_id = read_flow_run_id_from_context()

        execution_id = self._ensure_execution_id()
        self._validate_resource_scope({"qids": qids})

        self.github_integration = GitHubIntegration(
            username=self.username,
            chip_id=self.chip_id,
            execution_id=execution_id,
            project_id=self.project_id,
        )

        # A pipeline reserves its complete plan before any step starts. Later
        # step execution IDs never change the reservation owner or narrow scope.
        if not self.is_worker and not self._lock_acquired:
            self._acquire_resource_scope(self.resource_scope({"qids": qids}))

        # Interruptions before the caller holds a session also release the claim.
        try:
            note = self._execution_note(flow_run_id)

            config = build_calib_config(
                self.settings,
                qids=qids,
                execution_id=execution_id,
                note=note,
                worker=self.is_worker,
                connect_backend=connect_backend,
                mux_mapping=execution_mux_mapping,
                configuration_mode=self._configuration_mode,
            )
            # Keep CalibConfig's environment-backed default when no mode is set, and
            # hand the resolved value to this session's workers.
            self._configuration_mode = config.configuration_mode
            self._orchestrator = CalibOrchestrator(
                config=config,
                snapshot_loader=build_snapshot_loader(self.settings),
                github_pull_fn=self._pull_github_config,
            )
            self._orchestrator._source_task_id = self.settings.snapshot.task_id
            self._orchestrator.initialize()

            self._initialized = True
        except BaseException:
            self._release_lock_if_acquired()
            raise

    def _execution_note(self, flow_run_id: str | None) -> dict[str, Any]:
        """The note of an Execution this session opens: settings note, flow run, run
        identity and reservation."""
        note = dict(self.note or {})
        if flow_run_id is not None and flow_run_id != "":
            note["flow_run_id"] = flow_run_id
        if not self.is_worker:
            # Every owned step execution names its calibration session and run.
            note.update(self._calibration_note(self.flow_name))
        if self._reserved_scope is not None:
            reservation: HardwareReservationNoteDict = {
                "chip_id": self._reserved_scope.chip_id,
                "resources": list(self._reserved_scope.resources),
                "exclusive": self._reserved_scope.exclusive,
            }
            note["hardware_reservation"] = reservation
        return note

    @property
    def execution_service(self) -> ExecutionService | None:
        """The open Execution: a calibration step's, or a transform step's."""
        if self._orchestrator is None:
            return self._transform_service
        # Access private attribute to avoid RuntimeError from property
        return self._orchestrator._execution_service

    @execution_service.setter
    def execution_service(self, value: ExecutionService | None) -> None:
        """Set execution_service (for backward compatibility with reload)."""
        if self._orchestrator is not None:
            self._orchestrator._execution_service = value
        elif self._transform_service is not None:
            self._transform_service = value

    @property
    @override
    def _service(self) -> ExecutionService:
        if self.execution_service is None:
            raise RuntimeError("ExecutionService not initialized")
        return self.execution_service

    @property
    def task_context(self) -> TaskContext | None:
        """Get the TaskContext from CalibOrchestrator."""
        if self._orchestrator is None:
            return None
        # Access private attribute to avoid RuntimeError from property
        return self._orchestrator._task_context

    @property
    def backend(self) -> BaseBackend | None:
        """Get the Backend from CalibOrchestrator."""
        if self._orchestrator is None:
            return None
        # Access private attribute to avoid RuntimeError from property
        return self._orchestrator._backend

    def _disconnect_backend(self) -> None:
        """Release this session's backend without changing Execution ownership."""
        backend = self.backend
        if backend is None:
            return
        try:
            backend.disconnect()
        except Exception:
            logger.exception("Failed to disconnect backend for execution %s", self.execution_id)

    def _call_settings(
        self, task_name: str, parameters: Mapping[str, Any] | None
    ) -> tuple[TaskSettingsDict, TaskSettingsDict]:
        """A call's own settings and its effective settings over the per-task defaults.

        Raises:
            RuntimeError: An owner calls a task without holding a hardware reservation.
        """
        if not self.is_worker and not self._lock_acquired:
            raise RuntimeError("No hardware reservation is held for this execution")
        settings = normalize_task_settings(task_name, parameters)
        effective_settings = merge_task_parameters(
            {task_name: self.task_parameters.get(task_name, {RUN: {}, INPUT: {}})},
            {task_name: settings},
        )[task_name]
        return settings, effective_settings

    def execute_task(
        self,
        task_name: str,
        qid: str,
        upstream_id: str | None = None,
        *,
        parameters: Mapping[str, Any] | None = None,
        invocation: TaskInvocation | None = None,
    ) -> TaskRunResult:
        """Execute a calibration task with integrated save processing.

        Args:
            task_name: Name of the task to execute (e.g., 'CheckFreq')
            qid: Qubit ID to calibrate
            upstream_id: Optional explicit upstream task_id for dependency tracking
            parameters: Settings for this call only, in the form of one
                ``task_parameters`` entry: ``run``, ``input``, and
                ``update_calibration_parameters``. They take precedence over the
                session's per-task defaults.
            invocation: The planned step and call this run executes, recorded on
                the task result together with the effective call settings. Steps
                set it for every call; direct calls may leave it unset.

        Returns:
            Dictionary containing the task's output parameters and task_id

        Example:
            ```python
            result = session.execute_task("CheckFreq", "0")
            print(f"Frequency: {result.get('qubit_frequency')}")

            # With explicit upstream_id for group execution
            result1 = session.execute_task("CheckRabi", "33")
            result2 = session.execute_task("CheckRabi", "32", upstream_id=result1["task_id"])

            # Override one input for this call only
            session.execute_task("CheckRabi", "0", parameters={"input": {"control_amplitude": 0.05}})
            ```
        """
        settings, effective_settings = self._call_settings(task_name, parameters)
        resource_parameters: dict[str, Any] = {"qid": qid}
        if task_name == "ConfigureAll":
            mux_ids = effective_settings[RUN].get("mux_ids", {}).get("value")
            self._topology.reject_unknown_mux_ids(task_name, mux_ids)
            resource_parameters = {"mux_ids": mux_ids}
        self._topology.reject_unknown_targets(task_name, [qid], self.backend_name)
        self._validate_resource_scope(resource_parameters)
        self._reject_mux_task_on_standalone(task_name, [qid])
        if self._orchestrator is None:
            raise RuntimeError("Session not initialized")
        return self._orchestrator.run_task(
            task_name,
            qid,
            settings,
            upstream_id,
            invocation=_with_settings(invocation, effective_settings),
        )

    def execute_task_batch(
        self,
        task_name: str,
        qids: list[str],
        upstream_id: str | None = None,
        *,
        parameters: Mapping[str, Any] | None = None,
        invocation: TaskInvocation | None = None,
    ) -> BatchTaskRunResults:
        """Execute one calibration task with a single batch_run over qids.

        ``parameters`` and ``invocation`` behave as in ``execute_task``.
        """
        settings, effective_settings = self._call_settings(task_name, parameters)
        self._topology.reject_unknown_targets(task_name, qids, self.backend_name)
        self._validate_resource_scope({"qids": qids})
        self._reject_mux_task_on_standalone(task_name, qids)
        if self._orchestrator is None:
            raise RuntimeError("Session not initialized")
        return self._orchestrator.run_task_batch(
            task_name,
            qids,
            settings,
            upstream_id,
            invocation=_with_settings(invocation, effective_settings),
        )

    def _finalize_stale_running_tasks(
        self,
        logger: Any,
        message: str = "Task was still running when execution completed",
    ) -> None:
        """Mark tasks still RUNNING as failed; see :func:`finalize_stale_running_tasks`."""
        finalize_stale_running_tasks(self.execution_service, self.execution_id, logger, message)

    def _finalize_tasks_on_cancel(
        self,
        logger: Any,
        message: str = "Execution was cancelled",
    ) -> None:
        """Mark non-terminal tasks as cancelled; see :func:`finalize_tasks_on_cancel`."""
        finalize_tasks_on_cancel(self.execution_service, self.execution_id, logger, message)

    def _publication_context(self) -> PublicationContext:
        """Snapshot what publishing this runtime's owned Execution reads."""
        return PublicationContext(
            service=self._service,
            backend=self.backend,
            chip_id=self.chip_id,
            project_id=self.project_id,
            execution_id=self.execution_id,
            push_config=self.github_push_config,
            github_integration=self.github_integration,
        )

    def _sync_backend_params_before_push(self, logger: Any) -> GitHubPushConfig:
        """Sync params YAML and narrow the push config; see :mod:`.runtime.publication`."""
        return sync_backend_params_before_push(self._publication_context(), logger)

    def _merge_task_result_calib_data_before_push(self, logger: Any) -> None:
        """Rebuild calib_data from completed task results before pushing."""
        merge_task_result_calib_data_before_push(self._publication_context(), logger)

    def finish_calibration(
        self,
        update_chip_history: bool = True,
        push_to_github: bool | None = None,
        export_note_to_file: bool = False,
    ) -> GitHubPushResultsDict | None:
        """Complete the calibration session and save final state.

        This method performs cleanup and finalization:
        - Marks the execution as complete
        - Updates ChipDocument and ChipHistoryDocument (if requested)
        - Exports calibration note to file (if requested)
        - Pushes results to GitHub (if configured)
        - Releases the execution lock (if it was acquired)

        Args:
            update_chip_history: Whether to update ChipHistoryDocument (default: True)
            push_to_github: Override github_push_config.enabled if specified
            export_note_to_file: Whether to export calibration note to local file (default: False)
                Useful for debugging or archival purposes. The note is always available
                in MongoDB regardless of this setting.

        Returns:
            Push results dictionary if push was performed, else None
        """
        logger = get_run_logger()
        push_results = None

        try:
            # Workers borrow their owner's Execution and must not close it.
            if self.execution_service is None or self.is_worker:
                logger.info("Skipping finalization (no owned Execution)")
                return None

            if self.task_context is None:
                raise RuntimeError("TaskContext not initialized")

            # Finalize any tasks still in RUNNING status before completing execution.
            self._finalize_stale_running_tasks(logger)

            # Reload and complete execution
            self.execution_service = self.execution_service.reload().complete()

            if update_chip_history:
                self._update_chip_history(logger)

            if export_note_to_file:
                self._export_calibration_note(logger)

            push_results = self._push_to_github_if_configured(logger, push_to_github)

        finally:
            try:
                self._disconnect_backend()
            finally:
                self._release_lock_if_acquired()

        return push_results

    def _update_chip_history(self, logger: Any) -> None:
        """Update chip history for the specific chip being calibrated."""
        update_chip_history(
            username=self.username, chip_id=self.chip_id, project_id=self.project_id, logger=logger
        )

    def _export_calibration_note(self, logger: Any) -> None:
        """Export calibration note to a local JSON file."""
        if self.task_context is None:
            raise RuntimeError("self.task_context is not set")
        export_calibration_note(
            self._service,
            task_id=self.task_context.id,
            username=self.username,
            execution_id=self.execution_id,
            chip_id=self.chip_id,
            logger=logger,
        )

    def _pull_github_config(self) -> str | None:
        """Pull the GitHub configuration for the orchestrator and return its commit id."""
        if not GitHubIntegration.check_credentials() or self.github_integration is None:
            get_run_logger().warning("GitHub credentials not configured, skipping pull")
            return None
        return self.github_integration.pull_config()

    def _push_to_github_if_configured(
        self, logger: Any, push_to_github: bool | None
    ) -> GitHubPushResultsDict | None:
        """Push results to GitHub if configured."""
        return push_to_github_if_configured(self._publication_context(), logger, push_to_github)

    def fail_calibration(self, error_message: str = "") -> None:
        """Mark the calibration as failed and cleanup.

        This should be called in exception handlers to properly mark
        the execution as failed and release resources.

        Args:
            error_message: Description of the failure
        """
        run_logger = get_run_logger()
        try:
            # Workers borrow their owner's Execution and must not close it.
            if self.is_worker:
                return

            # Finalize any tasks still in RUNNING status before failing execution
            if self.execution_service:
                self._finalize_stale_running_tasks(
                    run_logger,
                    message="Task was still running when execution failed",
                )
            # Reload and mark as failed
            if self.execution_service:
                self.execution_service = self.execution_service.reload().fail(error_message)
        finally:
            try:
                self._disconnect_backend()
            finally:
                self._release_lock_if_acquired()
                self._initialized = False

    def cancel_calibration(self) -> None:
        """Mark the calibration as cancelled and cleanup.

        This should be called when a Prefect CancelledRun exception is caught
        to properly distinguish cancellation from failure.
        """
        run_logger = get_run_logger()
        try:
            if self.is_worker:
                return

            # Mark non-terminal tasks as cancelled
            if self.execution_service:
                self._finalize_tasks_on_cancel(run_logger)

            # Reload and mark execution as cancelled
            if self.execution_service:
                self.execution_service = self.execution_service.reload().cancel()
        finally:
            try:
                self._disconnect_backend()
            finally:
                self._release_lock_if_acquired()
                self._initialized = False

    def abandon_calibration(self) -> None:
        """Release resources without recording a terminal status.

        Called when the flow process is interrupted by a signal. Whether the run
        was cancelled or killed is only known from the flow run's terminal state,
        so the execution is left open for ``on_flow_cancellation`` /
        ``on_flow_crashed``, or the API reconciliation, to close.
        """
        try:
            self._disconnect_backend()
        finally:
            self._release_lock_if_acquired()
            self._initialized = False

    # -- Lifecycle ownership -------------------------------------------------

    def _close_after(self, exc: BaseException) -> None:
        """Record how an owned Execution ended and release its resources."""
        run_logger = get_run_logger()
        if is_cancellation(exc):
            run_logger.info("Execution was cancelled")
            self.cancel_calibration()
        elif is_external_termination(exc):
            run_logger.info(
                "Interrupted by a termination signal; "
                "leaving the execution for the flow run hooks to close"
            )
            self.abandon_calibration()
        else:
            self.fail_calibration(str(exc))

    @contextlib.contextmanager
    def owned_execution(
        self, qids: list[str], *, connect_backend: bool = True
    ) -> Generator[ExecutionRuntime, None, None]:
        """Open this owner's Execution for ``qids`` and close it however the block ends.

        Success completes the Execution (chip history, GitHub push). An exception
        fails it, a cancellation cancels it, and an external termination signal
        only releases resources so the Prefect terminal hooks record the outcome.
        Outside a pipeline the reservation is released as well.
        """
        if self.is_worker:
            raise RuntimeError("A worker session borrows its Execution and cannot own one")
        try:
            self._initialize(qids, connect_backend=connect_backend)
            yield self
            self.finish_calibration()
        except BaseException as exc:
            with contextlib.suppress(Exception):
                self._close_after(exc)
            raise

    @contextlib.contextmanager
    def transform_execution(self) -> Generator[ExecutionService, None, None]:
        """Record a transform step in its own Execution, without hardware.

        Opens the step's Execution under the next execution ID (the reserved one
        for a pipeline's first step) with the same note as a calibration step,
        but connects no backend, pulls no configuration, creates no task or
        data directories and publishes nothing: success only completes the
        Execution, with no chip history update or GitHub push. An exception
        fails it, a cancellation cancels it, and an external termination signal
        leaves it open for the Prefect terminal hooks. The pipeline reservation
        is never released here.
        """
        if self.is_worker:
            raise RuntimeError("A worker session borrows its Execution and cannot own one")
        flow_run_id = read_flow_run_id_from_context()
        execution_id = self._ensure_execution_id()
        service = create_transform_service(
            self.settings, execution_id=execution_id, note=self._execution_note(flow_run_id)
        )
        self._transform_service = service
        try:
            service.save()
            service.start()
            yield service
            self._transform_service = service.reload().complete()
        except BaseException as exc:
            with contextlib.suppress(Exception):
                self._close_transform_after(exc)
            raise

    def _close_transform_after(self, exc: BaseException) -> None:
        """Record how a transform step's Execution ended; it holds no resource."""
        service = self._transform_service
        if service is None:
            return
        if is_cancellation(exc):
            get_run_logger().info("Execution was cancelled")
            self._transform_service = service.reload().cancel()
        elif is_external_termination(exc):
            get_run_logger().info(
                "Interrupted by a termination signal; "
                "leaving the execution for the flow run hooks to close"
            )
        else:
            self._transform_service = service.reload().fail(str(exc))

    def release_borrowed(self) -> None:
        """Release a worker's backend; the owner keeps the Execution and reservation."""
        self._disconnect_backend()
        self._initialized = False

    def _calibration_note(self, run_name: str | None) -> dict[str, str]:
        """The calibration session and run of this flow run, resolved once per flow run."""
        from qdash.workflow.service._internal.run_identity import calibration_note

        return calibration_note(
            project_id=self.project_id,
            chip_id=self.chip_id,
            username=self.username,
            run_name=run_name,
        )

    def _start_next_step(self, settings: SessionSettings) -> None:
        """Forget the previous step's Execution while keeping the pipeline reservation."""
        self._initialized = False
        self._orchestrator = None
        self._transform_service = None
        self.execution_id = None
        self.settings = settings

    def run_pipeline(
        self,
        targets: Target,
        steps: Sequence[Step],
        *,
        approved_plan: ApprovedPlanCheck | None = None,
    ) -> PipelineResultsDict:
        """Reserve the whole plan, then run every step it reaches in its own Execution.

        ``approved_plan`` checks a run started from a stored plan against that plan once its
        targets and steps are resolved, before anything is reserved or measured.

        Calibration steps open their Execution with :meth:`owned_execution`;
        transform steps with :meth:`transform_execution`, which records the
        step's outcome without hardware. The first step, of either kind, keeps
        the execution ID adopted while reserving. A step the run never reaches
        gets no Execution. See :func:`.pipeline.run_pipeline`.

        Returns:
            Dictionary with typed results from each step
        """
        return pipeline.run_pipeline(self, targets, steps, approved_plan=approved_plan)

    def calibration_plan(self, steps: Sequence[Step]) -> CalibrationPlanDict:
        """The validated plan recorded in every step Execution's note.

        See :func:`.pipeline.calibration_plan`.
        """
        return pipeline.calibration_plan(self, steps)


@contextlib.contextmanager
def borrowed_session(spec: WorkerSpec, qids: list[str]) -> Generator[ExecutionRuntime, None, None]:
    """Run as an isolated worker of ``spec``'s owner for ``qids``.

    The worker inherits every measurement setting and the MUX mapping of its
    owner and borrows the owner's Execution and reservation. Leaving the block only releases the
    worker's backend: the owner records the terminal status, updates chip
    history, pushes to GitHub and releases the reservation.
    """
    session = ExecutionRuntime(
        spec.settings,
        lease=spec.lease,
        mux_mapping=spec.mux_mapping.to_mapping(),
    )
    session._initialize(qids)
    try:
        yield session
    finally:
        session.release_borrowed()


CalibSession = ExecutionRuntime
"""Deprecated name of :class:`ExecutionRuntime`, kept for custom steps that annotate it."""
