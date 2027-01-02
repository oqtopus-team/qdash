"""TaskRunner runs one calibration task through its full lifecycle.

It owns the order of the lifecycle (start, resolve_inputs, run, postprocess, end) and delegates
input and run-parameter resolution to ``TaskParameterResolver``, plugin events to
``TaskEventEmitter``, artifacts to ``TaskArtifactSaver``, each measured qid's completion to
``TargetCompleter`` (postprocess acceptance in ``PostprocessApplier``, persistence in
``ResultSaver``), and each qid's outcome and history to ``TaskOutcomeRecorder``. A batch run
follows the same lifecycle in :mod:`qdash.workflow.execution.task.batch`.
"""

import logging
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from qdash.datamodel.task import BaseTaskResultModel, TaskStatusModel
from qdash.plugin_sdk import RunResult
from qdash.repository import FilesystemCalibDataSaver
from qdash.workflow.backends.adapters import run_before_task_hook
from qdash.workflow.execution.progress import capture_task_progress
from qdash.workflow.execution.task.batch import execute_batch, prepare_batch_mux_participants
from qdash.workflow.execution.task.completion import TargetCompleter
from qdash.workflow.execution.task.errors import raise_unless_active
from qdash.workflow.execution.task.events import TaskEventEmitter
from qdash.workflow.execution.task.inputs.parameter_resolver import TaskParameterResolver
from qdash.workflow.execution.task.inputs.plugin_overrides import apply_task_overrides
from qdash.workflow.execution.task.inputs.snapshot_loader import SnapshotParameterLoader
from qdash.workflow.execution.task.outcomes import TaskOutcomeRecorder
from qdash.workflow.execution.task.results.artifacts import (
    TaskArtifactSaver,
    extract_raw_data,
)
from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.execution.task.results.mux_distributor import MuxDistributor
from qdash.workflow.execution.task.results.postprocess_policy import (
    PostprocessApplier,
    fans_out,
)
from qdash.workflow.execution.task.results.result_processor import (
    FidelityValidationError,
    R2ValidationError,
    TaskResultProcessor,
)
from qdash.workflow.execution.task.results.result_saver import ResultSaver
from qdash.workflow.execution.task.state import TaskState
from qdash.workflow.execution.task.types import (
    BackendProtocol,
    TaskExecutionError,
    TaskExecutionResult,
    TaskPersistenceError,
    TaskProtocol,
)

logger = logging.getLogger(__name__)

BeforeRunStage = Literal["check", "measure"]
"""When ``TaskRunner.before_run`` is called: before the backend's pre-measurement checks,
or right before the hardware is touched."""

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping, Sequence

    from qdash.common.mux_mapping import MuxMapping
    from qdash.datamodel.task import NativeExportRecord
    from qdash.plugin_sdk import BaseBackend, ParamsApplyRecord
    from qdash.repository.calibration_state import CalibrationStateStore, CalibrationWriteResult
    from qdash.workflow.execution.record.record import ExecutionRecord


@dataclass
class _Attempt:
    """The per-qid results and lifecycle state of one ``execute`` or ``execute_batch`` call."""

    task_name: str
    task_type: str
    results: dict[str, TaskExecutionResult]
    execution_record: "ExecutionRecord | None"
    # The qids the cleanup ends and records in history.
    started_qids: list[str] = field(default_factory=list)
    # Qids whose outcome this call recorded, so a later error neither records them
    # again nor rolls back their saved results.
    terminal_qids: set[str] = field(default_factory=set)


class TaskRunner:
    """Runs calibration tasks and records their state, results and artifacts.

    ``state`` holds task state, ``result_processor`` validates results,
    ``history_recorder`` records task history, and ``data_saver`` saves figures and raw
    data, for the run ``execution_id`` of ``username`` under ``calib_dir``. Accepted
    outputs are written to ``calibration_state`` (MongoDB when None). ``before_run``, when
    given, is called once the inputs are resolved and applied: with ``"check"`` before the
    backend's pre-measurement checks, then with ``"measure"`` right before the hardware is
    touched. Raising stops the run there. ``on_note`` takes over the publication of calibration
    notes (see :class:`ResultSaver`).
    """

    before_run: "Callable[[BeforeRunStage], None] | None" = None

    def __init__(
        self,
        state: TaskState,
        calib_dir: str,
        execution_id: str,
        task_manager_id: str,
        username: str = "admin",
        result_processor: TaskResultProcessor | None = None,
        history_recorder: TaskHistoryRecorder | None = None,
        data_saver: FilesystemCalibDataSaver | None = None,
        snapshot_loader: SnapshotParameterLoader | None = None,
        source_task_id: str | None = None,
        update_calibration_parameters: bool = True,
        mux_mapping: "MuxMapping | None" = None,
        calibration_state: "CalibrationStateStore | None" = None,
        before_run: "Callable[[BeforeRunStage], None] | None" = None,
        on_note: "Callable[[str, Mapping[str, Any]], None] | None" = None,
    ) -> None:
        self.state = state
        self.before_run = before_run
        self.execution_id = execution_id
        self.task_manager_id = task_manager_id
        self.username = username
        self.calib_dir = calib_dir
        self.result_processor = result_processor or TaskResultProcessor()
        self.data_saver = data_saver or FilesystemCalibDataSaver(calib_dir)
        self._parameter_resolver = TaskParameterResolver(state, snapshot_loader)
        self._result_saver = ResultSaver(
            state=state,
            username=username,
            calib_dir=calib_dir,
            task_manager_id=task_manager_id,
            update_calibration_parameters=update_calibration_parameters,
            calibration_state=calibration_state,
            export_checkpoint=self._checkpoint_native_export,
            on_note=on_note,
        )
        self._events = TaskEventEmitter(execution_id)
        self._outcomes = TaskOutcomeRecorder(
            state,
            history_recorder or TaskHistoryRecorder(),
            self._events,
            source_task_id,
        )
        self._artifacts = TaskArtifactSaver(state, self.data_saver)
        self._mux_distributor = MuxDistributor(
            state=state,
            execution_id=execution_id,
            history_recorder=self.history_recorder,
            mux_mapping=mux_mapping,
            parameter_resolver=self._parameter_resolver,
            on_outcome=self._events.emit_distributed,
            source_task_id=source_task_id,
        )
        self._postprocess = PostprocessApplier(
            state=state,
            result_processor=self.result_processor,
            execution_id=execution_id,
            artifacts=self._artifacts,
            save_result=self._save_result,
            record_rejected_note=self._record_rejected_note,
            mux_distributor=self._mux_distributor,
            publish_outputs=update_calibration_parameters,
        )
        self._completer = TargetCompleter(
            postprocess=self._postprocess,
            outcomes=self._outcomes,
            mux_distributor=self._mux_distributor,
        )

    @property
    def history_recorder(self) -> TaskHistoryRecorder:
        """The recorder each qid's task history is written to."""
        return self._outcomes.history_recorder

    @history_recorder.setter
    def history_recorder(self, recorder: TaskHistoryRecorder) -> None:
        # MUX members record their history through the distributor, so it follows too.
        self._outcomes.history_recorder = recorder
        self._mux_distributor.history_recorder = recorder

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
        *,
        members: "Sequence[str] | None" = None,
        member_results: dict[str, TaskExecutionResult] | None = None,
        target_results: dict[str, TaskExecutionResult] | None = None,
    ) -> tuple["ExecutionRecord | None", TaskExecutionResult]:
        """Execute a task with full lifecycle management.

        This is the single entry point for task execution. When ``execution_record``
        is None, history recording, execution updates, result saves, and MUX
        distribution are skipped (useful for testing).

        A MUX-level task fans its result out to ``members`` of the qid's MUX (to every
        member when ``None``) and, when they are given, is told to drive no other qubit,
        as a batch run is. ``member_results`` receives each one's own result, and
        ``target_results`` the qid's, also when this raises.

        Returns the updated execution record and the task execution result.
        """
        attempt = self._begin(task, backend, [qid], execution_record)
        # A single run ends its qid even when starting it failed.
        attempt.started_qids.append(qid)
        result = attempt.results[qid]
        if target_results is not None:
            target_results[qid] = result
        task_name = attempt.task_name

        def surfaced(error: Exception) -> Exception | None:
            if isinstance(
                error,
                (R2ValidationError, FidelityValidationError, ValueError, TaskPersistenceError),
            ):
                # A persistence error already says the measurement ran.
                return None
            return TaskExecutionError(f"Task {task_name} failed: {error}")

        with self._lifecycle(attempt, surfaced=surfaced, cleanup_error=lambda error: error):
            self._start_task(task_name, attempt.task_type, qid)
            self._admit(task, [qid], execution_record, batch=False)
            runner = task.batch_runner if members is not None and task.is_mux_level else None
            if runner is not None:
                prepare_batch_mux_participants(runner, {qid: members or ()})

            initial_run_parameters = self._prepare_inputs(task, backend, qid, attempt)
            run_result = self._run_with_progress(
                task, backend, qid, attempt.execution_record, initial_run_parameters
            )
            if run_result is None:
                self._outcomes.complete_without_run_result([result], attempt.terminal_qids)
                return attempt.execution_record, result

            # Save raw results before task-specific postprocessing can fail.
            self._save_run_raw_data(
                lambda _qids: {qid: extract_raw_data(task, backend, qid, run_result)},
                [qid],
                attempt,
            )
            self._completer.complete(
                task,
                backend,
                run_result,
                result,
                attempt.execution_record,
                attempt.terminal_qids,
                fan_out=fans_out(task, attempt.execution_record),
                members=members,
                member_results=member_results,
                raise_rejection=True,
            )
            self._update_attempt_execution(attempt)

        result.calib_data_delta = self.state.calib_data
        return attempt.execution_record, result

    def execute_batch(
        self,
        task: TaskProtocol,
        backend: "BaseBackend",
        qids: list[str],
        execution_record: "ExecutionRecord | None" = None,
        mux_fanout: "Mapping[str, Sequence[str]] | None" = None,
        *,
        member_results: dict[str, TaskExecutionResult] | None = None,
        target_results: dict[str, TaskExecutionResult] | None = None,
    ) -> tuple["ExecutionRecord | None", dict[str, TaskExecutionResult]]:
        """Execute a task's batch run once, then postprocess each qid.

        This path is for hardware-aware batch experiments where splitting the qids into
        isolated task runs can cause device resource collisions. The task's
        ``batch_runner`` runs exactly once for the provided qids; a task without one
        fails every qid before any hardware work.

        A batch postprocesses only its own qids unless ``mux_fanout`` opts in: it maps
        a MUX representative of the batch to the members of its MUX that receive its
        MUX-level result, as a single-target run fans out. The chunked multi-MUX
        runner passes it with only the members still running in the chunk; see
        ``TargetCompleter.complete_batch``. ``member_results`` receives each member's own
        result, and ``target_results`` each of the ``qids``', also when this raises.
        """
        return execute_batch(
            self,
            task,
            backend,
            qids,
            execution_record,
            mux_fanout,
            member_results,
            target_results,
        )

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
        traceback is recorded. Returns ``execution_record``, finalized when a run
        was failed.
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
                self._outcomes.record_failure(result, error)
                self.state.end_task(task_name, task_type, qid)
                if execution_record is not None:
                    self._outcomes.record_task_history(task_name, task_type, qid, execution_record)
            except Exception:
                logger.exception("Failed to record %s failure for qid=%s", task_name, qid)
        if execution_record is not None:
            execution_record = self._update_execution(execution_record)
        return execution_record

    def _find_task(self, task_name: str, task_type: str, qid: str) -> BaseTaskResultModel | None:
        """Return the qid's task, or None when it was never created."""
        try:
            return self.state.get_task(task_name, task_type, qid)
        except ValueError:
            return None

    def _begin(
        self,
        task: TaskProtocol,
        backend: "BaseBackend",
        qids: list[str],
        execution_record: "ExecutionRecord | None",
    ) -> _Attempt:
        """Scope plugin events to this call and create each qid's result."""
        task_name = task.get_name()
        task_type = task.get_task_type()
        self._events.set_scope(backend, execution_record)
        results = {
            qid: TaskExecutionResult(task_name=task_name, task_type=task_type, qid=qid)
            for qid in qids
        }
        return _Attempt(task_name, task_type, results, execution_record)

    def _admit(
        self,
        task: TaskProtocol,
        qids: list[str],
        execution_record: "ExecutionRecord | None",
        *,
        batch: bool,
    ) -> None:
        """Let the plugin before-hooks stop or adjust the run, then check MUX fan-out.

        A before-hook that stops one qid stops the whole run. A batch run is shared, so
        each qid's overrides apply to it, later qids winning. A MUX-level task is
        rejected here, before any hardware work, when no MUX mapping is pinned, so every
        qid is recorded failed once and nothing is saved.
        """
        decisions = [self._events.require_task_allowed(task.get_name(), qid) for qid in qids]
        for decision in decisions:
            apply_task_overrides(task, decision.overrides, batch=batch)
        self._require_mux_mapping(task, execution_record)

    @contextmanager
    def _lifecycle(
        self,
        attempt: _Attempt,
        *,
        surfaced: "Callable[[Exception], Exception | None]",
        cleanup_error: "Callable[[Exception], Exception]",
    ) -> "Generator[None, None, None]":
        """Record a failed call's error and always end and record its started qids.

        An ``Exception`` fails every qid whose outcome is not yet recorded, then
        propagates as ``surfaced(error)`` (chained to it) or, when that is ``None``,
        unchanged. The cleanup then ends each started qid and records its history; a
        cleanup error, mapped by ``cleanup_error``, is raised only when no other error
        is propagating, and otherwise noted on it.
        """
        # The error propagating out of the call, which cleanup must never replace.
        active_error: BaseException | None = None
        try:
            yield
        except Exception as error:
            active_error = error
            for qid, result in attempt.results.items():
                if qid not in attempt.terminal_qids:
                    self._outcomes.record_failure(result, error)
            replacement = surfaced(error)
            if replacement is None:
                raise
            raise replacement from error
        except BaseException as error:
            active_error = error
            raise
        finally:
            attempt.execution_record, recording_errors = self._outcomes.end_and_record(
                attempt.task_name,
                attempt.task_type,
                attempt.started_qids,
                attempt.execution_record,
                self._update_execution,
                attempt.results,
            )
            if recording_errors:
                raise_unless_active(
                    attempt.task_name, cleanup_error(recording_errors[0]), active_error
                )

    def _prepare_inputs(
        self,
        task: TaskProtocol,
        backend: "BaseBackend",
        qid: str,
        attempt: _Attempt,
    ) -> dict[str, Any]:
        """Resolve one qid's effective inputs and run parameters before hardware work.

        Returns the run parameters recorded at start, used to detect run-time changes.
        """
        task_name = attempt.task_name
        task_type = attempt.task_type
        resolver = self._parameter_resolver

        # Apply snapshot overrides before resolve_inputs so a complete snapshot
        # suppresses the database reload, then record the task start.
        resolver.apply_snapshot_if_configured(task, qid)
        if attempt.execution_record is not None:
            self._outcomes.record_task_start(task, qid, attempt.execution_record)
            self._update_attempt_execution(attempt)

        if resolver.run_resolve_inputs(task, backend, qid):
            self.state.put_input_parameters(task_name, task.input_parameters, task_type, qid)
            self._update_attempt_execution(attempt)

        # resolve_inputs may have read database values or computed new ones
        # (e.g. SNR sweep for readout_amplitude); only inputs the workflow or
        # request explicitly overrode replace them, not the full snapshot.
        resolver.apply_input_overrides(task, task_name, task_type, qid)

        # Validate once after database/snapshot resolution and user overrides.
        # Task-specific resolve_inputs/run code must not repair effective inputs.
        TaskParameterResolver.validate_effective_inputs(task)

        # Run parameters may derive from effective inputs (e.g. a sweep
        # narrowed by a stored frequency window), so resolve them only now
        # and refresh the RUNNING history record before hardware work.
        initial_run_parameters = resolver.resolve_and_record_run_parameters(task, backend, qid)
        if attempt.execution_record is not None:
            self._outcomes.record_task_history(task_name, task_type, qid, attempt.execution_record)
            self._update_attempt_execution(attempt)

        return initial_run_parameters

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
                self._parameter_resolver.record_changed_run_parameters(
                    task, qid, initial_run_parameters
                )

    def _save_run_raw_data(
        self,
        extract: "Callable[[list[str]], Mapping[str, list[Any]]]",
        qids: list[str],
        attempt: _Attempt,
    ) -> None:
        """Extract and save each qid's raw data before postprocess; never raise.

        ``extract`` returns the raw data of the qids it is given. A failure becomes a
        ``raw_data_save_failed`` warning on the qid it affects and never stops
        postprocessing of that qid or its batch siblings. The saved paths go to task
        history at once, so the files stay referenced when postprocess raises or the
        worker dies before the final record is written.
        """
        task_name, task_type = attempt.task_name, attempt.task_type
        raw_data_by_qid = self._artifacts.extract_raw_data_isolated(
            extract, task_name, task_type, qids
        )
        for qid, raw_data in raw_data_by_qid.items():
            saved = self._artifacts.save_raw_data(raw_data, task_name, task_type, qid)
            if saved and attempt.execution_record is not None:
                task_model = self.state.get_task(task_name, task_type, qid)
                self.history_recorder.update_raw_data_path(
                    project_id=attempt.execution_record.project_id,
                    task_id=task_model.task_id,
                    raw_data_path=list(task_model.raw_data_path),
                )

    def _start_task(self, task_name: str, task_type: str, qid: str) -> None:
        """Create the task record if needed and mark it as running."""
        self.state.ensure_task_exists(task_name, task_type, qid)
        self.state.start_task(task_name, task_type, qid)

    def _require_mux_mapping(
        self, task: TaskProtocol, execution_record: "ExecutionRecord | None"
    ) -> None:
        """Reject a MUX-level task before hardware work when no mapping is pinned.

        A MUX-level task fans its result out after it runs, which needs the
        execution's pinned mapping.
        """
        if execution_record is not None and task.is_mux_level:
            self._mux_distributor.require_mapping(task.get_name())

    def _run_task(
        self,
        task: TaskProtocol,
        backend: BackendProtocol,
        qid: str,
    ) -> RunResult | None:
        """Run the main task logic after the backend's pre-measurement check."""
        self.call_before_run("check")
        run_before_task_hook(backend, task.get_name(), qid)
        self.call_before_run("measure")
        return task.run(backend, qid)

    def call_before_run(self, stage: "BeforeRunStage") -> None:
        if self.before_run is not None:
            self.before_run(stage)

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
            state=self.state,
            history_recorder=self.history_recorder,
            project_id=execution_record.project_id,
        )

    def _save_result(
        self,
        task: TaskProtocol,
        backend: "BaseBackend",
        qid: str,
        execution_record: "ExecutionRecord | None",
        *,
        on_write: "Callable[[CalibrationWriteResult], None] | None" = None,
        on_export: "Callable[[ParamsApplyRecord], None] | None" = None,
    ) -> None:
        """Save one accepted qid's result through the result saver (production only);
        ``on_write`` receives its calibration database write as soon as it is made, and
        ``on_export`` what undoes its backend parameter files."""
        if execution_record is not None:
            self._result_saver.save(
                task, execution_record, qid, backend, on_write=on_write, on_export=on_export
            )

    def _checkpoint_native_export(
        self,
        task_model: BaseTaskResultModel,
        execution_record: "ExecutionRecord",
        expected: "NativeExportRecord | None",
    ) -> bool:
        """Persist one qid's native export record before its run ends; False on failure."""
        return self.history_recorder.checkpoint_native_export(
            task_model, execution_record.to_datamodel(), expected
        )

    def _record_rejected_note(
        self,
        task: TaskProtocol,
        backend: "BaseBackend",
        qid: str,
        execution_record: "ExecutionRecord | None",
    ) -> None:
        """Record one rejected qid's calibration note (production only)."""
        if execution_record is not None:
            self._result_saver.record_rejected_note(task, execution_record, qid, backend)

    def _update_attempt_execution(self, attempt: _Attempt) -> None:
        """Merge current calibration data into the attempt's execution record, if any."""
        if attempt.execution_record is not None:
            attempt.execution_record = self._update_execution(attempt.execution_record)

    def _update_execution(self, execution_record: "ExecutionRecord") -> "ExecutionRecord":
        """Update the execution record with current calibration data."""
        return execution_record.merge_calib_data(
            calib_data=self.state.calib_data,
        )
