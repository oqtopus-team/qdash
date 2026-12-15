"""Run the calibration tasks of one Execution.

:class:`ExecutionRunner` creates the Execution's directories, opens its
:class:`~qdash.workflow.engine.execution.record.ExecutionRecord`, builds the
session :class:`~qdash.workflow.engine.task.context.TaskContext` and backend, runs
each task as a Prefect task, and merges the results back into the session context.
Hardware reservation, worker borrowing and publication belong to
``ExecutionRuntime`` in the service layer.
"""

from __future__ import annotations

import contextlib
import logging
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from prefect import get_run_logger

from qdash.common.mux_mapping import canonical_qid
from qdash.plugin_sdk import TaskTypes
from qdash.workflow.backends.factory import create_backend_for_execution
from qdash.workflow.engine.execution.record import ExecutionRecord
from qdash.workflow.engine.task.context import TaskContext
from qdash.workflow.engine.task.history_recorder import TaskHistoryRecorder
from qdash.workflow.engine.task_parameters import (
    resolve_task_instance_params,
    should_update_calibration_parameters,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from prefect import Task

    from qdash.datamodel.task import BaseTaskResultModel
    from qdash.datamodel.task_invocation import TaskInvocation
    from qdash.plugin_sdk import BaseBackend, BaseTask
    from qdash.workflow.engine.config import CalibConfig
    from qdash.workflow.engine.task.snapshot_loader import SnapshotParameterLoader

logger = logging.getLogger(__name__)

TaskRunResult = dict[str, Any]
"""One task run's output parameters by name, plus its ``task_id``.

Output parameter names depend on the task, so the shape stays an open ``dict``: a
``TypedDict`` would reject reading a task's outputs such as ``result["qubit_frequency"]``.
A batch run's result also carries ``status`` (``"success"``, ``"failed"`` or the
run's own status) and, when the run has one, its ``error`` (failed) or ``message``.
"""

BatchTaskRunResults = dict[str, TaskRunResult]
"""Each qid of a batch run to that run's :data:`TaskRunResult`."""


@dataclass(frozen=True)
class DistributedRun:
    """A MUX-level task run on a qubit it was distributed to.

    Attributes:
        representative_qid: Canonical qid of the representative whose run distributed it.
        task_id: The distributed run's task id.
        failed: Whether the distributed run failed.
        error: The run's failure message; empty when it did not fail.
    """

    representative_qid: str
    task_id: str
    failed: bool
    error: str = ""


class GitHubConfigSource(Protocol):
    """The part of a GitHub integration the runner uses to pull config.

    Declared here so the engine does not import the service layer.
    """

    def check_credentials(self) -> bool:
        """Return whether GitHub credentials are configured."""
        ...

    def pull_config(self) -> str | None:
        """Pull the configuration and return the commit id, if any."""
        ...


def _attach_task_ids(exc: Exception, task_ids: Mapping[str, str]) -> None:
    """Record the failed runs' task ids on the exception for the call result."""
    # Some builtin exceptions reject attributes; the result then lacks the id.
    with contextlib.suppress(AttributeError, TypeError):
        vars(exc)["qdash_task_ids"] = dict(task_ids)


def _workflow_key(
    task_name: str, invocation: TaskInvocation | None
) -> tuple[str, str | None, str | None]:
    if invocation is None:
        return (task_name, None, None)
    return (task_name, invocation.step_id, invocation.call_id)


class ExecutionRunner:
    """Run calibration tasks inside one Execution.

    This class handles:
    - Directory structure creation
    - ExecutionRecord, TaskContext and Backend initialization
    - Prefect task execution and merging results into the session context

    Example:
        ```python
        config = CalibConfig(
            username="alice",
            project_id="proj-1",
            chip_id="64Qv3",
            qids=["0", "1"],
            execution_id="20240101-001",
        )
        runner = ExecutionRunner(config)
        runner.initialize()

        # Use runner components
        runner.execution_record.save()
        runner.task_context.get_task(...)
        runner.backend.connect()
        ```
    """

    def __init__(
        self,
        config: CalibConfig,
        github_integration: GitHubConfigSource | None = None,
        snapshot_loader: SnapshotParameterLoader | None = None,
        *,
        github_pull_fn: Callable[[], str | None] | None = None,
    ) -> None:
        """Initialize the session manager.

        Args:
            config: Session configuration
            github_integration: Optional GitHub integration for config pull.
                Used only when ``github_pull_fn`` is not given.
            snapshot_loader: Optional snapshot parameter loader for re-execution
            github_pull_fn: Optional callback that pulls the configuration and
                returns its commit id, or None when nothing was pulled. It owns
                the credential check.
        """
        self.config = config
        self.github_integration = github_integration
        self._github_pull_fn = github_pull_fn
        self._snapshot_loader = snapshot_loader
        self._source_task_id: str | None = None

        # Session components (initialized in initialize())
        self._execution_record: ExecutionRecord | None = None
        self._task_context: TaskContext | None = None
        self._backend: BaseBackend | None = None
        self._initialized = False

        # Task execution state
        self._last_executed_task_id_by_qid: dict[str, str] = {}
        # (canonical sibling qid, planned call) -> last MUX-distributed run. The call
        # identity keeps two calls of one task in a step from overwriting each other.
        self._distributed_runs: dict[
            tuple[str, tuple[str, str | None, str | None]], DistributedRun
        ] = {}
        self._published_names_by_task: dict[tuple[str, str, str], set[str]] = {}
        self._published_name_owner: dict[tuple[str, str, str], tuple[str, str, str]] = {}

    @property
    def execution_record(self) -> ExecutionRecord:
        """Get the ExecutionRecord instance."""
        if self._execution_record is None:
            raise RuntimeError("Session not initialized. Call initialize() first.")
        return self._execution_record

    @property
    def task_context(self) -> TaskContext:
        """Get the TaskContext instance."""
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
    def is_initialized(self) -> bool:
        """Check if the session is initialized."""
        return self._initialized

    def _create_history_recorder(self) -> TaskHistoryRecorder:
        """Create a TaskHistoryRecorder with optional provenance tracking.

        Returns:
            TaskHistoryRecorder configured based on enable_provenance_tracking
        """
        provenance_recorder = None
        if self.config.enable_provenance_tracking:
            from qdash.workflow.engine.task.provenance_recorder import (
                ProvenanceRecorder,
            )

            provenance_recorder = ProvenanceRecorder()

        return TaskHistoryRecorder(provenance_recorder=provenance_recorder)

    def initialize(self) -> None:
        """Initialize the calibration session.

        This method:
        1. Creates directory structure
        2. Pulls config from GitHub (if configured)
        3. Initializes ExecutionRecord
        4. Initializes TaskContext
        5. Initializes Backend and connects it when this session executes hardware tasks
        """
        if self._initialized:
            return

        config = self.config
        logger = get_run_logger()

        # Create directory structure
        self._create_directories()

        # Pull config from GitHub if requested
        if config.enable_github_pull:
            self._pull_github_config(logger)

        # Initialize ExecutionRecord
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
            # Initialize TaskContext with optional provenance tracking
            self._task_context = TaskContext(
                username=config.username,
                execution_id=config.execution_id,
                qids=config.qids,
                calib_dir=config.calib_data_path,
                history_recorder=self._create_history_recorder(),
                force_update_params=config.force_update_params,
                mux_mapping=config.mux_mapping,
            )

            # Initialize Backend
            self._backend = self._create_backend()
            if config.connect_backend:
                self._backend.connect()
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

    def _create_directories(self) -> None:
        """Create the backend-neutral execution directory structure.

        Backend-specific directories, such as a calibration note directory or a
        readout classifier directory, are created by the backend that uses them.
        """
        config = self.config
        Path(config.calib_data_path).mkdir(parents=True, exist_ok=True)
        Path(f"{config.calib_data_path}/task").mkdir(exist_ok=True)
        Path(f"{config.calib_data_path}/fig").mkdir(exist_ok=True)
        Path(f"{config.calib_data_path}/calib").mkdir(exist_ok=True)

    def _pull_github_config(self, logger: Any) -> None:
        """Pull configuration from GitHub and record its commit id on the note."""
        if self._github_pull_fn is not None:
            commit_id = self._github_pull_fn()
        elif self.github_integration is not None and self.github_integration.check_credentials():
            commit_id = self.github_integration.pull_config()
        else:
            logger.warning("GitHub credentials not configured, skipping pull")
            return
        if commit_id is not None and commit_id != "" and self.config.note is not None:
            self.config.note["config_commit_id"] = commit_id

    def _create_backend(self) -> BaseBackend:
        """Create the session backend; requires an initialized TaskContext."""
        if self._task_context is None:
            raise RuntimeError("TaskContext must be initialized first")
        return create_backend_for_execution(self.config, self._task_context.id)

    # =========================================================================
    # Task Execution
    # =========================================================================

    def run_task(
        self,
        task_name: str,
        qid: str,
        parameters: Mapping[str, Any] | None = None,
        upstream_id: str | None = None,
        invocation: TaskInvocation | None = None,
    ) -> TaskRunResult:
        """Run a calibration task.

        This is the main entry point for task execution. The flow is:
        1. Create task instance
        2. Prepare execution context
        3. Execute via Prefect task
        4. Merge results back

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
        # Forget first: a rerun that fails while being prepared must not leave the
        # previous run's outcome for its siblings.
        self.forget_distributed_runs(task_name, invocation, [qid])
        task_instance, task_type, update_calibration_parameters = self._plan_task_run(
            task_name, [qid], parameters, invocation
        )
        exec_context = self._prepare_execution_context(
            qid,
            upstream_id,
            update_calibration_parameters=update_calibration_parameters,
        )
        planned_ids = self._register_planned_runs(
            exec_context, task_name, task_type, [qid], invocation
        )
        try:
            executed_context = self._run_prefect_task(task_instance, exec_context, qid)
        except Exception as exc:
            self._fail_running_tasks(exec_context, task_name, task_type, [qid], exc)
            _attach_task_ids(exc, planned_ids)
            # A representative rejected after MUX distribution has already recorded
            # its siblings' runs on the context it was given.
            self._track_distributed_runs(exec_context, task_name, task_type, [qid], invocation)
            raise

        return self._merge_and_extract_results(
            executed_context,
            task_name,
            task_type,
            qid,
            update_calibration_parameters=update_calibration_parameters,
            invocation=invocation,
        )

    def run_task_batch(
        self,
        task_name: str,
        qids: list[str],
        parameters: Mapping[str, Any] | None = None,
        upstream_id: str | None = None,
        invocation: TaskInvocation | None = None,
    ) -> BatchTaskRunResults:
        """Run one calibration task for a batch of qubits.

        ``update_calibration_parameters`` in the service's task settings controls whether
        validated outputs replace current calibration parameters. A call-level value in
        ``parameters`` takes precedence. Unlike :meth:`run_task`, each result also
        carries the run's ``status`` and, when set, its ``error`` or ``message``.
        """
        if not qids:
            return {}

        self.forget_distributed_runs(task_name, invocation, qids)
        task_instance, task_type, update_calibration_parameters = self._plan_task_run(
            task_name, qids, parameters, invocation
        )
        exec_context = self._prepare_batch_execution_context(
            qids,
            upstream_id,
            update_calibration_parameters=update_calibration_parameters,
        )
        planned_ids = self._register_planned_runs(
            exec_context, task_name, task_type, qids, invocation
        )
        try:
            executed_context = self._run_prefect_batch_task(task_instance, exec_context, qids)
        except Exception as exc:
            self._fail_running_tasks(exec_context, task_name, task_type, qids, exc)
            _attach_task_ids(exc, planned_ids)
            self._track_distributed_runs(exec_context, task_name, task_type, qids, invocation)
            raise

        return self._merge_and_extract_batch_results(
            executed_context,
            task_name,
            task_type,
            qids,
            update_calibration_parameters=update_calibration_parameters,
            invocation=invocation,
        )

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
        exec_context: TaskContext,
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

        See :func:`~qdash.workflow.engine.task_parameters.resolve_task_instance_params`
        for the parameter precedence.
        """
        from qdash.workflow.calibtasks.active_protocols import generate_task_instances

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

        See :func:`~qdash.workflow.engine.task_parameters.should_update_calibration_parameters`.
        """
        return should_update_calibration_parameters(
            task_name,
            task_parameters=self.config.task_parameters,
            parameters=parameters,
        )

    def _prepare_execution_context(
        self,
        qid: str,
        upstream_id: str | None,
        *,
        update_calibration_parameters: bool,
    ) -> TaskContext:
        """Prepare a TaskContext for task execution on one qid.

        This is the batch context for ``[qid]``: the same calibration data copy
        and upstream task dependency.
        """
        return self._prepare_batch_execution_context(
            [qid], upstream_id, update_calibration_parameters=update_calibration_parameters
        )

    def _prepare_batch_execution_context(
        self,
        qids: list[str],
        upstream_id: str | None,
        *,
        update_calibration_parameters: bool,
    ) -> TaskContext:
        """Prepare a TaskContext for batch task execution."""
        from copy import deepcopy

        from qdash.datamodel.task import CalibDataModel

        config = self.config
        exec_context = TaskContext(
            username=config.username,
            execution_id=config.execution_id,
            qids=qids,
            calib_dir=self.task_context.calib_dir,
            history_recorder=self._create_history_recorder(),
            snapshot_loader=self._snapshot_loader,
            source_task_id=self._source_task_id,
            force_update_params=config.force_update_params,
            update_calibration_parameters=update_calibration_parameters,
            mux_mapping=config.mux_mapping,
        )

        relevant_qids: list[str] = []
        for qid in qids:
            relevant_qids.extend(self._get_relevant_qubit_ids(qid))
        relevant_qids = list(dict.fromkeys(relevant_qids))

        exec_context.state.calib_data = CalibDataModel(
            qubit={
                q: deepcopy(self.task_context.calib_data.qubit[q])
                for q in relevant_qids
                if q in self.task_context.calib_data.qubit
            },
            coupling={
                q: deepcopy(self.task_context.calib_data.coupling[q])
                for q in qids
                if q in self.task_context.calib_data.coupling
            },
        )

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
        exec_context: TaskContext,
        task_name: str,
        task_type: str,
        qids: list[str],
        error: Exception,
    ) -> None:
        """Fail the runs a Prefect timeout left running, keeping ``error`` as the cause.

        On ``timeout_seconds`` Prefect cancels the task with a ``BaseException`` the
        executor does not catch, then raises ``TaskRunTimeoutError`` here. Without
        this, the runs stay ``running`` and the execution's completion later
        overwrites the timeout with a generic message. A failure here is logged and
        never replaces ``error``; termination signals are ``BaseException`` and do
        not reach this path.
        """
        try:
            record = exec_context.executor.fail_running_tasks(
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
        exec_context: TaskContext,
        qid: str,
    ) -> TaskContext:
        """Execute task via Prefect and return executed context."""
        from qdash.workflow.engine.task_runner import execute_dynamic_task_by_qid_service

        return self._invoke_prefect_task(
            execute_dynamic_task_by_qid_service, task_instance, exec_context, qid=qid
        )

    def _run_prefect_batch_task(
        self,
        task_instance: BaseTask,
        exec_context: TaskContext,
        qids: list[str],
    ) -> TaskContext:
        """Execute a batch task via Prefect and return executed context."""
        from qdash.workflow.engine.task_runner import execute_dynamic_task_batch_service

        return self._invoke_prefect_task(
            execute_dynamic_task_batch_service, task_instance, exec_context, qids=qids
        )

    def _invoke_prefect_task(
        self,
        prefect_task: Task[..., tuple[ExecutionRecord, TaskContext]],
        task_instance: BaseTask,
        exec_context: TaskContext,
        **targets: Any,
    ) -> TaskContext:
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

    def _merge_and_extract_results(
        self,
        executed_context: TaskContext,
        task_name: str,
        task_type: str,
        qid: str,
        *,
        update_calibration_parameters: bool = True,
        invocation: TaskInvocation | None = None,
    ) -> TaskRunResult:
        """Merge execution results back to main context and extract output."""
        self._merge_calib_data(executed_context, update_calibration_parameters)
        _, result = self._track_and_extract(
            executed_context, task_name, task_type, qid, update_calibration_parameters
        )
        self._track_distributed_runs(executed_context, task_name, task_type, [qid], invocation)
        return result

    def _merge_and_extract_batch_results(
        self,
        executed_context: TaskContext,
        task_name: str,
        task_type: str,
        qids: list[str],
        *,
        update_calibration_parameters: bool = True,
        invocation: TaskInvocation | None = None,
    ) -> BatchTaskRunResults:
        """Merge batch execution results back to main context and extract outputs."""
        self._merge_calib_data(executed_context, update_calibration_parameters)

        results: BatchTaskRunResults = {}
        for qid in qids:
            executed_task, result = self._track_and_extract(
                executed_context, task_name, task_type, qid, update_calibration_parameters
            )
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
            results[qid] = result

        self._track_distributed_runs(executed_context, task_name, task_type, qids, invocation)
        return results

    def _merge_calib_data(
        self, executed_context: TaskContext, update_calibration_parameters: bool
    ) -> None:
        """Copy the executed context's calibration data into the session context."""
        if not update_calibration_parameters:
            return
        self.task_context.state.calib_data.qubit.update(executed_context.calib_data.qubit)
        self.task_context.state.calib_data.coupling.update(executed_context.calib_data.coupling)

    def _track_and_extract(
        self,
        executed_context: TaskContext,
        task_name: str,
        task_type: str,
        qid: str,
        update_calibration_parameters: bool,
    ) -> tuple[BaseTaskResultModel, TaskRunResult]:
        """Track one executed run for upstream dependency and extract its outputs.

        Returns:
            The executed task and its output parameters with ``task_id``.
        """
        executed_task = executed_context.get_task(task_name=task_name, task_type=task_type, qid=qid)
        if update_calibration_parameters and executed_task.status.value == "completed":
            self._reconcile_published_parameters(executed_context, task_name, task_type, qid)
        # Keyed by canonical_qid so "Q01", "1" and MUX-distributed "1" share one
        # history; coupling IDs such as "0-1" are left unchanged by it.
        self._last_executed_task_id_by_qid[canonical_qid(qid)] = executed_task.task_id

        result = executed_context.state.get_output_parameter_by_task_name(
            task_name, task_type=task_type, qid=qid
        )
        result["task_id"] = executed_task.task_id
        return executed_task, dict(result)

    def _track_distributed_runs(
        self,
        executed_context: TaskContext,
        task_name: str,
        task_type: str,
        qids: list[str],
        invocation: TaskInvocation | None = None,
    ) -> None:
        """Track runs a MUX-level task fanned out to qubits other than ``qids``.

        The execution context is fresh per call, so a run of ``task_name`` on
        another qubit came from this call's MUX distribution. Tracking it lets
        that qubit's next task chain to its own run, not the representative's,
        and lets the step stop that qubit's later calls when its run failed.
        """
        if task_type != TaskTypes.QUBIT:
            return
        targets = {canonical_qid(qid) for qid in qids}
        call_key = _workflow_key(task_name, invocation)
        # Only a single-target run has one representative to attribute failures to.
        representative = canonical_qid(qids[0]) if len(qids) == 1 else None
        for qid, tasks in executed_context.task_result.qubit_tasks.items():
            key = canonical_qid(qid)
            if key in targets:
                continue
            for task in tasks:
                if task.name != task_name:
                    continue
                self._last_executed_task_id_by_qid[key] = task.task_id
                if representative is None:
                    continue
                failed = task.status.value == "failed"
                self._distributed_runs[(key, call_key)] = DistributedRun(
                    representative_qid=representative,
                    task_id=task.task_id,
                    failed=failed,
                    error=(task.message or "failed") if failed else "",
                )

    def forget_distributed_runs(
        self, task_name: str, invocation: TaskInvocation | None, qids: list[str]
    ) -> None:
        """Drop the runs an earlier run of the same call on ``qids`` distributed.

        A rerun replaces them; if it fails before distributing, its siblings must
        not see the previous run's outcome. The session also calls this before
        its own validation of a run.
        """
        call_key = _workflow_key(task_name, invocation)
        representatives = {canonical_qid(qid) for qid in qids}
        stale = [
            key
            for key, run in self._distributed_runs.items()
            if key[1] == call_key and run.representative_qid in representatives
        ]
        for key in stale:
            del self._distributed_runs[key]

    def distributed_run(
        self, task_name: str, qid: str, invocation: TaskInvocation | None = None
    ) -> DistributedRun | None:
        """The last MUX-distributed run of this call on ``qid``, if one was distributed.

        ``invocation`` names the planned call; runs without one share a single entry
        per task.
        """
        return self._distributed_runs.get(
            (canonical_qid(qid), _workflow_key(task_name, invocation))
        )

    def distributed_failure(
        self, task_name: str, qid: str, invocation: TaskInvocation | None = None
    ) -> DistributedRun | None:
        """The last MUX-distributed run of this call on ``qid``, only when it failed."""
        run = self.distributed_run(task_name, qid, invocation)
        return run if run is not None and run.failed else None

    def _reconcile_published_parameters(
        self, executed_context: TaskContext, task_name: str, task_type: str, qid: str
    ) -> None:
        """Remove aliases dropped by a rerun if the same task still owns them."""
        published_names = executed_context.state.get_published_parameter_names(
            task_name, task_type, qid
        )
        if task_type not in (TaskTypes.QUBIT, TaskTypes.COUPLING):
            return
        task_key = (task_name, task_type, qid)
        previous_names = self._published_names_by_task.get(task_key, set())
        calib_data = [self.task_context.state.calib_data]
        if self._execution_record is not None:
            calib_data.append(self._execution_record.calib_data)
        for name in previous_names - published_names:
            owner_key = (task_type, qid, name)
            if self._published_name_owner.get(owner_key) == task_key:
                for current in calib_data:
                    data = current.qubit if task_type == TaskTypes.QUBIT else current.coupling
                    data.get(qid, {}).pop(name, None)
                del self._published_name_owner[owner_key]
        for name in published_names:
            self._published_name_owner[(task_type, qid, name)] = task_key
        self._published_names_by_task[task_key] = published_names

    def _ensure_task_in_workflow(
        self,
        task_name: str,
        task_type: str,
        qid: str,
        invocation: TaskInvocation | None = None,
    ) -> None:
        """Register a planned call in the session's workflow structure.

        Entries are keyed by task name and call identity, so repeated calls of
        one task in a step are each listed; repeated runs of the same call are not.
        """
        from qdash.datamodel.task import (
            CouplingTaskModel,
            GlobalTaskModel,
            QubitTaskModel,
            SystemTaskModel,
        )

        # Mapping: task_type -> (model_class, collection_attr, uses_qid_key)
        _type_map: dict[str, tuple[type, str, bool]] = {
            "qubit": (QubitTaskModel, "qubit_tasks", True),
            "coupling": (CouplingTaskModel, "coupling_tasks", True),
            "global": (GlobalTaskModel, "global_tasks", False),
            "system": (SystemTaskModel, "system_tasks", False),
        }

        entry = _type_map.get(task_type)
        if entry is None:
            return

        model_cls, attr, uses_qid_key = entry
        collection = getattr(self.task_context.task_result, attr)
        key = _workflow_key(task_name, invocation)
        existing = collection.get(qid, []) if uses_qid_key else collection
        if key in {_workflow_key(t.name, t.invocation) for t in existing}:
            return
        if uses_qid_key:
            new_task = model_cls(name=task_name, upstream_id="", qid=qid, invocation=invocation)
            collection.setdefault(qid, []).append(new_task)
        else:
            new_task = model_cls(name=task_name, upstream_id="", invocation=invocation)
            collection.append(new_task)

        # Save updated workflow
        self.task_context.save()

    def _get_relevant_qubit_ids(self, qid: str) -> list[str]:
        """Get the list of qubit IDs relevant to a task execution."""
        if "-" in qid:
            return qid.split("-")
        return [qid]
