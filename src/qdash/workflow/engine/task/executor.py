"""TaskExecutor runs one calibration task through its full lifecycle.

It owns the order of the lifecycle (start, preprocess, run, postprocess, end) and delegates
input resolution to ``TaskInputResolver``, plugin events to ``TaskEventEmitter``, artifacts to
``TaskArtifactSaver``, postprocess acceptance to ``PostprocessApplier``, and history to
``TaskHistoryRecorder``.
"""

import asyncio
import concurrent.futures
import logging
import traceback
from contextlib import AbstractContextManager, nullcontext
from typing import TYPE_CHECKING, Any

from qdash.datamodel.quality_metrics import QUALITY_METRIC_R2
from qdash.datamodel.task import BaseTaskResultModel, TaskStatusModel
from qdash.plugin_sdk import PostProcessResult, PreProcessResult, RunResult
from qdash.repository import FilesystemCalibDataSaver
from qdash.workflow.backends.adapters import run_before_task_hook
from qdash.workflow.engine.progress import capture_task_progress
from qdash.workflow.engine.task.artifacts import (
    TaskArtifactSaver,
    extract_batch_raw_data,
    extract_raw_data,
)
from qdash.workflow.engine.task.backend_saver import BackendSaver
from qdash.workflow.engine.task.events import TaskEventEmitter
from qdash.workflow.engine.task.history_recorder import TaskHistoryRecorder
from qdash.workflow.engine.task.input_resolver import TaskInputResolver
from qdash.workflow.engine.task.mux_distributor import MuxDistributor
from qdash.workflow.engine.task.plugin_overrides import apply_task_overrides
from qdash.workflow.engine.task.postprocess_policy import PostprocessApplier
from qdash.workflow.engine.task.result_processor import (
    FidelityValidationError,
    R2ValidationError,
    TaskResultProcessor,
)
from qdash.workflow.engine.task.snapshot_loader import SnapshotParameterLoader
from qdash.workflow.engine.task.state_manager import TaskStateManager
from qdash.workflow.engine.task.types import (
    BackendProtocol,
    TaskExecutionError,
    TaskExecutionResult,
    TaskPersistenceError,
    TaskProtocol,
    batch_strategy_of,
    truncate_stack_trace,
)

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from qdash.common.mux_mapping import MuxMapping
    from qdash.plugin_sdk import BaseBackend
    from qdash.workflow.engine.execution.record import ExecutionRecord


class TaskExecutor:
    """Executor for calibration tasks.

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
    execution_id, username, calib_dir : str
        The current execution, its user, and its calibration data directory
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
        self._events = TaskEventEmitter(execution_id)
        self._artifacts = TaskArtifactSaver(state_manager, self.data_saver)
        self._mux_distributor = MuxDistributor(
            state_manager=state_manager,
            execution_id=execution_id,
            result_processor=self.result_processor,
            data_saver=self.data_saver,
            history_recorder=self.history_recorder,
            backend_saver=self._backend_saver,
            mux_mapping=mux_mapping,
            input_resolver=self._input_resolver,
            on_outcome=self._events.emit_distributed,
            publish_outputs=update_calibration_parameters,
        )
        self._postprocess = PostprocessApplier(
            state_manager=state_manager,
            result_processor=self.result_processor,
            execution_id=execution_id,
            artifacts=self._artifacts,
            save_to_backend=self._save_to_backend,
            mux_distributor=self._mux_distributor,
            publish_outputs=update_calibration_parameters,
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
        self._events.set_scope(backend, execution_record)

        result = TaskExecutionResult(task_name=task_name, task_type=task_type, qid=qid)

        try:
            self._start_task(task_name, task_type, qid)
            decision = self._events.require_task_allowed(task_name, qid)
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

            # Save raw results before task-specific postprocessing can fail.
            self._save_run_raw_data(
                lambda _qids: {qid: extract_raw_data(task, run_result)},
                task_name,
                task_type,
                [qid],
                execution_record,
            )

            postprocess_result = self._run_postprocess(task, backend, run_result, qid)
            if postprocess_result:
                result.output_parameters = self._postprocess.apply_and_distribute(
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
        mux_fanout: "Mapping[str, Sequence[str]] | None" = None,
    ) -> tuple["ExecutionRecord | None", dict[str, TaskExecutionResult]]:
        """Execute a task's batch run once, then postprocess each qid.

        This path is for hardware-aware batch experiments where splitting the qids into
        isolated task runs can cause device resource collisions. The task's
        ``batch_strategy`` runs exactly once for the provided qids; a legacy task without
        one runs its ``batch_run`` instead.

        A batch postprocesses only its own qids unless ``mux_fanout`` opts in: it maps
        a MUX representative of the batch to the members of its MUX that receive its
        MUX-level result, as a single-target run fans out. The chunked multi-MUX
        runner passes it with only the members still running in the chunk; see
        ``_postprocess_batch``.
        """
        task_name = task.get_name()
        task_type = task.get_task_type()
        self._events.set_scope(backend, execution_record)
        results = {
            qid: TaskExecutionResult(task_name=task_name, task_type=task_type, qid=qid)
            for qid in qids
        }
        started_qids: list[str] = []
        terminal_qids: set[str] = set()
        # Set once the batch run returns: the hardware has been measured, so a later
        # persistence failure must not make the caller measure again.
        acquired = False
        self._reject_batch_input_overrides(task)
        strategy = batch_strategy_of(task)

        try:
            for qid in qids:
                self._start_task(task_name, task_type, qid)
                started_qids.append(qid)
            # A plugin before-hook that stops one qid stops the whole batch. The run is
            # shared, so each qid's overrides apply to it, later qids winning.
            decisions = [self._events.require_task_allowed(task_name, qid) for qid in qids]
            for decision in decisions:
                apply_task_overrides(task, decision.overrides, batch=True)

            # Reject the whole batch before any hardware work so every qid is
            # recorded as failed once and nothing is saved.
            self._require_mux_mapping(task, execution_record)

            execution_record = self._prepare_batch_inputs(task, backend, qids, execution_record)
            self._prepare_batch_mux_participants(task, mux_fanout)
            with self._progress_context(backend, task, qids, execution_record):
                try:
                    run_result = (
                        task.batch_run(backend, qids)
                        if strategy is None
                        else strategy.run(backend, qids)
                    )
                except BaseException:
                    # Qids measured before the failure still record the sweep they ran;
                    # a recording error must not replace the batch run's error.
                    try:
                        self._input_resolver.record_post_batch_run_parameters(task, qids)
                    except Exception:
                        logger.exception(
                            "Failed to record post-batch run parameters for task=%s "
                            "after its batch run failed",
                            task_name,
                        )
                    raise
            acquired = True
            self._input_resolver.record_post_batch_run_parameters(task, qids)
            self._record_batch_r2(results, run_result)

            if run_result is None:
                for qid, result in results.items():
                    self._mark_completed(result, "No run result", "Completed without run result")
                    terminal_qids.add(qid)
                return execution_record, results

            self._save_run_raw_data(
                lambda subset: extract_batch_raw_data(task, backend, run_result, subset),
                task_name,
                task_type,
                qids,
                execution_record,
            )

            self._postprocess_batch(
                task, backend, run_result, results, execution_record, terminal_qids, mux_fanout
            )
            if execution_record is not None:
                execution_record = self._update_execution(execution_record)

        except Exception as e:
            # A qid whose own outcome is already recorded and emitted keeps it; only the
            # others take this batch error.
            for qid, result in results.items():
                if qid not in terminal_qids:
                    self._record_failure(result, e)
            if isinstance(e, TaskPersistenceError):
                raise
            if acquired and _is_persistence_failure(e):
                raise _persistence_error(task_name, qids, e) from e
            if isinstance(e, (R2ValidationError, FidelityValidationError, ValueError)):
                raise
            raise TaskExecutionError(f"Task {task_name} batch failed: {e}") from e

        finally:
            # Every qid's history is attempted even when one write fails.
            recording_errors: list[Exception] = []
            for qid in started_qids:
                self.state_manager.end_task(task_name, task_type, qid)
                if execution_record is not None:
                    try:
                        self._record_task_history(task_name, task_type, qid, execution_record)
                    except Exception as error:
                        logger.exception("Failed to record %s history for qid=%s", task_name, qid)
                        recording_errors.append(error)
            try:
                if execution_record is not None:
                    execution_record = self._finalize_execution(execution_record)
            except Exception as error:
                recording_errors.append(error)
            if recording_errors:
                error = recording_errors[0]
                # The measurement already ran; a retry of the batch would repeat it.
                if acquired and getattr(error, "abort_batch_retry", False) is not True:
                    raise _persistence_error(task_name, qids, error) from error
                raise error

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
            self._events.set_scope(backend, execution_record)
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

    @staticmethod
    def _prepare_batch_mux_participants(
        task: TaskProtocol, mux_fanout: "Mapping[str, Sequence[str]] | None"
    ) -> None:
        """Tell the task's batch which qubits of each representative's MUX still run.

        The task's ``batch_strategy`` receives each representative with the members it
        fans out to (``prepare_mux_participants``), so it can leave stopped members
        undriven; every batch call replaces the previous value, and a batch without
        ``mux_fanout`` passes ``{}``. A task without a strategy may implement the
        legacy ``prepare_batch_mux_participants`` hook, which is not part of the plugin
        SDK contract.
        """
        participants = {rep: [rep, *members] for rep, members in (mux_fanout or {}).items()}
        strategy = batch_strategy_of(task)
        if strategy is not None:
            strategy.prepare_mux_participants(participants)
            return
        prepare = getattr(task, "prepare_batch_mux_participants", None)
        if callable(prepare):
            prepare(participants)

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
        baseline = self._input_resolver.snapshot_baseline_run_parameters(task)
        for qid in qids:
            self._input_resolver.apply_snapshot_if_configured(
                task, qid, baseline_run_parameters=baseline
            )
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

    def _save_run_raw_data(
        self,
        extract: "Callable[[list[str]], Mapping[str, list[Any]]]",
        task_name: str,
        task_type: str,
        qids: list[str],
        execution_record: "ExecutionRecord | None",
    ) -> None:
        """Extract and save each qid's raw data before postprocess; never raise.

        ``extract`` returns the raw data of the qids it is given. A failure becomes a
        ``raw_data_save_failed`` warning on the qid it affects and never stops
        postprocessing of that qid or its batch siblings. The saved paths go to task
        history at once, so the files stay referenced when postprocess raises or the
        worker dies before the final record is written.
        """
        raw_data_by_qid = self._extract_raw_data_isolated(extract, task_name, task_type, qids)
        for qid, raw_data in raw_data_by_qid.items():
            saved = self._artifacts.save_raw_data(raw_data, task_name, task_type, qid)
            if saved and execution_record is not None:
                task_model = self.state_manager.get_task(task_name, task_type, qid)
                self.history_recorder.update_raw_data_path(
                    project_id=execution_record.project_id,
                    task_id=task_model.task_id,
                    raw_data_path=list(task_model.raw_data_path),
                )

    def _extract_raw_data_isolated(
        self,
        extract: "Callable[[list[str]], Mapping[str, list[Any]]]",
        task_name: str,
        task_type: str,
        qids: list[str],
    ) -> dict[str, list[Any]]:
        """Return each qid's raw data, extracting qid by qid when the batch call fails.

        A batch extraction that raises is retried for each qid on its own, so one qid's
        bad result costs only that qid its raw data. A qid that still fails is left out
        and gets a ``raw_data_save_failed`` warning.
        """
        try:
            extracted = extract(qids)
            return {qid: list(extracted.get(qid, [])) for qid in qids}
        except Exception as err:
            if len(qids) == 1:
                self._warn_extraction_failed(task_name, task_type, qids[0], err)
                return {}
            logger.warning(
                "Failed to extract raw data for task=%s qids=%s; retrying qid by qid",
                task_name,
                qids,
                exc_info=True,
            )
        raw_data_by_qid: dict[str, list[Any]] = {}
        for qid in qids:
            try:
                raw_data_by_qid[qid] = list(extract([qid]).get(qid, []))
            except Exception as err:
                self._warn_extraction_failed(task_name, task_type, qid, err)
        return raw_data_by_qid

    def _warn_extraction_failed(
        self, task_name: str, task_type: str, qid: str, error: Exception
    ) -> None:
        logger.warning(
            "Failed to extract raw data for task=%s qid=%s; continuing to postprocess",
            task_name,
            qid,
            exc_info=error,
        )
        self._artifacts.record_raw_data_failure(task_name, task_type, qid, error, stage="extracted")

    def _postprocess_batch(
        self,
        task: TaskProtocol,
        backend: "BaseBackend",
        run_result: RunResult,
        results: dict[str, TaskExecutionResult],
        execution_record: "ExecutionRecord | None",
        terminal_qids: set[str],
        mux_fanout: "Mapping[str, Sequence[str]] | None" = None,
    ) -> None:
        """Postprocess and persist each qid, recording validation failures per qid.

        Each qid whose completion or failure is recorded, and its event emitted, is added to
        ``terminal_qids``, so a later qid's error does not record and emit it again.

        Without ``mux_fanout`` only the batch's qids are postprocessed, so a MUX member
        a batch did not select (or that stopped after an earlier failure) is never
        published. With it, a MUX-level task fans each listed representative's result
        out to the listed members only, and only when the representative is the
        batch's sole qid of its MUX (see ``MuxDistributor.batch_representatives``).
        """
        fanout: dict[str, Sequence[str]] = {}
        if (
            mux_fanout is not None
            and execution_record is not None
            and getattr(task, "is_mux_level", False)
        ):
            eligible = self._mux_distributor.batch_representatives(list(results))
            fanout = {qid: members for qid, members in mux_fanout.items() if qid in eligible}
        for qid, result in results.items():
            try:
                postprocess_result = self._run_postprocess(task, backend, run_result, qid)
                if qid in fanout:
                    result.output_parameters = self._postprocess.apply_and_distribute(
                        task,
                        backend,
                        run_result,
                        postprocess_result,
                        qid,
                        execution_record,
                        members=fanout[qid],
                    )
                else:
                    result.output_parameters = self._postprocess.apply(
                        task, backend, run_result, postprocess_result, qid, execution_record
                    )
                self._mark_completed(result, f"{result.task_name} is completed", "Completed")
                terminal_qids.add(qid)
            except (R2ValidationError, FidelityValidationError, ValueError) as e:
                if _ends_batch(e):
                    raise
                self._record_failure(result, e)
                terminal_qids.add(qid)

    def _start_task(self, task_name: str, task_type: str, qid: str) -> None:
        """Create the task record if needed and mark it as running."""
        self.state_manager.ensure_task_exists(task_name, task_type, qid)
        self.state_manager.start_task(task_name, task_type, qid)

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
        """Run the main task logic after the backend's pre-measurement check."""
        run_before_task_hook(backend, task.get_name(), qid)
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

    def _mark_completed(
        self, result: TaskExecutionResult, status_message: str, result_message: str
    ) -> None:
        """Mark one qid's task as completed and reflect it in its result."""
        self.state_manager.update_task_status_to_completed(
            result.task_name, status_message, result.task_type, result.qid
        )
        result.success = True
        result.message = result_message
        self._events.emit_result(result, error=None)

    def _record_failure(self, result: TaskExecutionResult, error: Exception) -> None:
        """Mark one qid's task as failed and reflect the error in its result.

        A failed task keeps no outputs: any committed before the failure are
        rolled back, restoring the calib_data values they replaced, so neither
        downstream tasks nor the execution record see them.
        Must be called from the ``except`` block handling ``error`` so the active
        traceback is recorded.
        """
        stack_trace = traceback.format_exc()
        result.message = str(error)
        result.stack_trace = stack_trace
        result.output_parameters = {}
        self.state_manager.clear_output_parameters(result.task_name, result.task_type, result.qid)
        self.state_manager.update_task_status_to_failed(
            result.task_name,
            result.message,
            result.task_type,
            result.qid,
            truncate_stack_trace(stack_trace),
        )
        self._events.emit_result(result, error=result.message)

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

    def _update_execution(self, execution_record: "ExecutionRecord") -> "ExecutionRecord":
        """Update the execution record with current calibration data."""
        return execution_record.merge_calib_data(
            calib_data=self.state_manager.calib_data,
        )


# Base errors of pymongo and of its BSON encoder (``DocumentTooLarge``,
# ``InvalidDocument``), matched by name so the executor needs no pymongo import.
_PERSISTENCE_ERROR_NAMES = frozenset({"PyMongoError", "BSONError"})


def _linked_errors(error: BaseException) -> list[BaseException]:
    """``error``, the errors it was raised from or during, and exception group members."""
    seen: set[int] = set()
    pending: list[BaseException] = [error]
    found: list[BaseException] = []
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        found.append(current)
        pending.extend(
            linked for linked in (current.__cause__, current.__context__) if linked is not None
        )
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
    return found


def _is_persistence_failure(error: BaseException) -> bool:
    """Whether ``error``, an error it was raised from or during, or a group member is a
    database or BSON encoding error."""
    return any(
        isinstance(linked, TaskPersistenceError)
        or any(cls.__name__ in _PERSISTENCE_ERROR_NAMES for cls in type(linked).__mro__)
        for linked in _linked_errors(error)
    )


# Prefect's run cancellation and termination signals, matched by class name, as
# ``lifecycle`` matches them, so the engine needs no Prefect import.
_RUN_ENDING_ERROR_NAMES = frozenset({"CancelledRun", "TerminationSignal", "ExternalSignal"})


def _ends_batch(error: BaseException) -> bool:
    """Whether ``error`` must end the batch instead of failing one qid.

    A cancellation or termination, or an error a plugin marks ``abort_batch_retry``
    (the hardware state is unknown), counts wherever it is linked: a task often
    raises an ordinary ``ValueError`` while handling one.
    """
    return any(
        isinstance(linked, (asyncio.CancelledError, concurrent.futures.CancelledError))
        or getattr(linked, "abort_batch_retry", False) is True
        or any(cls.__name__ in _RUN_ENDING_ERROR_NAMES for cls in type(linked).__mro__)
        for linked in _linked_errors(error)
    )


def _persistence_error(
    task_name: str, qids: list[str], error: BaseException
) -> TaskPersistenceError:
    """The error a persistence failure after a batch's measurement surfaces as."""
    logger.error(
        "Task %s measured %s but recording its results failed; not retrying the batch",
        task_name,
        qids,
    )
    return TaskPersistenceError(
        f"Task {task_name} measured {qids} but recording its results failed: {error}"
    )
