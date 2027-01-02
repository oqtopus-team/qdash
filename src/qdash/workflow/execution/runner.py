"""Run the calibration tasks of one Execution.

:class:`ExecutionRunner` creates the Execution's directories, opens its
:class:`~qdash.workflow.execution.record.record.ExecutionRecord`, builds the
session :class:`~qdash.workflow.execution.task.context.TaskRunContext` and backend, runs
each task as a Prefect task, and merges the results back into the session context.
Hardware reservation, worker borrowing and publication belong to
``CalibrationRuntime`` in the service layer.
"""

from __future__ import annotations

import contextlib
import logging
import traceback
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from prefect import get_run_logger

from qdash.common.mux_mapping import MuxMappingError, canonical_qid
from qdash.datamodel.task import CalibDataModel
from qdash.repository.initialize import initialize_repository
from qdash.workflow.backends.adapters import backend_shared_resource
from qdash.workflow.backends.factory import create_backend_for_execution
from qdash.workflow.calibtasks.instances import generate_task_instances
from qdash.workflow.execution.prefect_tasks import run_task_batch, run_task_for_qid
from qdash.workflow.execution.record.record import ExecutionRecord
from qdash.workflow.execution.run_tracking import (
    DistributedRun,
    DistributedRunTracker,
    PublishedParameterTracker,
)
from qdash.workflow.execution.task.context import TaskRunContext
from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.execution.task.results.provenance_recorder import ProvenanceRecorder
from qdash.workflow.execution.task.state.lookup import ensure_planned_call
from qdash.workflow.planning.task_parameters import (
    resolve_task_instance_params,
    should_update_calibration_parameters,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from prefect import Task

    from qdash.datamodel.task import BaseTaskResultModel
    from qdash.datamodel.task_invocation import TaskInvocation
    from qdash.plugin_sdk import BaseBackend, BaseTask
    from qdash.workflow.execution.config import ExecutionConfig
    from qdash.workflow.execution.task.inputs.snapshot_loader import SnapshotParameterLoader

logger = logging.getLogger(__name__)

__all__ = [
    "BatchTaskRunResults",
    "DistributedRun",
    "ExecutionRunner",
    "TaskRunResult",
]

TaskRunResult = dict[str, Any]
"""One task run's output parameters by name, plus its ``task_id``.

Output parameter names depend on the task, so the shape stays an open ``dict``: a
``TypedDict`` would reject reading a task's outputs such as ``result["qubit_frequency"]``.
A batch run's result also carries ``status`` (``"success"``, ``"failed"`` or the
run's own status) and, when the run has one, its ``error`` (failed) or ``message``.
"""

BatchTaskRunResults = dict[str, TaskRunResult]
"""Each qid of a batch run to that run's :data:`TaskRunResult`."""


def _scoped_calib_data(session_data: CalibDataModel, qids: list[str]) -> CalibDataModel:
    """Copy the session calibration data a run on ``qids`` may read: each qubit's own, and a
    coupling's with that of both its qubits."""
    # A qubit ID has no "-", so it splits into itself.
    relevant = dict.fromkeys(q for qid in qids for q in qid.split("-"))
    return CalibDataModel(
        qubit={q: deepcopy(session_data.qubit[q]) for q in relevant if q in session_data.qubit},
        coupling={
            q: deepcopy(session_data.coupling[q]) for q in qids if q in session_data.coupling
        },
    )


def merge_calib_data(session: CalibDataModel, executed: CalibDataModel) -> None:
    """Copy a run's calibration data into the session's.

    Merged per parameter, so a qid's values that the run did not carry, such as ones
    another call published meanwhile, are kept.
    """
    for target, source in (
        (session.qubit, executed.qubit),
        (session.coupling, executed.coupling),
    ):
        for qid, params in source.items():
            target.setdefault(qid, {}).update(params)


def _extract_run_result(
    executed_context: TaskRunContext,
    executed_task: BaseTaskResultModel,
    task_name: str,
    task_type: str,
    qid: str,
) -> TaskRunResult:
    """Return the output parameters of ``executed_task`` with its ``task_id``."""
    result = executed_context.state.get_output_parameter_by_task_name(
        task_name, task_type=task_type, qid=qid
    )
    result["task_id"] = executed_task.task_id
    return dict(result)


def _add_batch_status(result: TaskRunResult, executed_task: BaseTaskResultModel) -> None:
    """Add a batch run's ``status`` and its ``error`` or ``message`` to ``result``."""
    status = executed_task.status.value
    if status == "failed":
        result["status"] = "failed"
        if executed_task.message:
            result["error"] = executed_task.message
    elif status == "completed":
        result["status"] = "success"
    else:
        result["status"] = status
        if executed_task.message:
            result["message"] = executed_task.message


def _attach_task_ids(exc: Exception, task_ids: Mapping[str, str]) -> None:
    """Record the failed runs' task ids on the exception for the call result."""
    # Some builtin exceptions reject attributes; the result then lacks the id.
    with contextlib.suppress(AttributeError, TypeError):
        vars(exc)["qdash_task_ids"] = dict(task_ids)


class _ExecutedRun(NamedTuple):
    """A planned call that ran to completion, ready to be merged into the session."""

    executed_context: TaskRunContext
    task_type: str
    update_calibration_parameters: bool


class ExecutionRunner:
    """Run calibration tasks inside one Execution.

    :meth:`initialize` creates the directory structure, the ExecutionRecord, the session
    TaskRunContext and the backend. :meth:`run_task` and :meth:`run_task_batch` then run each
    call as a Prefect task on a fresh context and merge its results back.
    """

    def __init__(
        self,
        config: ExecutionConfig,
        snapshot_loader: SnapshotParameterLoader | None = None,
        *,
        github_pull_fn: Callable[[], str | None] | None = None,
        source_task_id: str | None = None,
    ) -> None:
        """Initialize the session manager.

        Args:
            config: Session configuration
            snapshot_loader: Optional snapshot parameter loader for re-execution
            github_pull_fn: Optional callback that pulls the configuration and
                returns its commit id, or None when nothing was pulled. It owns
                the credential check.
            source_task_id: Task result whose snapshot a re-execution restores.
        """
        self.config = config
        self._github_pull_fn = github_pull_fn
        self._snapshot_loader = snapshot_loader
        self._source_task_id = source_task_id

        # Set by initialize().
        self._execution_record: ExecutionRecord | None = None
        self._task_context: TaskRunContext | None = None
        self._backend: BaseBackend | None = None
        self._initialized = False
        self._last_executed_task_id_by_qid: dict[str, str] = {}
        self._distributed_runs = DistributedRunTracker()
        self._published_parameters = PublishedParameterTracker()

    @property
    def execution_record(self) -> ExecutionRecord:
        """Get the ExecutionRecord instance."""
        if self._execution_record is None:
            raise RuntimeError("Session not initialized. Call initialize() first.")
        return self._execution_record

    @property
    def task_context(self) -> TaskRunContext:
        """Get the TaskRunContext instance."""
        if self._task_context is None:
            raise RuntimeError("Session not initialized. Call initialize() first.")
        return self._task_context

    @property
    def backend(self) -> BaseBackend:
        """Get the Backend instance."""
        if self._backend is None:
            raise RuntimeError("Session not initialized. Call initialize() first.")
        return self._backend

    @property
    def current_execution_record(self) -> ExecutionRecord | None:
        """The ExecutionRecord, or ``None`` before :meth:`initialize` creates it."""
        return self._execution_record

    def adopt_execution_record(self, record: ExecutionRecord | None) -> None:
        """Replace the ExecutionRecord, as its owner does after closing it."""
        self._execution_record = record

    @property
    def current_task_context(self) -> TaskRunContext | None:
        """The session TaskRunContext, or ``None`` before :meth:`initialize` creates it."""
        return self._task_context

    @property
    def current_backend(self) -> BaseBackend | None:
        """The backend, or ``None`` before :meth:`initialize` creates it."""
        return self._backend

    @property
    def is_initialized(self) -> bool:
        """Check if the session is initialized."""
        return self._initialized

    def _create_history_recorder(self) -> TaskHistoryRecorder:
        """Create a TaskHistoryRecorder, with provenance tracking when the config enables it."""
        provenance_recorder = (
            ProvenanceRecorder() if self.config.enable_provenance_tracking else None
        )
        return TaskHistoryRecorder(provenance_recorder=provenance_recorder)

    def initialize(self) -> None:
        """Create the directories, ExecutionRecord, session TaskRunContext, and backend.

        Connects this process's repositories first, unless they already are. Pulls the config
        from GitHub when enabled, and connects the backend only when
        this session executes hardware tasks. Calling it again does nothing.
        """
        if self._initialized:
            return
        initialize_repository()

        config = self.config
        logger = get_run_logger()

        self._create_directories()

        if config.enable_github_pull:
            self._pull_github_config(logger)

        self._execution_record = ExecutionRecord.create(
            username=config.username,
            execution_id=config.execution_id,
            calib_data_path=config.calib_data_path,
            chip_id=config.chip_id,
            name=config.flow_name or "Python Flow Execution",
            tags=config.tags,
            note=config.note,
            project_id=config.project_id,
            backend=config.backend_name,
            qids=config.qids,
        )
        if not config.skip_execution:
            self._execution_record.save()
            self._execution_record.start()
        else:
            logger.info("Isolated session: ExecutionRecord created (no save/start)")

        try:
            self._task_context = TaskRunContext(
                username=config.username,
                execution_id=config.execution_id,
                qids=config.qids,
                calib_dir=config.calib_data_path,
                history_recorder=self._create_history_recorder(),
                mux_mapping=config.mux_mapping,
            )

            self._backend = self._create_backend()
            if config.connect_backend:
                self._backend.connect()
                self._log_shared_resource(self._backend, logger)
        except Exception:
            if self._backend is not None:
                try:
                    self._backend.disconnect()
                except Exception:
                    logger.exception("Failed to disconnect backend after initialization error")
            if not config.skip_execution:
                try:
                    self._execution_record.fail(traceback.format_exc())
                except Exception:
                    logger.exception("Failed to persist session initialization error")
            raise

        self._initialized = True
        logger.info("Session initialized: execution_id=%s", config.execution_id)

    @staticmethod
    def _log_shared_resource(backend: BaseBackend, logger: Any) -> None:
        """Report the shared-resource lease a connected backend declares, if any.

        Read after ``connect()`` so leases whose keys depend on the opened session or the
        loaded native configuration are reported as the backend will claim them.
        """
        lease = backend_shared_resource(backend)
        if lease is None:
            return
        logger.info(
            "Backend shared resource lease: backend=%s resource_keys=%s mode=%s "
            "lock_scope=%s lock_timeout_s=%s cross_process=%s",
            backend.name,
            ",".join(lease.resource_keys),
            lease.mode,
            lease.lock_scope,
            lease.lock_timeout_s,
            lease.cross_process,
        )

    def _create_directories(self) -> None:
        """Create the backend-neutral execution directory structure.

        Backend-specific directories, such as a calibration note directory or a
        readout classifier directory, are created by the backend that uses them.
        """
        config = self.config
        Path(config.calib_data_path).mkdir(parents=True, exist_ok=True)
        Path(config.shared_data_dir).mkdir(parents=True, exist_ok=True)
        Path(f"{config.calib_data_path}/task").mkdir(exist_ok=True)
        Path(f"{config.calib_data_path}/fig").mkdir(exist_ok=True)
        Path(f"{config.calib_data_path}/calib").mkdir(exist_ok=True)

    def _pull_github_config(self, logger: Any) -> None:
        """Pull configuration from GitHub and record its commit id on the note."""
        if self._github_pull_fn is None:
            logger.warning("GitHub credentials not configured, skipping pull")
            return
        commit_id = self._github_pull_fn()
        if commit_id is not None and commit_id != "" and self.config.note is not None:
            self.config.note["config_commit_id"] = commit_id

    def _create_backend(self) -> BaseBackend:
        """Create the session backend; requires an initialized TaskRunContext."""
        if self._task_context is None:
            raise RuntimeError("TaskRunContext must be initialized first")
        return create_backend_for_execution(self.config, self._task_context.id)

    def run_task(
        self,
        task_name: str,
        qid: str,
        parameters: Mapping[str, Any] | None = None,
        upstream_id: str | None = None,
        invocation: TaskInvocation | None = None,
    ) -> TaskRunResult:
        """Run a calibration task on one qid as a Prefect task and merge its results back.

        Args:
            task_name: Name of the task (e.g., 'CheckRabi')
            qid: Qubit ID to calibrate
            parameters: Optional call-level settings in the form of one
                ``task_parameters`` entry (``run``, ``input``,
                ``update_calibration_parameters``). They take precedence over the
                service's ``task_parameters`` for this call only.
            upstream_id: Optional upstream task_id for dependency tracking
            invocation: The planned step and call this run executes. It is recorded
                on the task result; each run still gets its own ``task_id``.

        Returns:
            Task output parameters including task_id. When the task fails, the
            raised exception carries the failed run's id as ``qdash_task_id``.
        """
        run = self._execute_planned_run(
            task_name,
            [qid],
            parameters,
            upstream_id,
            invocation,
            lambda task_instance, exec_context: self._run_prefect_task(
                task_instance, exec_context, qid
            ),
        )
        return self._merge_run(run, task_name, [qid], invocation)[qid]

    def run_task_batch(
        self,
        task_name: str,
        qids: list[str],
        parameters: Mapping[str, Any] | None = None,
        upstream_id: str | None = None,
        invocation: TaskInvocation | None = None,
        mux_fanout: Mapping[str, Sequence[str]] | None = None,
    ) -> BatchTaskRunResults:
        """Run one calibration task for a batch of qubits.

        ``mux_fanout`` opts a MUX-level batch into fanning each listed representative's
        result out to the listed MUX members only; without it a batch publishes only
        its own qids (see ``TaskRunner.execute_batch``).

        ``update_calibration_parameters`` in the service's task settings controls whether
        validated outputs replace current calibration parameters. A call-level value in
        ``parameters`` takes precedence. Unlike :meth:`run_task`, each result also
        carries the run's ``status`` and, when set, its ``error`` or ``message``.
        """
        if not qids:
            return {}

        run = self._execute_planned_run(
            task_name,
            qids,
            parameters,
            upstream_id,
            invocation,
            lambda task_instance, exec_context: self._run_prefect_batch_task(
                task_instance, exec_context, qids, mux_fanout=mux_fanout
            ),
        )
        return self._merge_run(run, task_name, qids, invocation, with_status=True)

    def _execute_planned_run(
        self,
        task_name: str,
        qids: list[str],
        parameters: Mapping[str, Any] | None,
        upstream_id: str | None,
        invocation: TaskInvocation | None,
        execute: Callable[[BaseTask, TaskRunContext], TaskRunContext],
    ) -> _ExecutedRun:
        """Plan the call on ``qids``, run it with ``execute``, and return the executed context.

        On failure the runs left running are failed, the exception carries the planned
        task ids, and any runs already distributed to MUX siblings are tracked before
        the exception propagates.
        """
        # Forget first: a rerun that fails while being prepared must not leave the
        # previous run's outcome for its siblings.
        self.forget_distributed_runs(task_name, invocation, qids)
        task_instance, task_type, update_calibration_parameters = self._plan_task_run(
            task_name, qids, parameters, invocation
        )
        exec_context = self._prepare_task_run_context(
            qids,
            upstream_id,
            update_calibration_parameters=update_calibration_parameters,
        )
        planned_ids = self._register_planned_runs(
            exec_context, task_name, task_type, qids, invocation
        )
        try:
            executed_context = execute(task_instance, exec_context)
        except Exception as exc:
            self._fail_running_tasks(exec_context, task_name, task_type, qids, exc)
            _attach_task_ids(exc, planned_ids)
            # A representative rejected after MUX distribution has already recorded
            # its siblings' runs on the context it was given.
            self._track_distributed_runs(exec_context, task_name, task_type, qids, invocation)
            raise
        return _ExecutedRun(executed_context, task_type, update_calibration_parameters)

    def _plan_task_run(
        self,
        task_name: str,
        qids: list[str],
        parameters: Mapping[str, Any] | None,
        invocation: TaskInvocation | None,
    ) -> tuple[BaseTask, str, bool]:
        """Build the task instance and register the call in the session workflow.

        Returns:
            The task instance, its task type, and whether its outputs update the
            current calibration parameters.
        """
        task_instance = self._create_task_instance(task_name, parameters)
        task_type = task_instance.get_task_type()
        for qid in qids:
            self._ensure_task_in_workflow(task_name, task_type, qid, invocation)
        update_calibration_parameters = self._should_update_calibration_parameters(
            task_name, parameters
        )
        return task_instance, task_type, update_calibration_parameters

    @staticmethod
    def _register_planned_runs(
        exec_context: TaskRunContext,
        task_name: str,
        task_type: str,
        qids: list[str],
        invocation: TaskInvocation | None,
    ) -> dict[str, str]:
        """Plan one run per qid on the execution context and return their task ids."""
        planned_ids: dict[str, str] = {}
        for qid in qids:
            planned = exec_context.state.ensure_task_exists(task_name, task_type, qid)
            planned.invocation = invocation
            planned_ids[qid] = planned.task_id
        return planned_ids

    def _create_task_instance(
        self,
        task_name: str,
        parameters: Mapping[str, Any] | None,
    ) -> BaseTask:
        """Create a task instance from task name.

        See :func:`~qdash.workflow.planning.task_parameters.resolve_task_instance_params`
        for the parameter precedence.
        """
        params = resolve_task_instance_params(
            task_name,
            self.config.backend_name,
            default_run_parameters=self.config.default_run_parameters,
            task_parameters=self.config.task_parameters,
            parameters=parameters,
        )
        task_instances = generate_task_instances(
            task_names=[task_name],
            task_details={task_name: params},
            backend=self.config.backend_name,
        )
        return task_instances[task_name]

    def _should_update_calibration_parameters(
        self,
        task_name: str,
        parameters: Mapping[str, Any] | None,
    ) -> bool:
        """Return whether one task should update the current calibration parameters.

        See :func:`~qdash.workflow.planning.task_parameters.should_update_calibration_parameters`.
        """
        return should_update_calibration_parameters(
            task_name,
            task_parameters=self.config.task_parameters,
            parameters=parameters,
        )

    def _prepare_task_run_context(
        self,
        qids: list[str],
        upstream_id: str | None,
        *,
        update_calibration_parameters: bool,
    ) -> TaskRunContext:
        """Create a fresh TaskRunContext for one call on ``qids``.

        It carries a copy of the session calibration data the call may read and chains
        each run to ``upstream_id``, or else to the qid's own previous run.
        """
        exec_context = TaskRunContext(
            username=self.config.username,
            execution_id=self.config.execution_id,
            qids=qids,
            calib_dir=self.task_context.calib_dir,
            history_recorder=self._create_history_recorder(),
            snapshot_loader=self._snapshot_loader,
            source_task_id=self._source_task_id,
            update_calibration_parameters=update_calibration_parameters,
            mux_mapping=self.config.mux_mapping,
        )
        exec_context.state.calib_data = _scoped_calib_data(self.task_context.calib_data, qids)

        if upstream_id is not None:
            exec_context.set_upstream_task_id(upstream_id)
        else:
            # Every qubit or coupling run, including MUX-distributed siblings that
            # are not in ``qids``, chains to its own previous run. Global and
            # system tasks have no per-qid identity and keep the first target's.
            last_ids = [
                self._last_executed_task_id_by_qid.get(canonical_qid(qid), "") for qid in qids
            ]
            exec_context.set_upstream_task_ids_by_qid(
                self._last_executed_task_id_by_qid,
                fallback_task_id=next((task_id for task_id in last_ids if task_id), ""),
            )
        return exec_context

    def _fail_running_tasks(
        self,
        exec_context: TaskRunContext,
        task_name: str,
        task_type: str,
        qids: list[str],
        error: Exception,
    ) -> None:
        """Fail the runs a Prefect timeout left running, keeping ``error`` as the cause.

        On ``timeout_seconds`` Prefect cancels the task with a ``BaseException`` the
        task runner does not catch, then raises ``TaskRunTimeoutError`` here. Without
        this, the runs stay ``running`` and the execution's completion later
        overwrites the timeout with a generic message. A failure here is logged and
        never replaces ``error``; termination signals are ``BaseException`` and do
        not reach this path.
        """
        try:
            record = exec_context.runner.fail_running_tasks(
                task_name,
                task_type,
                qids,
                error,
                self._execution_record,
                backend=self._backend,
            )
        except Exception:
            logger.exception("Failed to record %s failure for qids %s", task_name, qids)
            return
        if record is not None:
            self._execution_record = record

    def _run_prefect_task(
        self,
        task_instance: BaseTask,
        exec_context: TaskRunContext,
        qid: str,
    ) -> TaskRunContext:
        """Execute task via Prefect and return executed context."""
        return self._invoke_prefect_task(run_task_for_qid, task_instance, exec_context, qid=qid)

    def _run_prefect_batch_task(
        self,
        task_instance: BaseTask,
        exec_context: TaskRunContext,
        qids: list[str],
        *,
        mux_fanout: Mapping[str, Sequence[str]] | None = None,
    ) -> TaskRunContext:
        """Execute a batch task via Prefect and return executed context."""
        targets: dict[str, Any] = {"qids": qids}
        if mux_fanout is not None:
            targets["mux_fanout"] = {rep: list(members) for rep, members in mux_fanout.items()}
        return self._invoke_prefect_task(run_task_batch, task_instance, exec_context, **targets)

    def _invoke_prefect_task(
        self,
        prefect_task: Task[..., tuple[ExecutionRecord, TaskRunContext]],
        task_instance: BaseTask,
        exec_context: TaskRunContext,
        **targets: Any,
    ) -> TaskRunContext:
        """Run a Prefect task runner and adopt the execution record it returns."""
        execution_record, executed_context = prefect_task.with_options(
            timeout_seconds=task_instance.timeout,
            task_run_name=task_instance.name,
            log_prints=True,
        )(
            backend=self.backend,
            execution_record=self.execution_record,
            task_context=exec_context,
            task_instance=task_instance,
            **targets,
        )
        self._execution_record = execution_record
        return executed_context

    def _merge_run(
        self,
        run: _ExecutedRun,
        task_name: str,
        qids: list[str],
        invocation: TaskInvocation | None,
        *,
        with_status: bool = False,
    ) -> BatchTaskRunResults:
        """Merge an executed run into the session and return each qid's result.

        ``with_status`` adds the run's status to each result, as a batch reports it.
        """
        executed_context, task_type = run.executed_context, run.task_type
        if run.update_calibration_parameters:
            merge_calib_data(self.task_context.state.calib_data, executed_context.calib_data)

        results: BatchTaskRunResults = {}
        for qid in qids:
            executed_task = executed_context.get_task(
                task_name=task_name, task_type=task_type, qid=qid
            )
            if run.update_calibration_parameters and executed_task.status.value == "completed":
                self._reconcile_published_parameters(executed_context, task_name, task_type, qid)
            # Keyed by canonical_qid so "Q01", "1" and MUX-distributed "1" share one
            # history; coupling IDs such as "0-1" are left unchanged by it.
            self._last_executed_task_id_by_qid[canonical_qid(qid)] = executed_task.task_id
            result = _extract_run_result(executed_context, executed_task, task_name, task_type, qid)
            if with_status:
                _add_batch_status(result, executed_task)
            results[qid] = result

        self._track_distributed_runs(executed_context, task_name, task_type, qids, invocation)
        return results

    def _track_distributed_runs(
        self,
        executed_context: TaskRunContext,
        task_name: str,
        task_type: str,
        qids: list[str],
        invocation: TaskInvocation | None = None,
    ) -> None:
        """Track runs a MUX-level task fanned out to qubits other than ``qids``."""
        self._distributed_runs.track(
            executed_context.task_result,
            task_name,
            task_type,
            qids,
            invocation,
            self._last_executed_task_id_by_qid,
            representative_of=self._mux_representative_of,
        )

    def _mux_representative_of(self, qid: str) -> str | None:
        """The pinned mapping's representative (local slot 0) of ``qid``'s MUX."""
        mapping = self.config.mux_mapping
        if mapping is None:
            return None
        mux_id = mapping.find_mux(qid)
        if mux_id is None:
            return None
        try:
            members = mapping.qids_of(mux_id)
        except MuxMappingError:
            return None
        return members[0] if members else None

    def forget_distributed_runs(
        self, task_name: str, invocation: TaskInvocation | None, qids: list[str]
    ) -> None:
        """Drop the runs an earlier run of the same call on ``qids`` distributed.

        A rerun replaces them; if it fails before distributing, its siblings must
        not see the previous run's outcome. The session also calls this before
        its own validation of a run.
        """
        self._distributed_runs.forget(task_name, invocation, qids)

    def distributed_run(
        self, task_name: str, qid: str, invocation: TaskInvocation | None = None
    ) -> DistributedRun | None:
        """The last MUX-distributed run of this call on ``qid``, if one was distributed.

        ``invocation`` names the planned call; runs without one share a single entry
        per task.
        """
        return self._distributed_runs.get(task_name, qid, invocation)

    def distributed_failure(
        self, task_name: str, qid: str, invocation: TaskInvocation | None = None
    ) -> DistributedRun | None:
        """The last MUX-distributed run of this call on ``qid``, only when it failed."""
        run = self.distributed_run(task_name, qid, invocation)
        return run if run is not None and run.failed else None

    def _reconcile_published_parameters(
        self, executed_context: TaskRunContext, task_name: str, task_type: str, qid: str
    ) -> None:
        """Remove aliases dropped by a rerun if the same task still owns them."""
        calib_data = [self.task_context.state.calib_data]
        if self._execution_record is not None:
            calib_data.append(self._execution_record.calib_data)
        self._published_parameters.reconcile(
            executed_context.state.get_published_parameter_names(task_name, task_type, qid),
            task_name,
            task_type,
            qid,
            calib_data,
        )

    def _ensure_task_in_workflow(
        self,
        task_name: str,
        task_type: str,
        qid: str,
        invocation: TaskInvocation | None = None,
    ) -> None:
        """Register a planned call in the session workflow; see :func:`ensure_planned_call`."""
        if ensure_planned_call(
            self.task_context.task_result, task_name, task_type, qid, invocation
        ):
            self.task_context.save()
