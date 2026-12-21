"""Internal execution runtime: one Execution's lifecycle, hardware and task execution.

``ExecutionRuntime`` is what steps, strategies and workers operate on. It is not a
calibration session: a persistent ``CalibrationSession`` groups runs and holds no
hardware, while a runtime exists for one run, owns its Executions, reservation and
backend connection, and is gone when the run ends. Workflows do not create it:
``CalibrationSession.run`` (and the legacy ``CalibService.run``) and the system flows
build it from typed
:class:`~qdash.workflow.service._internal.settings.RuntimeSettings`, and an
isolated worker builds it from the :class:`WorkerSpec` its owner hands over.

A runtime has one of two roles:

- ``RuntimeRole.OWNER`` creates, starts and closes its Execution and holds the
  hardware reservation (for a pipeline, across all of its steps).
- ``RuntimeRole.WORKER`` borrows its owner's Execution and reservation. It never
  claims an API-scheduled execution, takes or releases the lock, records a
  terminal status, updates chip history or talks to GitHub.

Every owned Execution is opened and closed by :meth:`ExecutionRuntime.owned_execution`
(a calibration step: backend, tasks, calibration publication) or
:meth:`ExecutionRuntime.transform_execution` (a transform step: history only, no
backend, no tasks, nothing published). Both record success, failure or
cancellation, or leave the Execution open for the Prefect terminal hooks after an
external termination signal (see :mod:`.execution_lifecycle`). Pipelines are driven
by :mod:`.pipeline`; configuration, calib data, reservation, topology, task
finalization and publication live in the sibling modules of this package.
"""

from __future__ import annotations

import enum
import logging
import weakref
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from contextlib import AbstractContextManager

    from qdash.common.execution_resources import ExecutionResourceScope
    from qdash.common.mux_mapping import MuxMapping
    from qdash.datamodel.task_invocation import TaskInvocation
    from qdash.datamodel.task_settings import TaskSettingsDict
    from qdash.plugin_sdk import BaseBackend, BaseTask
    from qdash.repository import MongoExecutionRepository
    from qdash.repository.protocols import (
        ExecutionCounterRepository,
        ExecutionLockRepository,
    )
    from qdash.workflow.calibtasks.user_tasks import UserTaskSource
    from qdash.workflow.engine import ExecutionRunner
    from qdash.workflow.engine.execution.record import ExecutionRecord
    from qdash.workflow.engine.runner import (
        BatchTaskRunResults,
        DistributedRun,
        TaskRunResult,
    )
    from qdash.workflow.engine.task.context import TaskContext
    from qdash.workflow.service._internal.plan_approval import ApprovedPlanCheck
    from qdash.workflow.service._internal.types import (
        CalibrationPlanDict,
        GitHubPushResultsDict,
        PipelineResultsDict,
    )
    from qdash.workflow.service.github import GitHubIntegration, GitHubPushConfig
    from qdash.workflow.service.steps import Step
    from qdash.workflow.service.targets import Target

from typing_extensions import override

from qdash.common.mux_mapping import MuxMappingSnapshot
from qdash.workflow.calibtasks.user_tasks import load_user_tasks
from qdash.workflow.engine.task_parameters import (
    INPUT,
    RUN,
    merge_task_parameters,
    normalize_task_settings,
    validate_task_names,
)
from qdash.workflow.service._internal import prefect_context
from qdash.workflow.service._internal.runtime import execution_lifecycle, pipeline
from qdash.workflow.service._internal.runtime.execution_data import ExecutionDataAccess
from qdash.workflow.service._internal.runtime.headless import disable_interactive_plotly
from qdash.workflow.service._internal.runtime.publication import PublicationContext
from qdash.workflow.service._internal.runtime.reservation import RuntimeReservation
from qdash.workflow.service._internal.runtime.topology import RuntimeTopology
from qdash.workflow.service._internal.settings import (
    ReservationScope,
    RuntimeSettings,
    WorkerLease,
    WorkerSpec,
)

logger = logging.getLogger(__name__)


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
    user_tasks: UserTaskSource | None = None


class ExecutionRuntime(ExecutionDataAccess):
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

        The project's enabled user-defined tasks are loaded first and kept on the
        runtime (``project_task_classes``), so its runs resolve them like installed
        tasks while other runtimes in the process never see them.

        Raises:
            ValueError: A per-task default names a task the backend does not
                register, or a worker has no MUX mapping from its owner.
        """
        if lease is not None and mux_mapping is None:
            raise ValueError("A worker session needs the MUX mapping its owner resolved")
        repositories = repositories or RuntimeRepositories()
        self.project_tasks = load_user_tasks(
            settings.project_id, settings.backend_name, source=repositories.user_tasks
        )
        # The runtime owns the modules of its project tasks; they go when it does.
        weakref.finalize(self, self.project_tasks.release)
        validate_task_names(
            settings.task_defaults, settings.backend_name, self.project_tasks.classes
        )
        self.settings = settings
        self.role = RuntimeRole.WORKER if lease is not None else RuntimeRole.OWNER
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
            project_tasks=self.project_tasks.classes,
        )

        self.qids: list[str] | None = None
        self.execution_id: str | None = lease.execution_id if lease is not None else None
        # The persisted run and session of the last pipeline (note keys), and the step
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
    def project_task_classes(self) -> Mapping[str, type[BaseTask]]:
        """The classes of the tasks this runtime's project defines, by name."""
        return self.project_tasks.classes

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

    def resource_scope(self, parameters: dict[str, Any]) -> ExecutionResourceScope:
        """Hardware scope of ``parameters``; the whole chip if the MUX mapping is unusable."""
        return self._topology.resource_scope(parameters)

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

    def _ensure_execution_id(self) -> str:
        """Adopt the API reservation or mint a history ID, retaining the lock owner."""
        self.execution_id = self._reservation.ensure_execution_id(
            self.execution_id,
            flow_run_id=prefect_context.read_flow_run_id_from_context(),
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
        """Open this session's Execution and backend for ``qids`` (reserving them if owner)."""
        # Runs in the parent session and in every Dask worker's borrowed session alike.
        disable_interactive_plotly()
        execution_lifecycle.open_execution(self, qids, connect_backend=connect_backend)

    def _execution_note(self, flow_run_id: str | None) -> dict[str, Any]:
        """The note of an Execution this session opens: flow run, run identity, reservation."""
        return execution_lifecycle.execution_note(self, flow_run_id)

    @property
    def execution_record(self) -> ExecutionRecord | None:
        """The open Execution: a calibration step's, or a transform step's."""
        if self._runner is None:
            return self._transform_record
        # Access private attribute to avoid RuntimeError from property
        return self._runner._execution_record

    @execution_record.setter
    def execution_record(self, value: ExecutionRecord | None) -> None:
        if self._runner is not None:
            self._runner._execution_record = value
        elif self._transform_record is not None:
            self._transform_record = value

    @property
    @override
    def _record(self) -> ExecutionRecord:
        if self.execution_record is None:
            raise RuntimeError("ExecutionRecord not initialized")
        return self.execution_record

    @property
    def task_context(self) -> TaskContext | None:
        """Get the TaskContext from ExecutionRunner."""
        if self._runner is None:
            return None
        # Access private attribute to avoid RuntimeError from property
        return self._runner._task_context

    @property
    def backend(self) -> BaseBackend | None:
        """Get the Backend from ExecutionRunner."""
        if self._runner is None:
            return None
        # Access private attribute to avoid RuntimeError from property
        return self._runner._backend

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
        if self._topology.selects_muxes(task_name, self.backend_name, self.project_task_classes):
            mux_ids = effective_settings[RUN].get("mux_ids", {}).get("value")
            self._topology.reject_unknown_mux_ids(task_name, mux_ids)
            resource_parameters = {"mux_ids": mux_ids}
        self._topology.reject_unknown_targets(task_name, [qid], self.backend_name)
        self._validate_resource_scope(resource_parameters)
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
        """Execute one calibration task with a single batch_run over qids.

        ``parameters`` and ``invocation`` behave as in ``execute_task``.
        ``mux_fanout`` maps a MUX representative in ``qids`` to the members of its
        MUX that receive its MUX-level result; without it only ``qids`` get results.
        """
        self._forget_distributed_runs(task_name, invocation, qids)
        settings, effective_settings = self._call_settings(task_name, parameters)
        self._topology.reject_unknown_targets(task_name, qids, self.backend_name)
        self._validate_resource_scope({"qids": qids})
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

    def _publication_context(self) -> PublicationContext:
        """Snapshot what publishing this runtime's owned Execution reads."""
        return PublicationContext(
            record=self._record,
            backend=self.backend,
            chip_id=self.chip_id,
            project_id=self.project_id,
            execution_id=self.execution_id,
            push_config=self.github_push_config,
            github_integration=self.github_integration,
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

    def _pull_github_config(self) -> str | None:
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
        self._release_resources()

    def _release_resources(self, *, reset_initialized: bool = True) -> None:
        """Disconnect the backend, then release the reservation even if that fails."""
        try:
            self._disconnect_backend()
        finally:
            self._release_lock_if_acquired()
            if reset_initialized:
                self._initialized = False

    # -- Lifecycle ownership (see :mod:`.runtime.execution_lifecycle`) --------

    def _close_after(self, exc: BaseException) -> None:
        """Record how an owned Execution ended and release its resources."""
        execution_lifecycle.close_after(self, exc)

    def owned_execution(
        self, qids: list[str], *, connect_backend: bool = True
    ) -> AbstractContextManager[ExecutionRuntime]:
        """Open this owner's Execution for ``qids`` and close it however the block ends.

        Success completes the Execution (chip history, GitHub push). An exception
        fails it, a cancellation cancels it, and an external termination signal
        only releases resources so the Prefect terminal hooks record the outcome.
        Outside a pipeline the reservation is released as well.
        """
        return execution_lifecycle.owned_execution(self, qids, connect_backend=connect_backend)

    def transform_execution(self) -> AbstractContextManager[ExecutionRecord]:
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
        return execution_lifecycle.transform_execution(self)

    def _close_transform_after(self, exc: BaseException) -> None:
        """Record how a transform step's Execution ended; it holds no resource."""
        execution_lifecycle.close_transform_after(self, exc)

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

    def _start_next_step(self, settings: RuntimeSettings) -> None:
        """Forget the previous step's Execution while keeping the pipeline reservation."""
        self._initialized = False
        self._runner = None
        self._transform_record = None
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
