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

from qdash.datamodel.quality_metrics import QUALITY_METRIC_R2
from qdash.repository import FilesystemCalibDataSaver
from qdash.workflow.calibtasks.results import PostProcessResult, PreProcessResult, RunResult
from qdash.workflow.engine.progress import (
    ProgressReporter,
    TaskProgress,
    capture_backend_progress,
)
from qdash.workflow.engine.task.backend_saver import BackendSaver, resolve_publish_targets
from qdash.workflow.engine.task.history_recorder import TaskHistoryRecorder
from qdash.workflow.engine.task.input_resolver import TaskInputResolver
from qdash.workflow.engine.task.mux_distributor import MuxDistributor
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
)

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from qdash.common.mux_mapping import MuxMapping
    from qdash.workflow.engine.backend.base import BaseBackend
    from qdash.workflow.engine.execution.service import ExecutionService

_MAX_STACK_TRACE_LENGTH = 10000
_TRUNCATED_STACK_TRACE_LENGTH = 9950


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
        self._mux_distributor = MuxDistributor(
            state_manager=state_manager,
            execution_id=execution_id,
            result_processor=self.result_processor,
            data_saver=self.data_saver,
            history_recorder=self.history_recorder,
            backend_saver=self._backend_saver,
            mux_mapping=mux_mapping,
        )

    def execute_task(
        self,
        task: TaskProtocol,
        backend: "BaseBackend",
        qid: str,
    ) -> dict[str, Any]:
        """Execute a task without ExecutionService (for testing)."""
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
        execution_service: "ExecutionService | None" = None,
    ) -> tuple["ExecutionService | None", TaskExecutionResult]:
        """Execute a task with full lifecycle management.

        This is the single entry point for task execution. When execution_service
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
        execution_service : ExecutionService | None
            The execution service (None for test-only mode)

        Returns
        -------
        tuple[ExecutionService | None, TaskExecutionResult]
            Updated execution service and task execution result
        """
        task_name = task.get_name()
        task_type = task.get_task_type()

        result = TaskExecutionResult(
            task_name=task_name,
            task_type=task_type,
            qid=qid,
        )

        try:
            self._start_task(task_name, task_type, qid)
            self._require_mux_mapping(task, execution_service)

            # Apply snapshot overrides before preprocess so a complete snapshot
            # suppresses the database reload, then record the task start.
            self._input_resolver.apply_snapshot_if_configured(task, qid)
            if execution_service is not None:
                self._record_task_start(task, qid, execution_service)
                execution_service = self._update_execution(execution_service)

            preprocess_result = self._run_preprocess(task, backend, qid)
            if preprocess_result:
                self.state_manager.put_input_parameters(
                    task_name, preprocess_result.input_parameters, task_type, qid
                )
                if execution_service is not None:
                    execution_service = self._update_execution(execution_service)

            # Re-apply only explicit input overrides (not the full snapshot).
            # Preprocess may have resolved database values or computed new ones
            # (e.g. SNR sweep for readout_amplitude); only inputs the workflow or
            # request explicitly overrode replace them.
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
            if execution_service is not None:
                self._record_task_history(task_name, task_type, qid, execution_service)
                execution_service = self._update_execution(execution_service)

            # Synchronize the final effective inputs only after user overrides
            # have been applied and validated.
            task.prepare_run(backend, qid)

            with self._progress_context(backend, task, [qid], execution_service):
                try:
                    run_result = self._run_task(task, backend, qid)
                finally:
                    # Some defaults depend on calibration inputs resolved after task start.
                    self._input_resolver.record_changed_run_parameters(
                        task, qid, initial_run_parameters
                    )
            result.r2 = run_result.r2 if run_result else None
            if run_result is not None and run_result.r2 is not None:
                self._record_r2_metric(task_name, task_type, qid, run_result.r2.get(qid))

            if run_result is None:
                self._mark_completed(result, "No run result", "Completed without run result")
                return execution_service, result

            # Save raw Qubex results before task-specific postprocessing.
            raw_data = self._extract_raw_data(task, run_result)
            self._save_raw_data(raw_data, task_name, task_type, qid)

            postprocess_result = self._run_postprocess(task, backend, run_result, qid)
            if postprocess_result:
                result.output_parameters = self._apply_postprocess_and_distribute(
                    task, backend, run_result, postprocess_result, qid, execution_service
                )

            self.state_manager.update_task_status_to_completed(
                task_name, f"{task_name} is completed", task_type, qid
            )
            if execution_service is not None:
                execution_service = self._update_execution(execution_service)
            result.success = True
            result.message = "Completed"

        except (R2ValidationError, FidelityValidationError, ValueError) as e:
            self._record_failure(result, e)
            raise

        except Exception as e:
            self._record_failure(result, e)
            raise TaskExecutionError(f"Task {task_name} failed: {e}") from e

        finally:
            self.state_manager.end_task(task_name, task_type, qid)
            if execution_service is not None:
                self._record_task_history(task_name, task_type, qid, execution_service)
                execution_service = self._finalize_execution(execution_service)

        result.calib_data_delta = self.state_manager.calib_data

        return execution_service, result

    def execute_batch(
        self,
        task: TaskProtocol,
        backend: "BaseBackend",
        qids: list[str],
        execution_service: "ExecutionService | None" = None,
    ) -> tuple["ExecutionService | None", dict[str, TaskExecutionResult]]:
        """Execute a task once with batch_run, then postprocess each qid.

        This path is for hardware-aware batch experiments where splitting the qids into
        isolated task runs can cause device resource collisions. The task's ``batch_run``
        is called exactly once for the provided qids.
        """
        task_name = task.get_name()
        task_type = task.get_task_type()
        results = {
            qid: TaskExecutionResult(task_name=task_name, task_type=task_type, qid=qid)
            for qid in qids
        }
        started_qids: list[str] = []

        if task.input_overrides:
            raise ValueError(
                f"{task_name} batch execution does not support calibration input overrides: "
                + ", ".join(sorted(task.input_overrides))
            )

        try:
            for qid in qids:
                self._start_task(task_name, task_type, qid)
                started_qids.append(qid)

            # Reject the whole batch before any hardware work so every qid is
            # recorded as failed once and nothing is saved.
            self._require_mux_mapping(task, execution_service)

            # Batch execution has no preprocess or input overrides, so run
            # parameters resolve against the snapshot or initial inputs and the
            # start record already carries them.
            for qid in qids:
                self._input_resolver.apply_snapshot_if_configured(task, qid)
                self._input_resolver.resolve_and_record_run_parameters(task, backend, qid)
                if execution_service is not None:
                    self._record_task_start(task, qid, execution_service)

            if execution_service is not None:
                execution_service = self._update_execution(execution_service)

            with self._progress_context(backend, task, qids, execution_service):
                run_result = task.batch_run(backend, qids)
            for qid, result in results.items():
                r2_value = (
                    run_result.r2.get(qid) if run_result and run_result.r2 is not None else None
                )
                result.r2 = {qid: r2_value} if r2_value is not None else None
                self._record_r2_metric(task_name, task_type, qid, r2_value)

            if run_result is None:
                for result in results.values():
                    self._mark_completed(result, "No run result", "Completed without run result")
                return execution_service, results

            raw_data_by_qid = self._extract_batch_raw_data(task, backend, run_result, qids)
            for qid in qids:
                self._save_raw_data(raw_data_by_qid[qid], task_name, task_type, qid)

            for qid, result in results.items():
                try:
                    postprocess_result = self._run_postprocess(task, backend, run_result, qid)
                    result.output_parameters = self._apply_postprocess_result(
                        task, backend, run_result, postprocess_result, qid, execution_service
                    )
                    self._mark_completed(result, f"{task_name} is completed", "Completed")
                except (R2ValidationError, FidelityValidationError, ValueError) as e:
                    self._record_failure(result, e)

            if execution_service is not None:
                execution_service = self._update_execution(execution_service)

        except Exception as e:
            for result in results.values():
                if not result.success:
                    self._record_failure(result, e)
            if isinstance(e, (R2ValidationError, FidelityValidationError, ValueError)):
                raise
            raise TaskExecutionError(f"Task {task_name} batch failed: {e}") from e

        finally:
            for qid in started_qids:
                self.state_manager.end_task(task_name, task_type, qid)
                if execution_service is not None:
                    self._record_task_history(task_name, task_type, qid, execution_service)
            if execution_service is not None:
                execution_service = self._finalize_execution(execution_service)

        for result in results.values():
            result.calib_data_delta = self.state_manager.calib_data

        return execution_service, results

    def _start_task(self, task_name: str, task_type: str, qid: str) -> None:
        """Create the task record if needed and mark it as running."""
        self.state_manager.ensure_task_exists(task_name, task_type, qid)
        self.state_manager.start_task(task_name, task_type, qid)

    def _require_mux_mapping(
        self, task: TaskProtocol, execution_service: "ExecutionService | None"
    ) -> None:
        """Reject a MUX-level task before hardware work when no mapping is pinned.

        A MUX-level task fans its result out after it runs, which needs the
        execution's pinned mapping.
        """
        if execution_service is not None and getattr(task, "is_mux_level", False):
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
        # Only the fake backend acts here (opt-in validation faults); see BaseBackend.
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
        execution_service: "ExecutionService | None",
    ) -> AbstractContextManager[None]:
        """Capture backend progress for the active persisted task results."""
        if execution_service is None:
            return nullcontext()

        def create_reporter() -> ProgressReporter:
            task_models = [
                self.state_manager.get_task(task.get_name(), task.get_task_type(), qid)
                for qid in qids
            ]

            def report(progress: TaskProgress) -> None:
                progress_data = progress.to_dict()
                for task_model in task_models:
                    task_model.note = {**task_model.note, "progress": progress_data}
                    self.history_recorder.update_progress(
                        project_id=execution_service.project_id,
                        task_id=task_model.task_id,
                        progress=progress,
                    )

            return report

        return capture_backend_progress(backend, task, create_reporter)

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
        new_paths = self.data_saver.save_raw_data(raw_data, task_name, task_type, qid)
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

    def _record_failure(self, result: TaskExecutionResult, error: Exception) -> None:
        """Mark one qid's task as failed and reflect the error in its result.

        Must be called from the ``except`` block handling ``error`` so the active
        traceback is recorded.
        """
        message = str(error)
        stack_trace = traceback.format_exc()
        result.message = message
        result.stack_trace = stack_trace
        self._fail_task(result.task_name, result.task_type, result.qid, message, stack_trace)

    def _fail_task(
        self,
        task_name: str,
        task_type: str,
        qid: str,
        message: str,
        stack_trace: str = "",
    ) -> None:
        """Mark task as failed."""
        if len(stack_trace) > _MAX_STACK_TRACE_LENGTH:
            stack_trace = stack_trace[:_TRUNCATED_STACK_TRACE_LENGTH] + "\n... (truncated)"
        self.state_manager.update_task_status_to_failed(
            task_name, message, task_type, qid, stack_trace
        )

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
        execution_service: "ExecutionService",
    ) -> None:
        """Record the RUNNING task in history.

        ``source_task_id`` is set immediately so the parent's ``re_executions``
        list includes this task while it is still running.
        """
        executed_task = self.state_manager.get_task(task.get_name(), task.get_task_type(), qid)
        self.history_recorder.record_task_result(executed_task, execution_service.to_datamodel())
        if self._source_task_id is not None and self._source_task_id != "":
            self.history_recorder.set_source_task_id(
                project_id=execution_service.project_id,
                task_id=executed_task.task_id,
                source_task_id=self._source_task_id,
            )

    def _record_task_history(
        self,
        task_name: str,
        task_type: str,
        qid: str,
        execution_service: "ExecutionService",
    ) -> None:
        """Record the task's current state in history."""
        self.history_recorder.record_task_result(
            self.state_manager.get_task(task_name, task_type, qid),
            execution_service.to_datamodel(),
        )

    def _finalize_execution(self, execution_service: "ExecutionService") -> "ExecutionService":
        """Snapshot chip history and merge the final calibration data."""
        self.history_recorder.create_chip_history_snapshot(
            self.username,
            chip_id=execution_service.chip_id,
            project_id=execution_service.project_id,
        )
        return self._update_execution(execution_service)

    def _record_r2_metric(
        self, task_name: str, task_type: str, qid: str, r2_value: float | None
    ) -> None:
        """Store a qid's R² as a task quality metric when the run reported one."""
        if r2_value is None:
            return
        task_model = self.state_manager.get_task(task_name, task_type, qid)
        task_model.quality_metrics[QUALITY_METRIC_R2] = float(r2_value)

    def _apply_postprocess_result(
        self,
        task: TaskProtocol,
        backend: "BaseBackend",
        run_result: RunResult,
        postprocess_result: PostProcessResult,
        qid: str,
        execution_service: "ExecutionService | None",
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

        if postprocess_result.output_parameters:
            # Validate fidelity before anything is stored
            try:
                self.result_processor.validate_fidelity(
                    postprocess_result.output_parameters, task_name
                )
            except FidelityValidationError as e:
                raise ValueError(str(e)) from e

            # Process output parameters
            task_model = self.state_manager.get_task(task_name, task_type, qid)
            task.attach_task_id(task_model.task_id)
            processed_params = self.result_processor.process_output_parameters(
                postprocess_result.output_parameters,
                task_name,
                self.execution_id,
                task_model.task_id,
            )
            self.state_manager.put_output_parameters(
                task_name,
                processed_params,
                task_type,
                qid,
                publish_targets=resolve_publish_targets(task, processed_params),
            )

        # Save figures and raw data
        self._save_artifacts(postprocess_result, task_name, task_type, qid)

        # Postprocess validation error (after artifacts are saved)
        validation_error = postprocess_result.validation_error
        if validation_error is not None and validation_error != "":
            if postprocess_result.output_parameters:
                self.state_manager.clear_output_parameters(task_name, task_type, qid)
            if execution_service is not None:
                self._backend_saver.save(task, execution_service, qid, backend, False)
            raise PostprocessValidationError(validation_error)

        # A failed or missing R² rolls back the stored outputs before the backend save.
        backend_success, r2_error_msg = self._evaluate_r2(task, run_result, qid)
        if not backend_success and postprocess_result.output_parameters:
            self.state_manager.clear_output_parameters(task_name, task_type, qid)

        # Backend save (production only, always runs even on R² failure)
        if execution_service is not None:
            self._backend_saver.save(task, execution_service, qid, backend, backend_success)

        # Raise after save so calibration note is updated
        if r2_error_msg is not None:
            raise ValueError(r2_error_msg)

        return dict(self.state_manager.get_task(task_name, task_type, qid).output_parameters)

    def _evaluate_r2(
        self, task: TaskProtocol, run_result: RunResult, qid: str
    ) -> tuple[bool, str | None]:
        """Judge a qid's R² against the task threshold.

        Returns
        -------
        tuple[bool, str | None]
            Whether the backend save should report success, and the error to raise
            after the save. A missing value fails the save without raising.
        """
        if not run_result.has_r2() or run_result.r2 is None:
            return True, None
        task_name = task.get_name()
        logger.warning(
            "Validating R² for task=%s qid=%s threshold=%s r2=%s",
            task_name,
            qid,
            task.r2_threshold,
            run_result.r2,
        )
        r2_value = run_result.r2.get(qid)
        if r2_value is None:
            logger.warning(
                "R² validation skipped because value is missing: task=%s qid=%s r2=%s",
                task_name,
                qid,
                run_result.r2,
            )
            return False, None
        try:
            self.result_processor.validate_r2(run_result.r2, qid, task.r2_threshold)
        except R2ValidationError:
            logger.warning(
                "R² validation failed for task=%s qid=%s value=%.4f threshold=%s",
                task_name,
                qid,
                r2_value,
                task.r2_threshold,
            )
            return False, (
                f"{task_name} R² value too low: {r2_value:.4f} (threshold = {task.r2_threshold})"
            )
        return True, None

    def _apply_postprocess_and_distribute(
        self,
        task: TaskProtocol,
        backend: "BaseBackend",
        run_result: RunResult,
        postprocess_result: PostProcessResult,
        qid: str,
        execution_service: "ExecutionService | None",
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
                task, backend, run_result, postprocess_result, qid, execution_service
            )
        except PostprocessValidationError as e:
            if execution_service is None or not is_mux:
                raise
            representative_error = e

        if execution_service is not None and is_mux:
            task_name = task.get_name()
            logger.debug("Starting MUX distribution for task=%s, qid=%s", task_name, qid)
            self._mux_distributor.distribute(task, backend, execution_service, run_result, qid)
            logger.debug("Finished MUX distribution for task=%s, qid=%s", task_name, qid)

        if representative_error is not None:
            # Deferred until after the MUX fan-out; the caller records the failure.
            raise representative_error
        return output_parameters

    def _update_execution(self, execution_service: "ExecutionService") -> "ExecutionService":
        """Update execution service with current calibration data."""
        return execution_service.merge_calib_data(
            calib_data=self.state_manager.calib_data,
        )
