"""Internal calibration runtime: the Executions, hardware and tasks of one run.

``CalibrationRuntime`` is what steps, strategies and workers operate on. It is not a
calibration session: a persistent ``CalibrationSession`` groups runs and holds no
hardware, while a runtime exists for one run, owns its Executions, reservation and
backend connection, and is gone when the run ends. Workflows do not create it:
``CalibrationSession.run`` and the system flows build it from typed
:class:`~qdash.workflow.execution.settings.RuntimeSettings`, and an
isolated worker builds it from the :class:`WorkerSpec` its owner hands over.

A runtime has one of two roles:

- ``RuntimeRole.OWNER`` creates, starts and closes its Execution and holds the
  hardware reservation (for a run, across all of its steps).
- ``RuntimeRole.WORKER`` borrows its owner's Execution and reservation. It never
  claims an API-scheduled execution, takes or releases the lock, records a
  terminal status, updates chip history or talks to GitHub.

Every owned Execution is opened and closed by :meth:`CalibrationRuntime.owned_execution`
(a calibration step: backend, tasks, calibration publication) or
:meth:`CalibrationRuntime.transform_execution` (a transform step: history only, no
backend, no tasks, nothing published). Both record success, failure or
cancellation, or leave the Execution open for the Prefect terminal hooks after an
external termination signal (see :mod:`.execution_lifecycle`). A run's steps are driven
by :mod:`qdash.workflow.service.spec_runner`; configuration,
calib data, reservation, topology, task finalization and publication live in the sibling
modules of this package.
"""

from __future__ import annotations

import contextlib
import enum
import gc
import logging
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from prefect import get_run_logger

import qdash.workflow.service.execution_lifecycle as execution_lifecycle
from qdash.common.mux_mapping import MuxMappingSnapshot
from qdash.common.utils.datetime import now
from qdash.repository.initialize import initialize_repository
from qdash.workflow.execution.memory_logging import log_memory_usage, optional_run_logger
from qdash.workflow.execution.settings import (
    ReservationScope,
    RuntimeSettings,
    WorkerLease,
    WorkerSpec,
)
from qdash.workflow.planning.task_parameters import (
    INPUT,
    RUN,
    merge_task_parameters,
    normalize_task_settings,
    validate_task_names,
)
from qdash.workflow.service import run_identity
from qdash.workflow.service.reservation import RuntimeReservation
from qdash.workflow.service.topology import RuntimeTopology

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping, Sequence
    from contextlib import AbstractContextManager

    from qdash.common.execution_resources import ExecutionResourceScope
    from qdash.common.mux_mapping import MuxMapping
    from qdash.datamodel.task_invocation import TaskInvocation
    from qdash.datamodel.task_settings import TaskSettingsDict
    from qdash.plugin_sdk import BaseBackend
    from qdash.repository import MongoExecutionRepository
    from qdash.repository.protocols import (
        ExecutionCounterRepository,
        ExecutionLockRepository,
    )
    from qdash.workflow.execution import ExecutionRunner
    from qdash.workflow.execution.barriers.step_runtime import WorkerSessionOpener
    from qdash.workflow.execution.record.record import ExecutionRecord
    from qdash.workflow.execution.runner import (
        BatchTaskRunResults,
        DistributedRun,
        TaskRunResult,
    )
    from qdash.workflow.execution.task.context import TaskRunContext
    from qdash.workflow.service.github import GitHubIntegration, GitHubPushConfig
    from qdash.workflow.service.types import GitHubPushResultsDict


logger = logging.getLogger(__name__)

PLOTLY_RENDERER_ENV = "PLOTLY_RENDERER"


def disable_interactive_plotly() -> None:
    """Make ``fig.show()`` a no-op unless ``PLOTLY_RENDERER`` names a renderer explicitly.

    Backend fitting helpers and tasks call ``fig.show()``. On a host with a discoverable
    browser (macOS, desktop Linux) Plotly then defaults to its ``"browser"`` renderer, which
    starts a local HTTP server per figure; with many MUXes running in parallel that exhausts
    socket buffers (``OSError: [Errno 55] No buffer space available``) and stalls the run.
    Workflow execution never has a viewer, so the renderer is disabled unless the operator
    chooses one.
    """
    if os.environ.get(PLOTLY_RENDERER_ENV, "").strip():
        return
    # Plotly reads this variable on first import and rejects a blank value, so a blank
    # setting is treated as unset rather than passed through.
    os.environ.pop(PLOTLY_RENDERER_ENV, None)
    try:
        import plotly.io as pio
    except ImportError:
        return
    if pio.renderers.default:
        logger.debug("Disabling Plotly renderer %r for headless execution", pio.renderers.default)
    pio.renderers.default = ""


def _with_settings(
    invocation: TaskInvocation | None, settings: Mapping[str, Any]
) -> TaskInvocation | None:
    """Record the effective call settings on a planned call's invocation."""
    if invocation is None:
        return None
    return invocation.model_copy(update={"settings": settings})


class RuntimeRole(enum.Enum):
    """Who owns the Execution and the hardware reservation of a runtime."""

    OWNER = "owner"
    WORKER = "worker"


@dataclass
class RuntimeRepositories:
    """Repositories a runtime uses; ``None`` selects the MongoDB implementation."""

    lock_repo: ExecutionLockRepository | None = None
    counter_repo: ExecutionCounterRepository | None = None
    execution_repo: MongoExecutionRepository | None = None


class CalibrationRuntime:
    """The worker-side runtime of one run: its Executions, reservation and task execution."""

    def __init__(
        self,
        settings: RuntimeSettings,
        *,
        lease: WorkerLease | None = None,
        repositories: RuntimeRepositories | None = None,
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
        self.role = RuntimeRole.WORKER if lease is not None else RuntimeRole.OWNER
        repositories = repositories or RuntimeRepositories()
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
            project_id=settings.project_id,
            chip_id=settings.chip_id,
            mux_mapping=mux_mapping,
            backend_name=settings.backend_name,
        )

        self.qids: list[str] | None = None
        self.execution_id: str | None = lease.execution_id if lease is not None else None
        # The persisted run and session of the last run (note keys), and the step
        # Executions it opened, oldest first; read by CalibrationSession.run's result.
        self.run_identity: dict[str, str] = {}
        self.run_execution_ids: list[str] = []
        self._initialized = False
        # The open Execution of a transform step, which has no runner.
        self._transform_record: ExecutionRecord | None = None
        # Version of the plan being run, recorded on each task's invocation.
        self.plan_digest: str | None = None
        self._configuration_mode = settings.configuration_mode
        self._runner: ExecutionRunner | None = None
        self.github_integration: GitHubIntegration | None = None

    # -- Settings views ------------------------------------------------------

    @property
    def is_worker(self) -> bool:
        return self.role is RuntimeRole.WORKER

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
        """Per-task defaults resolved by QDash (calibration specs and single-task runs)."""
        return self.settings.task_defaults

    @property
    def configuration_mode(self) -> str | None:
        """The configuration mode in effect, resolved from the backend once initialized."""
        return self._configuration_mode

    @configuration_mode.setter
    def configuration_mode(self, mode: str | None) -> None:
        self._configuration_mode = mode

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

    def resource_scope(self, parameters: dict[str, Any]) -> ExecutionResourceScope:
        """Hardware scope of ``parameters``; the whole chip if the MUX mapping is unusable."""
        return self._topology.resource_scope(parameters)

    def backend_mux_mapping(self, backend: type[BaseBackend]) -> MuxMapping | None:
        """The MUX mapping ``backend`` drives; raises if it cannot drive the chip's layout."""
        return self._topology.backend_mux_mapping(backend)

    @property
    def worker_session_opener(self) -> WorkerSessionOpener:
        """How a barrier's worker processes borrow this runtime (:func:`borrowed_session`).

        The module-level function, not a bound method: a submitted task pickles it by
        reference, without this runtime.
        """
        return borrowed_session

    def worker_spec(self) -> WorkerSpec:
        """What isolated workers of the current Execution inherit; the only such builder."""
        if self.execution_id is None:
            raise RuntimeError("Workers can only borrow an initialized Execution")
        # A worker must inherit a mapping the owner successfully resolved.
        # Propagate resolution errors rather than allowing a later worker to
        # resolve a different topology after the chip configuration changes.
        mapping = MuxMappingSnapshot.of(self.mux_mapping)
        reserved_scope = self._reservation.reserved_scope
        return WorkerSpec(
            mux_mapping=mapping,
            settings=self.settings.with_configuration_mode(self._configuration_mode).for_worker(),
            lease=WorkerLease(
                execution_id=self.execution_id,
                reservation=(
                    ReservationScope.of(reserved_scope) if reserved_scope is not None else None
                ),
            ),
        )

    # -- Reservation and Execution identity (see :mod:`.runtime.reservation`) --

    @property
    def lock_acquired(self) -> bool:
        """Whether this session holds the execution lock."""
        return self._reservation.lock_acquired

    @property
    def reserved_scope(self) -> ExecutionResourceScope | None:
        """The hardware this session reserved or borrows; ``None`` before any reservation."""
        return self._reservation.reserved_scope

    @property
    def run_active(self) -> bool:
        """Whether a run keeps the reservation held between its steps."""
        return self._reservation.run_active

    @run_active.setter
    def run_active(self, active: bool) -> None:
        self._reservation.run_active = active

    def ensure_execution_id(self) -> str:
        """Adopt the API reservation or mint a history ID, retaining the lock owner."""
        self.execution_id = self._reservation.ensure_execution_id(
            self.execution_id,
            flow_run_id=run_identity.read_flow_run_id_from_context(),
            may_claim=not self.is_worker,
            project_id=self.project_id,
            chip_id=self.chip_id,
            username=self.username,
        )
        return self.execution_id

    def acquire_resource_scope(self, scope: ExecutionResourceScope) -> None:
        """Atomically reserve the whole plan, never dropping already held resources."""
        if self.is_worker:
            return
        self.ensure_execution_id()
        self._reservation.acquire(scope, project_id=self.project_id)

    def validate_resource_scope(self, parameters: dict[str, Any]) -> None:
        """Reject operations beyond the plan, including operations in borrowed workers."""
        self._reservation.validate(parameters, self.resource_scope)

    def release_lock_if_acquired(self) -> None:
        """Release the execution lock if it was acquired by this session."""
        self._reservation.release_if_acquired(project_id=self.project_id)

    def initialize(self, qids: list[str], *, connect_backend: bool = True) -> None:
        """Open this session's Execution and backend for ``qids`` (reserving them if owner).

        Does nothing once the session is initialized.
        """
        # Runs in the parent session and in every Dask worker's borrowed session alike.
        disable_interactive_plotly()
        if self._initialized:
            return
        execution_lifecycle.open_execution(self, qids, connect_backend=connect_backend)
        self._initialized = True

    def attach_runner(self, runner: ExecutionRunner) -> None:
        """Run this session's tasks with ``runner``, before it initializes.

        Attached first so a runner whose initialization fails still exposes the
        Execution it opened to the failure handling.
        """
        self._runner = runner

    @property
    def execution_record(self) -> ExecutionRecord | None:
        """The open Execution: a calibration step's, or a transform step's."""
        if self._runner is None:
            return self._transform_record
        return self._runner.current_execution_record

    @execution_record.setter
    def execution_record(self, value: ExecutionRecord | None) -> None:
        if self._runner is not None:
            self._runner.adopt_execution_record(value)
        elif self._transform_record is not None:
            self._transform_record = value

    @property
    def transform_record(self) -> ExecutionRecord | None:
        """The open Execution of a transform step, which has no runner."""
        return self._transform_record

    @transform_record.setter
    def transform_record(self, record: ExecutionRecord | None) -> None:
        self._transform_record = record

    @property
    def _record(self) -> ExecutionRecord:
        if self.execution_record is None:
            raise RuntimeError("ExecutionRecord not initialized")
        return self.execution_record

    @property
    def task_context(self) -> TaskRunContext | None:
        """Get the TaskRunContext from ExecutionRunner."""
        if self._runner is None:
            return None
        return self._runner.current_task_context

    @property
    def backend(self) -> BaseBackend | None:
        """Get the Backend from ExecutionRunner."""
        if self._runner is None:
            return None
        return self._runner.current_backend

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
        if not self.is_worker and not self._reservation.lock_acquired:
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
        # Before any validation: a rerun rejected here must not leave its siblings
        # the previous run's distributed outcome.
        self._forget_distributed_runs(task_name, invocation, [qid])
        settings, effective_settings = self._call_settings(task_name, parameters)
        resource_parameters: dict[str, Any] = {"qid": qid}
        if self._topology.selects_muxes(task_name, self.backend_name):
            mux_ids = effective_settings[RUN].get("mux_ids", {}).get("value")
            self._topology.reject_unknown_mux_ids(task_name, mux_ids)
            resource_parameters = {"mux_ids": mux_ids}
        self._topology.reject_unknown_targets(task_name, [qid], self.backend_name)
        self.validate_resource_scope(resource_parameters)
        self._topology.reject_mux_task_on_standalone(task_name, [qid], self.backend_name)
        if self._runner is None:
            raise RuntimeError("Session not initialized")
        return self._runner.run_task(
            task_name,
            qid,
            settings,
            upstream_id,
            invocation=_with_settings(invocation, effective_settings),
        )

    def distributed_task_run(
        self, task_name: str, qid: str, invocation: TaskInvocation | None = None
    ) -> DistributedRun | None:
        """The run a MUX representative's call of ``task_name`` last distributed to ``qid``.

        ``invocation`` names the planned call, so two calls of one task in a step
        keep separate outcomes. ``None`` when this session has not run that call on
        the representative, or when its last run distributed nothing to ``qid``.
        """
        if self._runner is None:
            return None
        return self._runner.distributed_run(task_name, qid, invocation)

    def _forget_distributed_runs(
        self, task_name: str, invocation: TaskInvocation | None, qids: list[str]
    ) -> None:
        if self._runner is not None:
            self._runner.forget_distributed_runs(task_name, invocation, qids)

    def execute_task_batch(
        self,
        task_name: str,
        qids: list[str],
        upstream_id: str | None = None,
        *,
        parameters: Mapping[str, Any] | None = None,
        invocation: TaskInvocation | None = None,
        mux_fanout: Mapping[str, Sequence[str]] | None = None,
    ) -> BatchTaskRunResults:
        """Execute one calibration task with a single batch run over qids.

        ``parameters`` and ``invocation`` behave as in ``execute_task``.
        ``mux_fanout`` maps a MUX representative in ``qids`` to the members of its
        MUX that receive its MUX-level result; without it only ``qids`` get results.
        """
        self._forget_distributed_runs(task_name, invocation, qids)
        settings, effective_settings = self._call_settings(task_name, parameters)
        self._topology.reject_unknown_targets(task_name, qids, self.backend_name)
        self.validate_resource_scope({"qids": qids})
        self._topology.reject_mux_task_on_standalone(task_name, qids, self.backend_name)
        if self._runner is None:
            raise RuntimeError("Session not initialized")
        return self._runner.run_task_batch(
            task_name,
            qids,
            settings,
            upstream_id,
            invocation=_with_settings(invocation, effective_settings),
            mux_fanout=mux_fanout,
        )

    def finish_calibration(
        self,
        update_chip_history: bool = True,
        push_to_github: bool | None = None,
    ) -> GitHubPushResultsDict | None:
        """Complete the owned Execution, publish it, and release the backend and lock.

        Args:
            update_chip_history: Whether to update ChipHistoryDocument (default: True)
            push_to_github: Override github_push_config.enabled if specified

        Returns:
            Push results dictionary if push was performed, else None
        """
        return execution_lifecycle.finish(
            self,
            update_chip_history=update_chip_history,
            push_to_github=push_to_github,
        )

    def pull_github_config(self) -> str | None:
        """Pull the GitHub configuration for the runner and return its commit id."""
        return execution_lifecycle.pull_github_config(self)

    def fail_calibration(self, error_message: str = "") -> None:
        """Mark the calibration as failed and cleanup.

        This should be called in exception handlers to properly mark
        the execution as failed and release resources.

        Args:
            error_message: Description of the failure
        """
        execution_lifecycle.fail(self, error_message)

    def cancel_calibration(self) -> None:
        """Mark the calibration as cancelled and cleanup.

        This should be called when a Prefect CancelledRun exception is caught
        to properly distinguish cancellation from failure.
        """
        execution_lifecycle.cancel(self)

    def abandon_calibration(self) -> None:
        """Release resources without recording a terminal status.

        Called when the flow process is interrupted by a signal. Whether the run
        was cancelled or killed is only known from the flow run's terminal state,
        so the execution is left open for ``on_flow_cancellation`` /
        ``on_flow_crashed``, or the API reconciliation, to close.
        """
        self.release_resources()

    def release_resources(self, *, reset_initialized: bool = True) -> None:
        """Disconnect the backend, then release the reservation even if that fails."""
        try:
            self._disconnect_backend()
        finally:
            self.release_lock_if_acquired()
            if reset_initialized:
                self._initialized = False

    # -- Lifecycle ownership (see :mod:`.runtime.execution_lifecycle`) --------

    def owned_execution(
        self, qids: list[str], *, connect_backend: bool = True
    ) -> AbstractContextManager[CalibrationRuntime]:
        """Open this owner's Execution for ``qids`` and close it however the block ends.

        Success completes the Execution (chip history, GitHub push). An exception
        fails it, a cancellation cancels it, and an external termination signal
        only releases resources so the Prefect terminal hooks record the outcome.
        Outside a run the reservation is released as well.
        """
        return execution_lifecycle.owned_execution(self, qids, connect_backend=connect_backend)

    def transform_execution(self) -> AbstractContextManager[ExecutionRecord]:
        """Record a transform step in its own Execution, without hardware.

        Opens the step's Execution under the next execution ID (the reserved one
        for a run's first step) with the same note as a calibration step,
        but connects no backend, pulls no configuration, creates no task or
        data directories and publishes nothing: success only completes the
        Execution, with no chip history update or GitHub push. An exception
        fails it, a cancellation cancels it, and an external termination signal
        leaves it open for the Prefect terminal hooks. The run reservation
        is never released here.
        """
        return execution_lifecycle.transform_execution(self)

    def release_borrowed(self) -> None:
        """Release a worker's backend; the owner keeps the Execution and reservation."""
        self._disconnect_backend()
        self._initialized = False

    def calibration_note(self, run_name: str | None) -> dict[str, str]:
        """The calibration session and run of this flow run, resolved once per flow run."""
        return run_identity.calibration_note(
            project_id=self.project_id,
            chip_id=self.chip_id,
            username=self.username,
            run_name=run_name,
        )

    def start_next_step(self, settings: RuntimeSettings) -> None:
        """Forget the previous step's Execution while keeping the run reservation."""
        self._initialized = False
        self._runner = None
        self._transform_record = None
        self.execution_id = None
        self.settings = settings

    def get_parameter(self, qid: str, param_name: str) -> Any:
        """Get a calibration parameter value for a qubit.

        Args:
            qid: Qubit ID
            param_name: Parameter name (e.g., 'qubit_frequency')

        Returns:
            Parameter value, or None if not found

        Example:
            ```python
            freq = session.get_parameter("0", "qubit_frequency")
            ```

        """
        return self._record.calib_data.qubit.get(qid, {}).get(param_name)

    def set_parameter(self, qid: str, param_name: str, value: Any) -> None:
        """Set a calibration parameter value for a qubit.

        Args:
            qid: Qubit ID
            param_name: Parameter name
            value: Parameter value

        Example:
            ```python
            session.set_parameter("0", "qubit_frequency", 5.0)
            ```

        """
        self._record.calib_data.qubit.setdefault(qid, {})[param_name] = value

    def record_stage_result(self, stage_name: str, result: dict[str, Any]) -> None:
        """Record the result of a calibration stage for tracking and history.

        This method stores stage-specific results in the execution note, which is
        persisted to MongoDB and visible in the execution history. Useful for:
        - Recording dynamically determined values during execution
        - Tracking intermediate decisions and metrics
        - Multi-stage calibration workflows with clear stage boundaries

        Args:
            stage_name: Name of the stage (e.g., "stage1_frequency_scan", "stage2_optimization")
            result: Dictionary containing stage results (any JSON-serializable data)
                Common fields: status, metrics, decisions, qubits, timestamps, etc.

        Example:
            ```python
            # Stage 1: Frequency characterization
            stage1_results = {}
            for qid in qids:
                freq_result = session.execute_task("CheckFreq", qid)
                stage1_results[qid] = {
                    "frequency": freq_result.get("qubit_frequency"),
                    "quality": "high" if freq_result.get("contrast", 0) > 0.8 else "low"
                }

            # Record stage 1 results with decision logic
            session.record_stage_result("stage1_frequency_scan", {
                "status": "completed",
                "qubits": stage1_results,
                "decision": "proceed_to_rabi" if all(r["quality"] == "high" for r in stage1_results.values()) else "retry_frequency"
            })

            # Stage 2: Use stage 1 results to determine next actions
            stage1_data = session.get_stage_result("stage1_frequency_scan")
            if stage1_data["decision"] == "proceed_to_rabi":
                for qid in qids:
                    session.execute_task("CheckRabi", qid)
            ```

        """
        record = self._record
        logger = get_run_logger()

        # Record stage result using the structured ExecutionNote API
        timestamp = now()
        record.note.record_stage(stage_name, result, timestamp)

        # Persist to database immediately
        record.save()
        logger.info("Recorded stage result for '%s'", stage_name)

    def get_stage_result(self, stage_name: str) -> dict[str, Any] | None:
        """Get the recorded result of a previous calibration stage.

        Args:
            stage_name: Name of the stage to retrieve

        Returns:
            Stage result dictionary, or None if stage not found

        Example:
            ```python
            # Retrieve stage 1 results to determine stage 2 logic
            stage1_data = session.get_stage_result("stage1_frequency_scan")
            if stage1_data and stage1_data["decision"] == "proceed_to_rabi":
                # Execute stage 2 tasks
                pass
            ```

        """
        stage_result = self._record.note.get_stage(stage_name)

        if stage_result:
            return dict(stage_result.result)
        return None


@contextlib.contextmanager
def borrowed_session(
    spec: WorkerSpec, qids: list[str]
) -> Generator[CalibrationRuntime, None, None]:
    """Run as an isolated worker of ``spec``'s owner for ``qids``.

    The worker inherits every measurement setting and the MUX mapping of its
    owner and borrows the owner's Execution and reservation. Leaving the block only releases the
    worker's backend: the owner records the terminal status, updates chip
    history, pushes to GitHub and releases the reservation.

    Memory usage is logged (best effort) after the session initializes, before
    it releases its backend, and after garbage collection, so worker RSS growth
    across rounds is visible in the run logs.
    """
    # A Dask worker is a process of its own and shares no connection with the owner.
    initialize_repository()
    session = CalibrationRuntime(
        spec.settings,
        lease=spec.lease,
        mux_mapping=spec.mux_mapping.to_mapping(),
    )
    session.initialize(qids)
    run_logger = optional_run_logger()
    log_memory_usage(run_logger, "worker_session_initialized", qids=len(qids))
    try:
        yield session
    finally:
        log_memory_usage(run_logger, "worker_session_before_release", qids=len(qids))
        session.release_borrowed()
        # A worker process serves many MUX rounds; collect the round's cyclic
        # garbage (figures, sweep arrays) so its RSS does not drift upward.
        gc.collect()
        log_memory_usage(run_logger, "worker_session_after_gc", qids=len(qids))
