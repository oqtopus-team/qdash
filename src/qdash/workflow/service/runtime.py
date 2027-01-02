"""Internal calibration runtime: the Executions, hardware and tasks of one run.

``CalibrationRuntime`` is what steps, strategies and workers operate on. It is not a
calibration session: a persistent ``CalibrationSession`` groups runs and holds no
hardware, while a runtime exists for one run, owns its Executions, reservation and
backend connection, and is gone when the run ends. Workflows do not create it:
``CalibrationSession.run`` and the system flows build it from typed
:class:`~qdash.workflow.execution.settings.RuntimeSettings`, and an
isolated worker builds it from the :class:`WorkerSpec` its owner hands over.

An owner runtime creates, starts and closes its Execution and holds the hardware
reservation (for a run, across all of its steps). A worker runtime (``is_worker``, built
with its owner's lease) borrows both: it never claims an API-scheduled execution, takes or
releases the lock, records a terminal status, updates chip history or talks to GitHub.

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
import gc
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from prefect import get_run_logger

import qdash.workflow.service.execution_lifecycle as execution_lifecycle
from qdash.common.mux_mapping import MuxMappingSnapshot
from qdash.common.utils.datetime import now
from qdash.repository import execution_id as repository_execution_id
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


logger = logging.getLogger(__name__)


def _with_settings(
    invocation: TaskInvocation | None, settings: Mapping[str, Any]
) -> TaskInvocation | None:
    """Record the effective call settings on a planned call's invocation."""
    if invocation is None:
        return None
    return invocation.model_copy(update={"settings": settings})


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
        self.is_worker = lease is not None
        repositories = repositories or RuntimeRepositories()
        self.reservation = RuntimeReservation(
            lock_repo=repositories.lock_repo,
            counter_repo=repositories.counter_repo,
            execution_repo=repositories.execution_repo,
            borrowed_scope=(
                lease.reservation.to_scope()
                if lease is not None and lease.reservation is not None
                else None
            ),
        )
        self.topology = RuntimeTopology(
            project_id=settings.project_id,
            chip_id=settings.chip_id,
            mux_mapping=mux_mapping,
            backend_name=settings.backend_name,
        )

        self.execution_id: str | None = lease.execution_id if lease is not None else None
        # Version of the plan being run, recorded on each task's invocation.
        self.plan_digest: str | None = None
        # Runs the tasks of the open Execution; None while there is none.
        self.runner: ExecutionRunner | None = None
        self._initialized = False

    # -- Settings views ------------------------------------------------------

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
    def task_parameters(self) -> dict[str, dict[str, Any]]:
        """Per-task defaults resolved by QDash (calibration specs and single-task runs)."""
        return self.settings.task_defaults

    # -- MUX topology and target admission (see :mod:`.topology`) --------------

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
        return self.topology.mux_mapping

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
        reserved_scope = self.reservation.reserved_scope
        return WorkerSpec(
            mux_mapping=mapping,
            settings=self.settings.for_worker(),
            lease=WorkerLease(
                execution_id=self.execution_id,
                reservation=(
                    ReservationScope.of(reserved_scope) if reserved_scope is not None else None
                ),
            ),
        )

    # -- Reservation and Execution identity (see :mod:`.reservation`) ----------

    def ensure_execution_id(self) -> str:
        """Adopt the API reservation or mint a history ID, retaining the lock owner."""
        self.execution_id = self.reservation.ensure_execution_id(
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
        self.reservation.acquire(scope, project_id=self.project_id)

    def validate_resource_scope(self, parameters: dict[str, Any]) -> None:
        """Reject operations beyond the plan, including operations in borrowed workers."""
        self.reservation.validate(parameters, self.topology.resource_scope)

    def release_lock_if_acquired(self) -> None:
        """Release the execution lock if it was acquired by this session."""
        self.reservation.release_if_acquired(project_id=self.project_id)

    def initialize(self, qids: list[str], *, connect_backend: bool = True) -> None:
        """Open this session's Execution and backend for ``qids`` (reserving them if owner).

        Does nothing once the session is initialized.
        """
        if self._initialized:
            return
        execution_lifecycle.open_execution(self, qids, connect_backend=connect_backend)
        self._initialized = True

    @property
    def execution_record(self) -> ExecutionRecord | None:
        """The Execution of the calibration step that is open, or was the last one."""
        return self.runner.current_execution_record if self.runner is not None else None

    @execution_record.setter
    def execution_record(self, value: ExecutionRecord | None) -> None:
        if self.runner is not None:
            self.runner.adopt_execution_record(value)

    @property
    def backend(self) -> BaseBackend | None:
        """Get the Backend from ExecutionRunner."""
        if self.runner is None:
            return None
        return self.runner.current_backend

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
        if not self.is_worker and not self.reservation.lock_acquired:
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
        if self.topology.selects_muxes(task_name, self.backend_name):
            mux_ids = effective_settings[RUN].get("mux_ids", {}).get("value")
            self.topology.reject_unknown_mux_ids(task_name, mux_ids)
            resource_parameters = {"mux_ids": mux_ids}
        self.topology.reject_unknown_targets(task_name, [qid], self.backend_name)
        self.validate_resource_scope(resource_parameters)
        self.topology.reject_mux_task_on_standalone(task_name, [qid], self.backend_name)
        if self.runner is None:
            raise RuntimeError("Session not initialized")
        return self.runner.run_task(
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
        if self.runner is None:
            return None
        return self.runner.distributed_run(task_name, qid, invocation)

    def _forget_distributed_runs(
        self, task_name: str, invocation: TaskInvocation | None, qids: list[str]
    ) -> None:
        if self.runner is not None:
            self.runner.forget_distributed_runs(task_name, invocation, qids)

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
        self.topology.reject_unknown_targets(task_name, qids, self.backend_name)
        self.validate_resource_scope({"qids": qids})
        self.topology.reject_mux_task_on_standalone(task_name, qids, self.backend_name)
        if self.runner is None:
            raise RuntimeError("Session not initialized")
        return self.runner.run_task_batch(
            task_name,
            qids,
            settings,
            upstream_id,
            invocation=_with_settings(invocation, effective_settings),
            mux_fanout=mux_fanout,
        )

    def release_resources(self, *, reset_initialized: bool = True) -> None:
        """Disconnect the backend, then release the reservation even if that fails."""
        try:
            self._disconnect_backend()
        finally:
            self.release_lock_if_acquired()
            if reset_initialized:
                self._initialized = False

    # -- Lifecycle ownership (see :mod:`.execution_lifecycle`) ----------------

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

    def start_next_step(self, settings: RuntimeSettings) -> None:
        """Forget the previous step's Execution while keeping the run reservation."""
        self._initialized = False
        self.runner = None
        self.execution_id = None
        self.settings = settings

    def record_stage_result(self, stage_name: str, result: dict[str, Any]) -> None:
        """Keep a stage's JSON-serializable ``result`` in the open Execution's note."""
        record = self.execution_record
        if record is None:
            raise RuntimeError("ExecutionRecord not initialized")
        record.note.record_stage(stage_name, result, now())
        # Stored now, so the history shows the stage while the Execution still runs.
        record.save()
        get_run_logger().info("Recorded stage result for '%s'", stage_name)


def generate_execution_id(
    username: str,
    chip_id: str,
    project_id: str | None = None,
    counter_repo: ExecutionCounterRepository | None = None,
) -> str:
    """Generate the next ``YYYYMMDD-NNN`` execution ID of the chip.

    See :func:`qdash.repository.execution_id.generate_execution_id`. Without a
    ``counter_repo``, connects this process to the database first unless it already is.
    """
    if counter_repo is None:
        initialize_repository()
    return repository_execution_id.generate_execution_id(
        username, chip_id, project_id=project_id, counter_repo=counter_repo
    )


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
