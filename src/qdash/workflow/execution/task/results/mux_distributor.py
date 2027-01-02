"""MUX result distribution logic for calibration tasks.

This module provides the MuxDistributor class that fans out results from a
representative qubit to all other qubits in the same MUX group.

For MUX-level tasks (e.g. CheckResonatorSpectroscopy), the task runs once for
the representative qubit but produces results for all qubits in the MUX.
MuxDistributor runs postprocess for each non-representative qubit and hands
the result to the same applier the representative uses (``PostprocessApplier.apply``),
so every member is validated, saved and persisted like a qid that ran itself.

Extracted from TaskRunner to isolate MUX distribution concerns.
"""

import logging
import traceback
from collections.abc import Callable, Collection
from copy import deepcopy
from typing import TYPE_CHECKING, Any, Protocol

from qdash.common.mux_mapping import MuxMappingError, canonical_qid
from qdash.workflow.execution.task.errors import ends_batch, is_persistence_failure
from qdash.workflow.execution.task.inputs.parameter_resolver import TaskParameterResolver
from qdash.workflow.execution.task.types import (
    PostprocessValidationError,
    TaskExecutionResult,
    TaskPersistenceError,
    truncate_stack_trace,
)

if TYPE_CHECKING:
    from qdash.common.mux_mapping import MuxMapping
    from qdash.datamodel.task_invocation import TaskInvocation
    from qdash.plugin_sdk import BaseBackend, PostProcessResult, RunResult
    from qdash.workflow.execution.record.record import ExecutionRecord
    from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder
    from qdash.workflow.execution.task.state import TaskState
    from qdash.workflow.execution.task.types import TaskProtocol

logger = logging.getLogger(__name__)

OutcomeListener = Callable[[str, str, str, "str | None"], None]
"""Called with ``(task_name, task_type, qid, error)`` once a distributed qid completes
(``error`` is ``None``) or fails."""


class ResultApplier(Protocol):
    """Validate, persist and save one qid's postprocess result (``PostprocessApplier.apply``)."""

    def __call__(
        self,
        task: "TaskProtocol",
        backend: "BaseBackend",
        postprocess_result: "PostProcessResult",
        qid: str,
        execution_record: "ExecutionRecord | None",
        *,
        result: TaskExecutionResult | None = None,
    ) -> dict[str, Any]: ...


def _mark_failed(result: TaskExecutionResult, error: BaseException) -> None:
    """Fail a member's result; ``calibration_write`` still says what it wrote."""
    result.success = False
    result.published = False
    result.output_parameters = {}
    result.message = str(error)


class MuxDistributor:
    """Distributes MUX task results from a representative qubit to other qubits.

    Each member's R² is evaluated independently, from the ``quality_metrics`` of the
    member's own postprocess result.

    Parameters
    ----------
    state : TaskState
        Task state the distributed runs are recorded in
    execution_id : str
        Current execution ID
    history_recorder : TaskHistoryRecorder
        Recorder for task history
    mux_mapping : MuxMapping | None
        The execution's MUX membership, pinned when the run was planned. A chip
        without a topology is pinned as :meth:`MuxMapping.legacy`. None means
        no mapping was pinned (for example the chip topology failed to
        resolve): MUX fan-out then raises :class:`MuxMappingError` and never
        reads the chip topology itself.
    parameter_resolver : TaskParameterResolver | None
        Resolves each distributed qid's own inputs. Pass the task runner's resolver
        so a re-execution records the qid's snapshot inputs; None resolves them
        from stored calibration only.
    on_outcome : OutcomeListener | None
        Told each distributed qid's terminal outcome, such as to emit its plugin event.
    source_task_id : str | None
        The task a re-execution was started from. Each distributed qid records it,
        as the representative does, so the source lists the whole re-executed MUX.
    """

    def __init__(
        self,
        state: "TaskState",
        execution_id: str,
        history_recorder: "TaskHistoryRecorder",
        mux_mapping: "MuxMapping | None" = None,
        parameter_resolver: TaskParameterResolver | None = None,
        on_outcome: OutcomeListener | None = None,
        source_task_id: str | None = None,
    ) -> None:
        self._state = state
        self._execution_id = execution_id
        self.history_recorder = history_recorder
        self._mux_mapping = mux_mapping
        self._parameter_resolver = parameter_resolver or TaskParameterResolver(state)
        self._on_outcome = on_outcome
        self._source_task_id = source_task_id or None

    def require_mapping(self, task_name: str) -> "MuxMapping":
        """The pinned MUX mapping; raises ``MuxMappingError`` if none was pinned.

        Fan-out must use the membership the execution was planned with. Reading
        the chip topology here could write results to a MUX that a repaired or
        edited topology defines, which the run never reserved or scheduled.
        """
        if self._mux_mapping is None:
            raise MuxMappingError(
                f"{task_name} is a MUX-level task, but execution {self._execution_id} "
                "has no pinned MUX mapping to fan out its result; the chip topology "
                "could not be resolved when the execution was planned"
            )
        return self._mux_mapping

    def batch_representatives(self, qids: "list[str]") -> set[str]:
        """The qids of a batch that may fan a MUX-level result out to their MUX members.

        A qid qualifies when it is its MUX's representative (local slot 0) and no
        other qid of the batch belongs to the same MUX, so a batch that already
        names a MUX's members keeps each member's own result. Qids the pinned
        mapping does not place in a MUX never fan out. A batch fans out only the
        qualifying qids its caller asks for (``TaskRunner.execute_batch``'s
        ``mux_fanout``).
        """
        mapping = self._mux_mapping
        if mapping is None:
            return set()
        mux_by_qid = {qid: mapping.find_mux(qid) for qid in qids}
        batch_muxes = [mux_id for mux_id in mux_by_qid.values() if mux_id is not None]
        return {
            qid
            for qid, mux_id in mux_by_qid.items()
            if mux_id is not None and batch_muxes.count(mux_id) == 1 and mapping.slot_of(qid) == 0
        }

    def distribute(
        self,
        task: "TaskProtocol",
        backend: "BaseBackend",
        execution_record: "ExecutionRecord",
        run_result: "RunResult",
        representative_qid: str,
        *,
        apply: ResultApplier,
        members: "Collection[str] | None" = None,
        results: dict[str, TaskExecutionResult] | None = None,
    ) -> None:
        """Distribute MUX task results to other qubits in the MUX.

        For MUX-level tasks, the task runs once for the representative qubit
        but produces results for all qubits in the MUX. This method calls
        postprocess for each other qubit and hands its result to ``apply``.

        A member whose result or history cannot be stored does not stop the others:
        every member is distributed first, then the first error that ends the batch
        is raised, else the first persistence failure.

        Parameters
        ----------
        task : TaskProtocol
            The task instance
        backend : BaseBackend
            The backend
        execution_record : ExecutionRecord
            The execution record
        run_result : RunResult
            The run result from the representative qubit's execution
        representative_qid : str
            The representative qubit ID (the one that executed the task)
        apply : ResultApplier
            Validates, persists and saves one member's postprocess result.
        members : Collection[str] | None
            The MUX members that may receive the result; ``None`` fans out to every
            member. Members outside the representative's MUX are ignored.
        results : dict[str, TaskExecutionResult] | None
            Receives each member's own result, failed ones included, also when this
            raises: what a member wrote is known whatever happened to the others.
        """
        # Members come from the execution's pinned mapping, so a topology edited
        # or repaired during the run cannot redirect results; an explicit mapping
        # that does not know the representative raises instead of fanning out to
        # guessed qids.
        mapping = self.require_mapping(task.get_name())
        if mapping.unbounded and mapping.find_mux(representative_qid) is None:
            logger.warning(
                "Could not parse representative_qid=%s as integer, skipping MUX distribution",
                representative_qid,
            )
            return
        mux_id = mapping.mux_of(representative_qid)

        # Distributed results belong to the same planned call, and the same run,
        # as the representative.
        representative = self._state.get_task(
            task.get_name(), task.get_task_type(), representative_qid
        )
        # Members are canonical IDs; compare the representative in the same form
        # so that "Q12" never receives a second result as member "12".
        representative_member = canonical_qid(representative_qid)
        allowed = None if members is None else {canonical_qid(qid) for qid in members}
        recording_errors: list[Exception] = []
        for target_qid in mapping.qids_of(mux_id):
            if target_qid == representative_member:
                continue
            if allowed is not None and target_qid not in allowed:
                continue
            result = TaskExecutionResult(
                task_name=task.get_name(), task_type=task.get_task_type(), qid=target_qid
            )
            if results is not None:
                results[target_qid] = result
            try:
                self._distribute_to_qid(
                    task,
                    backend,
                    execution_record,
                    run_result,
                    result,
                    apply=apply,
                    invocation=representative.invocation,
                    run_parameters=representative.run_parameters,
                )
            except Exception as error:
                # What could not be recorded is no success, even if it was written.
                _mark_failed(result, error)
                recording_errors.append(error)
        if recording_errors:
            raise next(
                (e for e in recording_errors if ends_batch(e)),
                next(
                    (e for e in recording_errors if is_persistence_failure(e)), recording_errors[0]
                ),
            )

    def _distribute_to_qid(
        self,
        task: "TaskProtocol",
        backend: "BaseBackend",
        execution_record: "ExecutionRecord",
        run_result: "RunResult",
        result: TaskExecutionResult,
        *,
        apply: ResultApplier,
        invocation: "TaskInvocation | None",
        run_parameters: "dict[str, Any]",
    ) -> None:
        """Postprocess, save, and record a MUX task result for a single qubit.

        A failure of this member is recorded on it. Only a persistence failure (of
        its result or its history), an error that ends the batch, or a cancellation
        is raised: the representative's measurement already ran.

        Parameters
        ----------
        task : TaskProtocol
            The task instance
        backend : BaseBackend
            The backend
        execution_record : ExecutionRecord
            The execution record
        run_result : RunResult
            The run result from the representative qubit's execution
        result : TaskExecutionResult
            The member's own result (of the qid it names), filled with its outcome.
        apply : ResultApplier
            Validates, persists and saves the member's postprocess result.
        invocation : TaskInvocation | None
            The representative's planned call, which the member belongs to.
        run_parameters : dict[str, Any]
            The representative's recorded run parameters; the member was measured
            in the same run.
        """
        task_name = task.get_name()
        task_type = task.get_task_type()
        target_qid = result.qid
        logger.debug("Processing MUX result for qid=%s (task=%s)", target_qid, task_name)

        try:
            distributed = self._state.ensure_task_exists(task_name, task_type, target_qid)
            distributed.invocation = invocation
            self._state.start_task(task_name, task_type, target_qid)
            # Recorded before postprocess so a rejected or failed result still
            # names the calibration and sweep it used and gets provenance USED edges.
            self._record_inputs(task, backend, target_qid, invocation)
            # Always replaced, even when empty, so a repeated attempt does not keep
            # the previous attempt's sweep.
            self._state.put_run_parameters(
                task_name, deepcopy(run_parameters), task_type, target_qid
            )
            postprocess_result = task.postprocess(backend, target_qid, run_result)
            if postprocess_result:
                # Each member is judged on its own R², not the representative's.
                result.output_parameters = apply(
                    task, backend, postprocess_result, target_qid, execution_record, result=result
                )

            message = f"{task_name} completed (MUX distribution)"
            self._state.update_task_status_to_completed(task_name, message, task_type, target_qid)
            written = result.calibration_write
            result.success, result.message = True, message
            result.task_id = distributed.task_id
            result.published = written is not None and written.applied
            self._notify(task_name, task_type, target_qid, None)

        except PostprocessValidationError as e:
            try:
                logger.warning(
                    "MUX result rejected for qid=%s (task=%s): %s",
                    target_qid,
                    task_name,
                    e,
                )
                _mark_failed(result, e)
                self._record_failure(task_name, task_type, target_qid, e)
            finally:
                self._finish(task_name, task_type, target_qid, execution_record)

        except Exception as e:
            try:
                logger.warning(
                    "Failed to process MUX result for qid=%s: %s",
                    target_qid,
                    e,
                    exc_info=True,
                )
                _mark_failed(result, e)
                self._record_failure(task_name, task_type, target_qid, e)
            finally:
                self._finish(task_name, task_type, target_qid, execution_record)
            if ends_batch(e) or isinstance(e, TaskPersistenceError):
                raise
            if is_persistence_failure(e):
                raise TaskPersistenceError(
                    f"Task {task_name} measured MUX member {target_qid} but recording its "
                    f"result failed: {e}"
                ) from e

        except BaseException as e:
            # A cancellation (for example a Prefect timeout) bypasses the handlers
            # above. Roll back any committed outputs and fail the qid so the parent
            # finalization does not merge an unsaved result into the execution.
            # Cleanup errors are only logged so they never mask the cancellation.
            _mark_failed(result, e)
            try:
                self._record_failure(task_name, task_type, target_qid, e)
            except Exception:
                logger.exception(
                    "Failed to record cancelled MUX result for qid=%s (task=%s)",
                    target_qid,
                    task_name,
                )
            try:
                self._finish(task_name, task_type, target_qid, execution_record)
            except Exception:
                logger.exception(
                    "Failed to record history of cancelled MUX result for qid=%s (task=%s)",
                    target_qid,
                    task_name,
                )
            raise

        else:
            self._finish(task_name, task_type, target_qid, execution_record)

    def _finish(
        self,
        task_name: str,
        task_type: str,
        target_qid: str,
        execution_record: "ExecutionRecord",
    ) -> None:
        """End one distributed qid's run and record its result in history.

        The representative's measurement already ran, so a failed history write
        surfaces as ``TaskPersistenceError``: retrying the batch would measure again.
        """
        self._state.end_task(task_name, task_type, target_qid)
        executed_task = self._state.get_task(task_name, task_type, target_qid)
        try:
            self.history_recorder.record_task_result(executed_task, execution_record.to_datamodel())
            if self._source_task_id is not None:
                self.history_recorder.set_source_task_id(
                    project_id=execution_record.project_id,
                    task_id=executed_task.task_id,
                    source_task_id=self._source_task_id,
                )
        except Exception as e:
            if isinstance(e, TaskPersistenceError) or getattr(e, "abort_batch_retry", False):
                raise
            logger.exception(
                "Failed to record distributed history for qid=%s (task=%s)", target_qid, task_name
            )
            raise TaskPersistenceError(
                f"Task {task_name} measured MUX member {target_qid} but recording its "
                f"history failed: {e}"
            ) from e

    def _record_inputs(
        self,
        task: "TaskProtocol",
        backend: "BaseBackend",
        target_qid: str,
        invocation: "TaskInvocation | None",
    ) -> None:
        """Record one distributed qid's own inputs; never fails the distribution.

        The inputs only document which calibration the result came from, so a
        lookup failure is logged and the qid is recorded without them.
        """
        task_name = task.get_name()
        try:
            resolved = self._parameter_resolver.resolve_distributed_inputs(
                task, backend, target_qid, invocation
            )
        except Exception as e:
            logger.warning(
                "Could not resolve MUX input parameters for qid=%s (task=%s): %s",
                target_qid,
                task_name,
                e,
                exc_info=True,
            )
            return
        if resolved:
            self._state.put_input_parameters(
                task_name, dict(resolved), task.get_task_type(), target_qid
            )

    def _record_failure(
        self, task_name: str, task_type: str, target_qid: str, error: BaseException
    ) -> None:
        """Mark one distributed qid as failed, matching ``TaskRunner._record_failure``.

        Outputs committed before the failure (for example when the database save
        raised) are rolled back, restoring the calib_data values they replaced.
        Must be called from the ``except`` block handling ``error`` so the active
        traceback is recorded.
        """
        self._state.clear_output_parameters(task_name, task_type, target_qid)
        self._state.update_task_status_to_failed(
            task_name,
            str(error),
            task_type,
            target_qid,
            truncate_stack_trace(traceback.format_exc()),
        )
        self._notify(task_name, task_type, target_qid, str(error))

    def _notify(self, task_name: str, task_type: str, qid: str, error: str | None) -> None:
        """Report one qid's terminal outcome to the listener, if any."""
        if self._on_outcome is not None:
            self._on_outcome(task_name, task_type, qid, error)
