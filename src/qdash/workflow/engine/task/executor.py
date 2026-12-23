"""TaskExecutor runs one calibration task through its full lifecycle.

It owns the order of the lifecycle (start, preprocess, run, postprocess, end) and delegates
input resolution to ``TaskInputResolver``, plugin events to ``TaskEventEmitter``, artifacts to
``TaskArtifactSaver``, postprocess acceptance to ``PostprocessApplier``, and history to
``TaskHistoryRecorder``.
"""

import logging
import traceback
from contextlib import AbstractContextManager, nullcontext
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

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
from qdash.workflow.engine.task.errors import (
    QID_VALIDATION_ERRORS,
    ends_batch,
    is_persistence_failure,
    is_qid_validation_failure,
    persistence_error,
    raise_unless_active,
)
from qdash.workflow.engine.task.events import TaskEventEmitter
from qdash.workflow.engine.task.history_recorder import TaskHistoryRecorder
from qdash.workflow.engine.task.input_resolver import TaskInputResolver
from qdash.workflow.engine.task.legacy_batch import TaskBatchRunner, resolve_batch_runner
from qdash.workflow.engine.task.mux_distributor import MuxDistributor
from qdash.workflow.engine.task.plugin_overrides import apply_task_overrides
from qdash.workflow.engine.task.postprocess_policy import (
    PostprocessApplier,
    fans_out,
    postprocess_r2,
    record_r2_metric,
)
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
    truncate_stack_trace,
)

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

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
            history_recorder=self.history_recorder,
            mux_mapping=mux_mapping,
            input_resolver=self._input_resolver,
            on_outcome=self._events.emit_distributed,
            source_task_id=source_task_id,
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
        # The error propagating out of the try block, which cleanup must never replace.
        active_error: BaseException | None = None
        # Holds the qid once this invocation recorded its outcome, so a MUX member's
        # later failure neither records it again nor rolls back its saved result.
        terminal_qids: set[str] = set()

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
            # Recorded even without an R², so a repeated attempt clears a stale one.
            record_r2_metric(
                self.state_manager,
                task_name,
                task_type,
                qid,
                run_result.r2.get(qid) if run_result and run_result.r2 is not None else None,
            )

            if run_result is None:
                self._complete_without_run_result([result], terminal_qids)
                return execution_record, result

            # Save raw results before task-specific postprocessing can fail.
            self._save_run_raw_data(
                lambda _qids: {qid: extract_raw_data(task, run_result)},
                task_name,
                task_type,
                [qid],
                execution_record,
            )

            self._complete_target(
                task,
                backend,
                run_result,
                result,
                execution_record,
                terminal_qids,
                fan_out=fans_out(task, execution_record),
                raise_rejection=True,
            )
            if execution_record is not None:
                execution_record = self._update_execution(execution_record)

        except (R2ValidationError, FidelityValidationError, ValueError) as e:
            active_error = e
            if qid not in terminal_qids:
                self._record_failure(result, e)
            raise

        except Exception as e:
            active_error = e
            if qid not in terminal_qids:
                self._record_failure(result, e)
            if isinstance(e, TaskPersistenceError):
                # Already says the measurement ran; it reaches the caller unwrapped.
                raise
            raise TaskExecutionError(f"Task {task_name} failed: {e}") from e

        except BaseException as e:
            active_error = e
            raise

        finally:
            execution_record, recording_errors = self._end_and_record(
                task_name, task_type, [qid], execution_record
            )
            if recording_errors:
                raise_unless_active(task_name, recording_errors[0], active_error)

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
        ``batch_runner`` runs exactly once for the provided qids; a legacy task without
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
        # The error propagating out of the try block, which cleanup must never replace.
        active_error: BaseException | None = None
        self._reject_batch_input_overrides(task)
        runner = resolve_batch_runner(task)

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
                # As in a single run, the backend checks each qid just before it is
                # measured; one refusal stops the batch before any hardware work.
                for qid in qids:
                    run_before_task_hook(backend, task_name, qid)
                try:
                    run_result = runner.run(backend, qids)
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
                self._complete_without_run_result(results.values(), terminal_qids)
                return execution_record, results

            self._save_run_raw_data(
                lambda subset: extract_batch_raw_data(task, backend, run_result, subset),
                task_name,
                task_type,
                qids,
                execution_record,
            )

            self._postprocess_batch(
                task,
                runner,
                backend,
                run_result,
                results,
                execution_record,
                terminal_qids,
                mux_fanout,
            )
            if execution_record is not None:
                execution_record = self._update_execution(execution_record)

        except Exception as e:
            active_error = e
            # A qid whose own outcome is already recorded and emitted keeps it; only the
            # others take this batch error.
            for qid, result in results.items():
                if qid not in terminal_qids:
                    self._record_failure(result, e)
            if isinstance(e, TaskPersistenceError):
                raise
            if acquired and is_persistence_failure(e):
                raise persistence_error(task_name, qids, e) from e
            if isinstance(e, QID_VALIDATION_ERRORS):
                raise
            raise TaskExecutionError(f"Task {task_name} batch failed: {e}") from e

        except BaseException as e:
            active_error = e
            raise

        finally:
            execution_record, recording_errors = self._end_and_record(
                task_name, task_type, started_qids, execution_record
            )
            if recording_errors:
                raise_unless_active(
                    task_name,
                    self._batch_recording_error(task_name, qids, recording_errors[0], acquired),
                    active_error,
                )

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
            execution_record = self._update_execution(execution_record)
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

        The task's batch runner receives each representative with the members it
        fans out to (``prepare_mux_participants``), so it can leave stopped members
        undriven; every batch call replaces the previous value, and a batch without
        ``mux_fanout`` passes ``{}``.
        """
        participants = {rep: [rep, *members] for rep, members in (mux_fanout or {}).items()}
        resolve_batch_runner(task).prepare_mux_participants(participants)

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
            record_r2_metric(self.state_manager, result.task_name, result.task_type, qid, r2_value)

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
        raw_data_by_qid = self._artifacts.extract_raw_data_isolated(
            extract, task_name, task_type, qids
        )
        for qid, raw_data in raw_data_by_qid.items():
            saved = self._artifacts.save_raw_data(raw_data, task_name, task_type, qid)
            if saved and execution_record is not None:
                task_model = self.state_manager.get_task(task_name, task_type, qid)
                self.history_recorder.update_raw_data_path(
                    project_id=execution_record.project_id,
                    task_id=task_model.task_id,
                    raw_data_path=list(task_model.raw_data_path),
                )

    def _postprocess_batch(
        self,
        task: TaskProtocol,
        runner: TaskBatchRunner,
        backend: "BaseBackend",
        run_result: RunResult,
        results: dict[str, TaskExecutionResult],
        execution_record: "ExecutionRecord | None",
        terminal_qids: set[str],
        mux_fanout: "Mapping[str, Sequence[str]] | None" = None,
    ) -> None:
        """Postprocess and persist each qid, recording validation failures per qid.

        Each qid goes through :meth:`_complete_target` as a single run's qid does, with
        ``runner``'s ``postprocess`` tried before the task's. Each qid whose completion
        or failure is recorded, and its event emitted, is added to ``terminal_qids``, so
        a later qid's error does not record and emit it again.

        Without ``mux_fanout`` only the batch's qids are postprocessed, so a MUX member
        a batch did not select (or that stopped after an earlier failure) is never
        published. With it, a MUX-level task fans each listed representative's result
        out to the listed members only, and only when the representative is the
        batch's sole qid of its MUX (see ``MuxDistributor.batch_representatives``).
        """
        fanout: dict[str, Sequence[str]] = {}
        if mux_fanout is not None and execution_record is not None and task.is_mux_level:
            eligible = self._mux_distributor.batch_representatives(list(results))
            fanout = {qid: members for qid, members in mux_fanout.items() if qid in eligible}
        # The batch already measured every qid, so one qid's error fails only that
        # qid: the others, and every representative's MUX members, are still
        # postprocessed and the batch returns per-qid results, as the caller records
        # them. Only a persistence failure is raised, after the loop, so the measured
        # batch is never retried.
        persistence_failure: Exception | None = None
        for qid, result in results.items():
            try:
                # A rejected representative is recorded failed and, unlike in a
                # single run, not raised: the batch goes on with its other qids.
                self._complete_target(
                    task,
                    backend,
                    run_result,
                    result,
                    execution_record,
                    terminal_qids,
                    runner=runner,
                    fan_out=qid in fanout,
                    members=fanout.get(qid),
                    raise_rejection=False,
                )
            except Exception as e:
                if ends_batch(e):
                    raise
                if qid not in terminal_qids:
                    self._record_failure(result, e)
                    terminal_qids.add(qid)
                if not is_persistence_failure(e):
                    continue
                if persistence_failure is None:
                    persistence_failure = e
                else:
                    persistence_failure.add_note(f"A later qid of the batch also failed: {e!r}")
        if persistence_failure is not None:
            raise persistence_failure

    def _complete_target(
        self,
        task: TaskProtocol,
        backend: "BaseBackend",
        run_result: RunResult,
        result: TaskExecutionResult,
        execution_record: "ExecutionRecord | None",
        terminal_qids: set[str],
        *,
        fan_out: bool,
        raise_rejection: bool,
        runner: TaskBatchRunner | None = None,
        members: "Sequence[str] | None" = None,
    ) -> None:
        """Postprocess one measured qid, record its outcome, then fan its result out.

        The one completion path of a single run's qid and of each batch qid. The qid
        joins ``terminal_qids`` once its outcome is recorded. When ``fan_out`` is set
        and postprocess returned a result, it goes to the MUX ``members`` (every
        member when ``None``). A representative that fans out and is rejected is
        recorded failed, and its rejection is raised after the fan-out only with
        ``raise_rejection``, so it never withholds the members' results. Any other
        error is raised with the qid unrecorded.
        """
        postprocess_result = self._run_postprocess(task, backend, run_result, result.qid, runner)
        # A task that returns no postprocess result completes without outputs.
        representative_error = self._apply_and_record(
            task,
            backend,
            run_result,
            postprocess_result,
            result,
            execution_record,
            fan_out=fan_out,
        )
        terminal_qids.add(result.qid)
        if postprocess_result and fan_out:
            self._postprocess.distribute(
                task,
                backend,
                run_result,
                result.qid,
                execution_record,
                members=members,
                representative_error=representative_error,
            )
        if raise_rejection and representative_error is not None:
            raise representative_error

    def _complete_without_run_result(
        self, results: "Iterable[TaskExecutionResult]", terminal_qids: set[str]
    ) -> None:
        """Complete each qid whose run returned no result, without postprocessing it."""
        for result in results:
            self._mark_completed(result, "No run result", "Completed without run result")
            terminal_qids.add(result.qid)

    def _apply_and_record(
        self,
        task: TaskProtocol,
        backend: "BaseBackend",
        run_result: RunResult,
        postprocess_result: PostProcessResult | None,
        result: TaskExecutionResult,
        execution_record: "ExecutionRecord | None",
        *,
        fan_out: bool,
    ) -> Exception | None:
        """Apply one qid's result and record its outcome before any MUX fan-out.

        Recording first means a member's later failure never rolls back a result
        that was already saved. A representative that fans out (``fan_out``) and is
        rejected is recorded failed, and the rejection is returned so the caller
        raises it only after the fan-out: it must not withhold the members' results.
        Any other error is raised unrecorded.

        An R² the postprocess result reports in ``quality_metrics`` replaces the
        run's on ``result``, also when the result is rejected.
        """
        reported_r2 = postprocess_r2(postprocess_result)
        if reported_r2 is not None:
            result.r2 = {result.qid: reported_r2}
        if postprocess_result:
            try:
                result.output_parameters = self._postprocess.apply(
                    task, backend, run_result, postprocess_result, result.qid, execution_record
                )
            except Exception as e:
                if not fan_out or not is_qid_validation_failure(e):
                    raise
                self._record_failure(result, e)
                return e
        self._mark_completed(result, f"{result.task_name} is completed", "Completed")
        return None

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
        if execution_record is not None and task.is_mux_level:
            self._mux_distributor.require_mapping(task.get_name())

    def _run_preprocess(
        self,
        task: TaskProtocol,
        backend: BackendProtocol,
        qid: str,
    ) -> PreProcessResult | None:
        """Run task preprocessing; ``None`` when it reported unresolved inputs.

        A task's preprocess raises ``ValueError`` when the calibration database lacks
        a required input (``ResolvedInputs.raise_for_missing`` in the plugin SDK) and
        keeps whatever it did resolve. Only then, while a required declared input is
        still unresolved, is the error deferred: the executor applies the explicit input
        overrides, which may supply exactly the missing inputs, and effective-input
        validation fails the task before any hardware work if one is still missing.

        Every other error propagates and fails the task before ``prepare_run`` and
        ``run``: a Pydantic ``ValidationError``, a ``ValueError`` while every required
        input is resolved (or the task declares none), and any other exception, such
        as a database outage or a bug in the task.
        """
        try:
            return task.preprocess(backend, qid)
        except ValidationError:
            raise
        except ValueError as e:
            if not self._has_unresolved_required_input(task):
                raise
            logger.warning(
                "Preprocess of %s left inputs unresolved for qid=%s: %s", task.get_name(), qid, e
            )
            return None

    @staticmethod
    def _has_unresolved_required_input(task: TaskProtocol) -> bool:
        """Whether a declared input that must resolve has no value, as validation judges."""
        for name, declaration in task.input_spec.items():
            if declaration.resolution == "database_optional":
                continue
            parameter = task.input_parameters.get(name)
            if parameter is None or parameter.value is None:
                return True
        return False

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
        runner: TaskBatchRunner | None = None,
    ) -> PostProcessResult:
        """Run ``qid``'s postprocessing.

        A batch's ``runner`` postprocesses the qid first; when it returns ``None``,
        or outside a batch, the task's ``postprocess`` does.
        """
        if runner is not None:
            postprocess_result = runner.postprocess(backend, self.execution_id, run_result, qid)
            if postprocess_result is not None:
                return postprocess_result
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

    @staticmethod
    def _batch_recording_error(
        task_name: str, qids: list[str], error: Exception, acquired: bool
    ) -> Exception:
        """The error a batch's failed cleanup surfaces as.

        After the measurement ran, a retry of the batch would repeat it, so the
        error becomes a ``TaskPersistenceError`` unless it already stops retries.
        """
        if not acquired or getattr(error, "abort_batch_retry", False) is True:
            return error
        wrapped = persistence_error(task_name, qids, error)
        wrapped.__cause__ = error
        return wrapped

    def _end_and_record(
        self,
        task_name: str,
        task_type: str,
        qids: "Sequence[str]",
        execution_record: "ExecutionRecord | None",
    ) -> tuple["ExecutionRecord | None", list[Exception]]:
        """End each qid's run, record its history, and update the execution once.

        A storage error never skips the remaining qids or the execution update: every
        step is attempted, and the errors are returned for the caller to raise.
        """
        errors: list[Exception] = []
        for qid in qids:
            try:
                self.state_manager.end_task(task_name, task_type, qid)
                if execution_record is not None:
                    self._record_task_history(task_name, task_type, qid, execution_record)
            except Exception as error:
                logger.exception("Failed to record %s history for qid=%s", task_name, qid)
                errors.append(error)
        if execution_record is not None:
            try:
                # Chip history is snapshotted once per execution by finish_calibration,
                # not per task: every task would rewrite the same daily document.
                execution_record = self._update_execution(execution_record)
            except Exception as error:
                logger.exception("Failed to update the execution after %s", task_name)
                errors.append(error)
        return execution_record, errors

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
