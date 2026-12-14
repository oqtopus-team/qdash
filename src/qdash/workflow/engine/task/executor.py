"""TaskExecutor for executing calibration tasks.

This module provides the TaskExecutor class that handles the execution
of calibration tasks including preprocessing, running, and postprocessing.

The TaskExecutor is responsible for the complete task execution lifecycle:
- Task state management via TaskStateManager
- Effective input resolution via TaskInputResolver
- Result validation via TaskResultProcessor
- History recording via TaskHistoryRecorder
- Backend-specific save processing
"""

import logging
import traceback
from contextlib import AbstractContextManager, nullcontext
from typing import TYPE_CHECKING, Any

from qdash.common.plugins import emit_event, require_allowed
from qdash.datamodel.quality_metrics import QUALITY_METRIC_R2
from qdash.datamodel.task import BaseTaskResultModel, TaskStatusModel
from qdash.plugin_sdk import (
    BeforeTaskEvent,
    InterceptDecision,
    PostProcessResult,
    PreProcessResult,
    RunResult,
    TaskCompletedEvent,
    TaskFailedEvent,
)
from qdash.repository import FilesystemCalibDataSaver
from qdash.workflow.calibtasks.raw_data import to_netcdf_artifacts
from qdash.workflow.engine.task.backend_saver import BackendSaver
from qdash.workflow.engine.task.history_recorder import TaskHistoryRecorder
from qdash.workflow.engine.task.input_resolver import TaskInputResolver
from qdash.workflow.engine.task.mux_distributor import MuxDistributor
from qdash.workflow.engine.task.plugin_overrides import apply_task_overrides
from qdash.workflow.engine.task.postprocess_policy import evaluate_r2, store_output_parameters
from qdash.workflow.engine.task.progress_reporting import capture_task_progress
from qdash.workflow.engine.task.result_processor import (
    FidelityValidationError,
    R2ValidationError,
    TaskResultProcessor,
)
from qdash.workflow.engine.task.snapshot_loader import SnapshotParameterLoader
from qdash.workflow.engine.task.state_manager import TaskStateManager
from qdash.workflow.engine.task.types import (
    BackendProtocol,
    PostprocessValidationError,
    TaskExecutionError,
    TaskExecutionResult,
    TaskProtocol,
    truncate_stack_trace,
)

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash.common.mux_mapping import MuxMapping
    from qdash.plugin_sdk import BaseBackend
    from qdash.workflow.engine.execution.record import ExecutionRecord


class TaskExecutor:
    """Executor for calibration tasks.

    This class handles the complete task execution lifecycle:
    - Task lifecycle (start, preprocess, run, postprocess, end)
    - Figure and raw data saving
    - R² and fidelity validation
    - State updates via TaskStateManager
    - History recording via TaskHistoryRecorder
    - Backend-specific save processing

    Attributes
    ----------
    state_manager : TaskStateManager
        Manager for task state
    result_processor : TaskResultProcessor
        Processor for result validation
    history_recorder : TaskHistoryRecorder
        Recorder for task history
    data_saver : FilesystemCalibDataSaver
        Saver for figures and raw data
    execution_id : str
        Current execution ID
    username : str
        Current username
    calib_dir : str
        Calibration data directory

    """

    def __init__(
        self,
        state_manager: TaskStateManager,
        calib_dir: str,
        execution_id: str,
        task_manager_id: str,
        username: str = "admin",
        result_processor: TaskResultProcessor | None = None,
        history_recorder: TaskHistoryRecorder | None = None,
        data_saver: FilesystemCalibDataSaver | None = None,
        snapshot_loader: SnapshotParameterLoader | None = None,
        source_task_id: str | None = None,
        force_update_params: bool = False,
        update_calibration_parameters: bool = True,
        mux_mapping: "MuxMapping | None" = None,
    ) -> None:
        self.state_manager = state_manager
        self.execution_id = execution_id
        self.task_manager_id = task_manager_id
        self.username = username
        self.calib_dir = calib_dir
        self.result_processor = result_processor or TaskResultProcessor()
        self.history_recorder = history_recorder or TaskHistoryRecorder()
        self.data_saver = data_saver or FilesystemCalibDataSaver(calib_dir)
        self._source_task_id = source_task_id
        self._input_resolver = TaskInputResolver(state_manager, snapshot_loader)
        self._backend_saver = BackendSaver(
            state_manager=state_manager,
            username=username,
            calib_dir=calib_dir,
            task_manager_id=task_manager_id,
            force_update_params=force_update_params,
            update_calibration_parameters=update_calibration_parameters,
        )
        # The run in progress, for the plugin events it emits.
        self._event_backend: BaseBackend | None = None
        self._event_record: ExecutionRecord | None = None
        self._mux_distributor = MuxDistributor(
            state_manager=state_manager,
            execution_id=execution_id,
            result_processor=self.result_processor,
            data_saver=self.data_saver,
            history_recorder=self.history_recorder,
            backend_saver=self._backend_saver,
            mux_mapping=mux_mapping,
            input_resolver=self._input_resolver,
            on_outcome=self._emit_distributed_event,
        )

    def execute_task(
        self,
        task: TaskProtocol,
        backend: "BaseBackend",
        qid: str,
    ) -> dict[str, Any]:
        """Execute a task without ExecutionRecord (for testing)."""
        _, result = self.execute(task=task, backend=backend, qid=qid)
        return {
            "task_name": result.task_name,
            "task_type": result.task_type,
            "qid": result.qid,
            "success": result.success,
            "message": result.message,
            "output_parameters": result.output_parameters,
            "r2": result.r2,
        }

    def execute(
        self,
        task: TaskProtocol,
        backend: "BaseBackend",
        qid: str,
        execution_record: "ExecutionRecord | None" = None,
    ) -> tuple["ExecutionRecord | None", TaskExecutionResult]:
        """Execute a task with full lifecycle management.

        This is the single entry point for task execution. When execution_record
        is None, history recording, execution updates, backend saves, and MUX
        distribution are skipped (useful for testing).

        Parameters
        ----------
        task : TaskProtocol
            The task to execute
        backend : BaseBackend
            The backend to use
        qid : str
            The qubit ID
        execution_record : ExecutionRecord | None
            The execution record (None for test-only mode)

        Returns
        -------
        tuple[ExecutionRecord | None, TaskExecutionResult]
            Updated execution record and task execution result
        """
        task_name = task.get_name()
        task_type = task.get_task_type()
        self._set_event_scope(backend, execution_record)

        result = TaskExecutionResult(task_name=task_name, task_type=task_type, qid=qid)

        try:
            self._start_task(task_name, task_type, qid)
            decision = self._require_task_allowed(task_name, qid)
            apply_task_overrides(task, decision.overrides)
            self._require_mux_mapping(task, execution_record)

            execution_record, initial_run_parameters = self._prepare_inputs(
                task, backend, qid, execution_record
            )
            run_result = self._run_with_progress(
                task, backend, qid, execution_record, initial_run_parameters
            )
            result.r2 = run_result.r2 if run_result else None
            if run_result is not None and run_result.r2 is not None:
                self._record_r2_metric(task_name, task_type, qid, run_result.r2.get(qid))

            if run_result is None:
                self._mark_completed(result, "No run result", "Completed without run result")
                return execution_record, result

            # Save raw Qubex results before task-specific postprocessing.
            self._save_raw_data(self._extract_raw_data(task, run_result), task_name, task_type, qid)

            postprocess_result = self._run_postprocess(task, backend, run_result, qid)
            if postprocess_result:
                result.output_parameters = self._apply_postprocess_and_distribute(
                    task, backend, run_result, postprocess_result, qid, execution_record
                )

            self._mark_completed(result, f"{task_name} is completed", "Completed")
            if execution_record is not None:
                execution_record = self._update_execution(execution_record)

        except (R2ValidationError, FidelityValidationError, ValueError) as e:
            self._record_failure(result, e)
            raise

        except Exception as e:
            self._record_failure(result, e)
            raise TaskExecutionError(f"Task {task_name} failed: {e}") from e

        finally:
            self.state_manager.end_task(task_name, task_type, qid)
            if execution_record is not None:
                self._record_task_history(task_name, task_type, qid, execution_record)
                execution_record = self._finalize_execution(execution_record)

        result.calib_data_delta = self.state_manager.calib_data

        return execution_record, result

    def execute_batch(
        self,
        task: TaskProtocol,
        backend: "BaseBackend",
        qids: list[str],
        execution_record: "ExecutionRecord | None" = None,
    ) -> tuple["ExecutionRecord | None", dict[str, TaskExecutionResult]]:
        """Execute a task once with batch_run, then postprocess each qid.

        This path is for hardware-aware batch experiments where splitting the qids into
        isolated task runs can cause device resource collisions. The task's ``batch_run``
        is called exactly once for the provided qids.
        """
        task_name = task.get_name()
        task_type = task.get_task_type()
        self._set_event_scope(backend, execution_record)
        results = {
            qid: TaskExecutionResult(task_name=task_name, task_type=task_type, qid=qid)
            for qid in qids
        }
        started_qids: list[str] = []
        terminal_qids: set[str] = set()
        self._reject_batch_input_overrides(task)

        try:
            for qid in qids:
                self._start_task(task_name, task_type, qid)
                started_qids.append(qid)
            # A plugin before-hook that stops one qid stops the whole batch. The run is
            # shared, so each qid's overrides apply to it, later qids winning.
            decisions = [self._require_task_allowed(task_name, qid) for qid in qids]
            for decision in decisions:
                apply_task_overrides(task, decision.overrides, batch=True)

            # Reject the whole batch before any hardware work so every qid is
            # recorded as failed once and nothing is saved.
            self._require_mux_mapping(task, execution_record)

            execution_record = self._prepare_batch_inputs(task, backend, qids, execution_record)
            with self._progress_context(backend, task, qids, execution_record):
                run_result = task.batch_run(backend, qids)
            self._record_batch_r2(results, run_result)

            if run_result is None:
                for qid, result in results.items():
                    self._mark_completed(result, "No run result", "Completed without run result")
                    terminal_qids.add(qid)
                return execution_record, results

            raw_data_by_qid = self._extract_batch_raw_data(task, backend, run_result, qids)
            for qid in qids:
                self._save_raw_data(raw_data_by_qid[qid], task_name, task_type, qid)

            self._postprocess_batch(
                task, backend, run_result, results, execution_record, terminal_qids
            )
            if execution_record is not None:
                execution_record = self._update_execution(execution_record)

        except Exception as e:
            # A qid whose own outcome is already recorded and emitted keeps it; only the
            # others take this batch error.
            for qid, result in results.items():
                if qid not in terminal_qids:
                    self._record_failure(result, e)
            if isinstance(e, (R2ValidationError, FidelityValidationError, ValueError)):
                raise
            raise TaskExecutionError(f"Task {task_name} batch failed: {e}") from e

        finally:
            for qid in started_qids:
                self.state_manager.end_task(task_name, task_type, qid)
                if execution_record is not None:
                    self._record_task_history(task_name, task_type, qid, execution_record)
            if execution_record is not None:
                execution_record = self._finalize_execution(execution_record)

        for result in results.values():
            result.calib_data_delta = self.state_manager.calib_data

        return execution_record, results

    def fail_running_tasks(
        self,
        task_name: str,
        task_type: str,
        qids: "Sequence[str]",
        error: Exception,
        execution_record: "ExecutionRecord | None" = None,
        *,
        backend: "BaseBackend | None" = None,
    ) -> "ExecutionRecord | None":
        """Record ``error`` on the qids whose task is still running, and end them.

        A Prefect task timeout cancels the task with a ``BaseException`` that
        ``execute`` and ``execute_batch`` do not catch, so their runs stay
        ``running`` and Prefect raises the timeout to the caller instead. The
        caller passes that error here. Qids already completed, failed or never
        started are left alone, so an error ``execute`` has already recorded is
        not recorded or emitted twice. A storage error while recording one qid is
        logged and the remaining qids are still failed and recorded.

        Call it from the ``except`` block handling ``error`` so the active
        traceback is recorded.

        Returns:
            ``execution_record``, finalized when a run was failed.
        """
        running = [
            qid
            for qid in qids
            if (task := self._find_task(task_name, task_type, qid)) is not None
            and task.status == TaskStatusModel.RUNNING
        ]
        if not running:
            return execution_record
        if backend is not None:
            self._set_event_scope(backend, execution_record)
        for qid in running:
            # One qid's storage error must not leave the other timed-out runs running.
            try:
                result = TaskExecutionResult(task_name=task_name, task_type=task_type, qid=qid)
                self._record_failure(result, error)
                self.state_manager.end_task(task_name, task_type, qid)
                if execution_record is not None:
                    self._record_task_history(task_name, task_type, qid, execution_record)
            except Exception:
                logger.exception("Failed to record %s failure for qid=%s", task_name, qid)
        if execution_record is not None:
            execution_record = self._finalize_execution(execution_record)
        return execution_record

    def _find_task(self, task_name: str, task_type: str, qid: str) -> BaseTaskResultModel | None:
        """Return the qid's task, or None when it was never created."""
        try:
            return self.state_manager.get_task(task_name, task_type, qid)
        except ValueError:
            return None

    def _prepare_inputs(
        self,
        task: TaskProtocol,
        backend: "BaseBackend",
        qid: str,
        execution_record: "ExecutionRecord | None",
    ) -> tuple["ExecutionRecord | None", dict[str, Any]]:
        """Resolve one qid's effective inputs and run parameters before hardware work.

        Returns
        -------
        tuple[ExecutionRecord | None, dict[str, Any]]
            The updated execution record and the run parameters recorded at start,
            used to detect run-time changes.
        """
        task_name = task.get_name()
        task_type = task.get_task_type()

        # Apply snapshot overrides before preprocess so a complete snapshot
        # suppresses the database reload, then record the task start.
        self._input_resolver.apply_snapshot_if_configured(task, qid)
        if execution_record is not None:
            self._record_task_start(task, qid, execution_record)
            execution_record = self._update_execution(execution_record)

        preprocess_result = self._run_preprocess(task, backend, qid)
        if preprocess_result:
            self.state_manager.put_input_parameters(
                task_name, preprocess_result.input_parameters, task_type, qid
            )
            if execution_record is not None:
                execution_record = self._update_execution(execution_record)

        # Preprocess may have resolved database values or computed new ones
        # (e.g. SNR sweep for readout_amplitude); only inputs the workflow or
        # request explicitly overrode replace them, not the full snapshot.
        self._apply_input_overrides(task, task_name, task_type, qid)

        # Validate once after database/snapshot resolution and user overrides.
        # Task-specific preprocess/run code must not repair effective inputs.
        self._validate_effective_inputs(task)

        # Run parameters may derive from effective inputs (e.g. a sweep
        # narrowed by a stored frequency window), so resolve them only now
        # and refresh the RUNNING history record before hardware work.
        initial_run_parameters = self._input_resolver.resolve_and_record_run_parameters(
            task, backend, qid
        )
        if execution_record is not None:
            self._record_task_history(task_name, task_type, qid, execution_record)
            execution_record = self._update_execution(execution_record)

        return execution_record, initial_run_parameters

    def _run_with_progress(
        self,
        task: TaskProtocol,
        backend: "BaseBackend",
        qid: str,
        execution_record: "ExecutionRecord | None",
        initial_run_parameters: dict[str, Any],
    ) -> RunResult | None:
        """Apply the validated inputs, then run the task while reporting progress."""
        task.prepare_run(backend, qid)
        with self._progress_context(backend, task, [qid], execution_record):
            try:
                return self._run_task(task, backend, qid)
            finally:
                # Some defaults depend on calibration inputs resolved after task start.
                self._input_resolver.record_changed_run_parameters(
                    task, qid, initial_run_parameters
                )

    @staticmethod
    def _reject_batch_input_overrides(task: TaskProtocol) -> None:
        """Reject calibration input overrides, which batch execution cannot apply."""
        if task.input_overrides:
            raise ValueError(
                f"{task.get_name()} batch execution does not support calibration input "
                "overrides: " + ", ".join(sorted(task.input_overrides))
            )

    def _prepare_batch_inputs(
        self,
        task: TaskProtocol,
        backend: "BaseBackend",
        qids: list[str],
        execution_record: "ExecutionRecord | None",
    ) -> "ExecutionRecord | None":
        """Resolve each qid's run parameters and record every task start.

        Batch execution has no preprocess or input overrides, so run parameters
        resolve against the snapshot or initial inputs and the start record
        already carries them.
        """
        for qid in qids:
            self._input_resolver.apply_snapshot_if_configured(task, qid)
            self._input_resolver.resolve_and_record_batch_run_parameters(task, backend, qid)
            if execution_record is not None:
                self._record_task_start(task, qid, execution_record)

        if execution_record is not None:
            execution_record = self._update_execution(execution_record)
        return execution_record

    def _record_batch_r2(
        self, results: dict[str, TaskExecutionResult], run_result: RunResult | None
    ) -> None:
        """Split a batch run's R² by qid into each result and its quality metrics."""
        for qid, result in results.items():
            r2_value = run_result.r2.get(qid) if run_result and run_result.r2 is not None else None
            result.r2 = {qid: r2_value} if r2_value is not None else None
            self._record_r2_metric(result.task_name, result.task_type, qid, r2_value)

    def _postprocess_batch(
        self,
        task: TaskProtocol,
        backend: "BaseBackend",
        run_result: RunResult,
        results: dict[str, TaskExecutionResult],
        execution_record: "ExecutionRecord | None",
        terminal_qids: set[str],
    ) -> None:
        """Postprocess and persist each qid, recording validation failures per qid.

        Each qid whose completion or failure is recorded, and its event emitted, is added to
        ``terminal_qids``, so a later qid's error does not record and emit it again.
        """
        for qid, result in results.items():
            try:
                postprocess_result = self._run_postprocess(task, backend, run_result, qid)
                result.output_parameters = self._apply_postprocess_result(
                    task, backend, run_result, postprocess_result, qid, execution_record
                )
                self._mark_completed(result, f"{result.task_name} is completed", "Completed")
                terminal_qids.add(qid)
            except (R2ValidationError, FidelityValidationError, ValueError) as e:
                self._record_failure(result, e)
                terminal_qids.add(qid)

    def _start_task(self, task_name: str, task_type: str, qid: str) -> None:
        """Create the task record if needed and mark it as running."""
        self.state_manager.ensure_task_exists(task_name, task_type, qid)
        self.state_manager.start_task(task_name, task_type, qid)

    def _require_task_allowed(self, task_name: str, qid: str) -> InterceptDecision:
        """Ask the plugin before-hooks whether the task may run for ``qid``.

        Returns the allowing decision, whose ``overrides`` the caller applies to the task.
        Fail-open like the before-hooks themselves: a run whose backend or record cannot
        describe itself logs a warning and runs the task without asking or overrides.

        Raises:
            PluginInterceptionError: A before-hook stopped the task; the caller records it
                as the task's failure.
        """
        try:
            project_id, chip_id, backend = self._event_scope()
        except Exception as e:
            logger.warning("Cannot describe task %s for plugin before-hooks: %s", task_name, e)
            return InterceptDecision(allow=True)
        return require_allowed(
            BeforeTaskEvent(
                project_id=project_id,
                chip_id=chip_id,
                execution_id=self.execution_id,
                task_name=task_name,
                qid=qid,
                backend=backend,
            )
        )

    def _require_mux_mapping(
        self, task: TaskProtocol, execution_record: "ExecutionRecord | None"
    ) -> None:
        """Reject a MUX-level task before hardware work when no mapping is pinned.

        A MUX-level task fans its result out after it runs, which needs the
        execution's pinned mapping.
        """
        if execution_record is not None and getattr(task, "is_mux_level", False):
            self._mux_distributor.require_mapping(task.get_name())

    def _run_preprocess(
        self,
        task: TaskProtocol,
        backend: BackendProtocol,
        qid: str,
    ) -> PreProcessResult | None:
        """Run task preprocessing, returning None on failure."""
        try:
            return task.preprocess(backend, qid)
        except Exception as e:
            logger.warning("Preprocess failed for %s: %s", task.get_name(), e)
            return None

    def _run_task(
        self,
        task: TaskProtocol,
        backend: BackendProtocol,
        qid: str,
    ) -> RunResult | None:
        """Run the main task logic."""
        # Only the qubex_emulator backend acts here (opt-in validation faults); see BaseBackend.
        before_task_run = getattr(backend, "before_task_run", None)
        if callable(before_task_run):
            before_task_run(task.get_name(), qid)
        return task.run(backend, qid)

    def _run_postprocess(
        self,
        task: TaskProtocol,
        backend: BackendProtocol,
        run_result: RunResult,
        qid: str,
    ) -> PostProcessResult:
        """Run task postprocessing."""
        return task.postprocess(backend, self.execution_id, run_result, qid)

    def _progress_context(
        self,
        backend: BackendProtocol,
        task: TaskProtocol,
        qids: list[str],
        execution_record: "ExecutionRecord | None",
    ) -> AbstractContextManager[None]:
        """Capture backend progress for the active persisted task results."""
        if execution_record is None:
            return nullcontext()
        return capture_task_progress(
            backend=backend,
            task=task,
            qids=qids,
            state_manager=self.state_manager,
            history_recorder=self.history_recorder,
            project_id=execution_record.project_id,
        )

    def _extract_raw_data(self, task: TaskProtocol, run_result: RunResult) -> list[Any]:
        """Extract raw artifacts before task-specific postprocessing."""
        extractor = getattr(task, "extract_raw_data", None)
        if extractor is None:
            return []
        return list(extractor(run_result))

    def _extract_batch_raw_data(
        self,
        task: TaskProtocol,
        backend: BackendProtocol,
        run_result: RunResult,
        qids: list[str],
    ) -> dict[str, list[Any]]:
        """Extract raw artifacts grouped by qid before batch postprocessing."""
        extractor = getattr(task, "extract_batch_raw_data", None)
        if extractor is None:
            return {qid: [] for qid in qids}
        extracted = extractor(backend, run_result, qids)
        return {qid: list(extracted.get(qid, [])) for qid in qids}

    def _save_raw_data(self, raw_data: list[Any], task_name: str, task_type: str, qid: str) -> None:
        """Save raw artifacts and retain any paths already recorded."""
        if not raw_data:
            return
        new_paths = self.data_saver.save_raw_data(
            to_netcdf_artifacts(raw_data), task_name, task_type, qid
        )
        task_model = self.state_manager.get_task(task_name, task_type, qid)
        self.state_manager.set_raw_data_paths(
            task_name, task_type, qid, [*task_model.raw_data_path, *new_paths]
        )

    def _save_artifacts(
        self,
        postprocess_result: PostProcessResult,
        task_name: str,
        task_type: str,
        qid: str,
    ) -> None:
        """Save figures, and raw data unless raw data was already saved before postprocess."""
        if postprocess_result.figures:
            png_paths, json_paths = self.data_saver.save_figures(
                postprocess_result.figures, task_name, task_type, qid
            )
            self.state_manager.set_figure_paths(task_name, task_type, qid, png_paths, json_paths)

        if postprocess_result.raw_data:
            task_model = self.state_manager.get_task(task_name, task_type, qid)
            if not task_model.raw_data_path:
                self._save_raw_data(postprocess_result.raw_data, task_name, task_type, qid)

    def _mark_completed(
        self, result: TaskExecutionResult, status_message: str, result_message: str
    ) -> None:
        """Mark one qid's task as completed and reflect it in its result."""
        self.state_manager.update_task_status_to_completed(
            result.task_name, status_message, result.task_type, result.qid
        )
        result.success = True
        result.message = result_message
        self._emit_task_event(result, error=None)

    def _set_event_scope(
        self, backend: "BaseBackend", execution_record: "ExecutionRecord | None"
    ) -> None:
        """Remember the run whose task events this executor emits."""
        self._event_backend = backend
        self._event_record = execution_record

    def _event_scope(self) -> tuple[str | None, str | None, str]:
        """Return the project, chip, and backend of the run in progress, for plugin events."""
        record = self._event_record
        chip_id = record.chip_id if record is not None else None
        project_id = record.state_manager.project_id if record is not None else None
        backend = self._event_backend.name if self._event_backend is not None else ""
        return project_id, chip_id, backend

    def _emit_task_event(self, result: TaskExecutionResult, *, error: str | None) -> None:
        """Emit ``task.completed``, or ``task.failed`` with ``error``, to plugin hooks.

        Fail-open like the event bus: a run whose backend or record cannot describe itself
        logs a warning and emits nothing, and the task's outcome is unchanged.
        """
        try:
            project_id, chip_id, backend = self._event_scope()
        except Exception as e:
            logger.warning("Cannot describe task %s for plugin hooks: %s", result.task_name, e)
            return
        if error is None:
            event: TaskCompletedEvent | TaskFailedEvent = TaskCompletedEvent(
                project_id=project_id,
                chip_id=chip_id,
                execution_id=self.execution_id,
                task_name=result.task_name,
                qid=result.qid,
                backend=backend,
                status="completed",
            )
        else:
            event = TaskFailedEvent(
                project_id=project_id,
                chip_id=chip_id,
                execution_id=self.execution_id,
                task_name=result.task_name,
                qid=result.qid,
                backend=backend,
                error=error,
            )
        emit_event(event)

    def _emit_distributed_event(
        self, task_name: str, task_type: str, qid: str, error: str | None
    ) -> None:
        """Emit the event of a qid that a MUX-level task's result was fanned out to."""
        result = TaskExecutionResult(task_name=task_name, task_type=task_type, qid=qid)
        self._emit_task_event(result, error=error)

    def _record_failure(self, result: TaskExecutionResult, error: Exception) -> None:
        """Mark one qid's task as failed and reflect the error in its result.

        Must be called from the ``except`` block handling ``error`` so the active
        traceback is recorded.
        """
        stack_trace = traceback.format_exc()
        result.message = str(error)
        result.stack_trace = stack_trace
        self.state_manager.update_task_status_to_failed(
            result.task_name,
            result.message,
            result.task_type,
            result.qid,
            truncate_stack_trace(stack_trace),
        )
        self._emit_task_event(result, error=result.message)

    def _apply_snapshot_overrides(
        self,
        task: TaskProtocol,
        task_name: str,
        task_type: str,
        qid: str,
    ) -> None:
        """Apply snapshot parameter overrides from a previous execution."""
        self._input_resolver.apply_snapshot_overrides(task, task_name, task_type, qid)

    def _apply_input_overrides(
        self,
        task: TaskProtocol,
        task_name: str,
        task_type: str,
        qid: str,
    ) -> None:
        """Re-apply explicit calibration input overrides after preprocess."""
        self._input_resolver.apply_input_overrides(task, task_name, task_type, qid)

    @staticmethod
    def _validate_effective_inputs(task: TaskProtocol) -> None:
        """Validate declared effective inputs without mutating task parameters."""
        TaskInputResolver.validate_effective_inputs(task)

    def _record_task_start(
        self,
        task: TaskProtocol,
        qid: str,
        execution_record: "ExecutionRecord",
    ) -> None:
        """Record the RUNNING task in history.

        ``source_task_id`` is set immediately so the parent's ``re_executions``
        list includes this task while it is still running.
        """
        executed_task = self.state_manager.get_task(task.get_name(), task.get_task_type(), qid)
        self.history_recorder.record_task_result(executed_task, execution_record.to_datamodel())
        if self._source_task_id is not None and self._source_task_id != "":
            self.history_recorder.set_source_task_id(
                project_id=execution_record.project_id,
                task_id=executed_task.task_id,
                source_task_id=self._source_task_id,
            )

    def _record_task_history(
        self,
        task_name: str,
        task_type: str,
        qid: str,
        execution_record: "ExecutionRecord",
    ) -> None:
        """Record the task's current state in history."""
        self.history_recorder.record_task_result(
            self.state_manager.get_task(task_name, task_type, qid),
            execution_record.to_datamodel(),
        )

    def _finalize_execution(self, execution_record: "ExecutionRecord") -> "ExecutionRecord":
        """Snapshot chip history and merge the final calibration data."""
        self.history_recorder.create_chip_history_snapshot(
            self.username,
            chip_id=execution_record.chip_id,
            project_id=execution_record.project_id,
        )
        return self._update_execution(execution_record)

    def _record_r2_metric(
        self, task_name: str, task_type: str, qid: str, r2_value: float | None
    ) -> None:
        """Store a qid's R² as a task quality metric when the run reported one."""
        if r2_value is None:
            return
        task_model = self.state_manager.get_task(task_name, task_type, qid)
        task_model.quality_metrics[QUALITY_METRIC_R2] = float(r2_value)

    def _record_warnings(
        self, task_name: str, task_type: str, qid: str, postprocess_result: PostProcessResult
    ) -> None:
        """Store the quality warnings a qid's postprocess reported, kept even if it is rejected."""
        task_model = self.state_manager.get_task(task_name, task_type, qid)
        task_model.warnings = list(postprocess_result.warnings)

    def _apply_postprocess_result(
        self,
        task: TaskProtocol,
        backend: "BaseBackend",
        run_result: RunResult,
        postprocess_result: PostProcessResult,
        qid: str,
        execution_record: "ExecutionRecord | None",
    ) -> dict[str, Any]:
        """Validate, persist and save one qid's postprocess result.

        Output parameters are validated for fidelity and stored, figures and raw
        data are saved, then a postprocess validation error or a failed R²
        check clears the outputs. In production the backend save always runs,
        with ``success=False`` on either failure, before the error is raised so
        the calibration note is updated.

        Returns
        -------
        dict[str, Any]
            The qid's stored output parameters.

        Raises
        ------
        ValueError
            On a fidelity, postprocess validation, or R² failure.
        """
        task_name = task.get_name()
        task_type = task.get_task_type()
        has_outputs = bool(postprocess_result.output_parameters)
        self._record_warnings(task_name, task_type, qid, postprocess_result)

        if has_outputs:
            store_output_parameters(
                state_manager=self.state_manager,
                result_processor=self.result_processor,
                execution_id=self.execution_id,
                task=task,
                output_parameters=postprocess_result.output_parameters,
                qid=qid,
            )
        self._save_artifacts(postprocess_result, task_name, task_type, qid)
        self._reject_postprocess_validation_error(
            task, backend, postprocess_result, qid, execution_record
        )

        # A failed or missing R² rolls back the stored outputs before the backend save.
        r2_evaluation = evaluate_r2(self.result_processor, task, run_result, qid)
        if not r2_evaluation.passed and has_outputs:
            self.state_manager.clear_output_parameters(task_name, task_type, qid)
        self._save_to_backend(task, backend, qid, execution_record, r2_evaluation.passed)
        r2_evaluation.raise_if_failed()

        return dict(self.state_manager.get_task(task_name, task_type, qid).output_parameters)

    def _reject_postprocess_validation_error(
        self,
        task: TaskProtocol,
        backend: "BaseBackend",
        postprocess_result: PostProcessResult,
        qid: str,
        execution_record: "ExecutionRecord | None",
    ) -> None:
        """Roll back outputs and raise when postprocess rejected the result.

        Runs after artifacts are saved; the failed backend save still updates the
        calibration note.

        Raises
        ------
        PostprocessValidationError
            If postprocess set a ``validation_error``.
        """
        validation_error = postprocess_result.validation_error
        if validation_error is None or validation_error == "":
            return
        if postprocess_result.output_parameters:
            self.state_manager.clear_output_parameters(task.get_name(), task.get_task_type(), qid)
        self._save_to_backend(task, backend, qid, execution_record, False)
        raise PostprocessValidationError(validation_error)

    def _save_to_backend(
        self,
        task: TaskProtocol,
        backend: "BaseBackend",
        qid: str,
        execution_record: "ExecutionRecord | None",
        success: bool,
    ) -> None:
        """Persist one qid's result through the backend saver (production only)."""
        if execution_record is not None:
            self._backend_saver.save(task, execution_record, qid, backend, success)

    def _apply_postprocess_and_distribute(
        self,
        task: TaskProtocol,
        backend: "BaseBackend",
        run_result: RunResult,
        postprocess_result: PostProcessResult,
        qid: str,
        execution_record: "ExecutionRecord | None",
    ) -> dict[str, Any]:
        """Apply the representative qid's result, then fan a MUX-level result out.

        A MUX-level result is judged per qid: the representative's own
        validation error must not withhold the other members' results, so it is
        raised only after the fan-out.
        """
        is_mux = getattr(task, "is_mux_level", False)
        output_parameters: dict[str, Any] = {}
        representative_error: PostprocessValidationError | None = None
        try:
            output_parameters = self._apply_postprocess_result(
                task, backend, run_result, postprocess_result, qid, execution_record
            )
        except PostprocessValidationError as e:
            if execution_record is None or not is_mux:
                raise
            representative_error = e

        if execution_record is not None and is_mux:
            task_name = task.get_name()
            logger.debug("Starting MUX distribution for task=%s, qid=%s", task_name, qid)
            self._mux_distributor.distribute(task, backend, execution_record, run_result, qid)
            logger.debug("Finished MUX distribution for task=%s, qid=%s", task_name, qid)

        if representative_error is not None:
            # Deferred until after the MUX fan-out; the caller records the failure.
            raise representative_error
        return output_parameters

    def _update_execution(self, execution_record: "ExecutionRecord") -> "ExecutionRecord":
        """Update the execution record with current calibration data."""
        return execution_record.merge_calib_data(
            calib_data=self.state_manager.calib_data,
        )
