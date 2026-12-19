"""MUX result distribution logic for calibration tasks.

This module provides the MuxDistributor class that fans out results from a
representative qubit to all other qubits in the same MUX group.

For MUX-level tasks (e.g. CheckResonatorSpectroscopy), the task runs once for
the representative qubit but produces results for all qubits in the MUX.
MuxDistributor handles postprocessing, saving, and recording for each
non-representative qubit.

Extracted from TaskExecutor to isolate MUX distribution concerns.
"""

import logging
import traceback
from collections.abc import Callable, Collection
from typing import TYPE_CHECKING

from qdash.common.mux_mapping import MuxMappingError, canonical_qid
from qdash.workflow.engine.task.artifacts import TaskArtifactSaver
from qdash.workflow.engine.task.input_resolver import TaskInputResolver
from qdash.workflow.engine.task.postprocess_policy import (
    R2Evaluation,
    commit_output_parameters,
    evaluate_r2,
    validate_output_parameters,
)
from qdash.workflow.engine.task.types import (
    PostprocessValidationError,
    TaskPersistenceError,
    truncate_stack_trace,
)

if TYPE_CHECKING:
    from qdash.common.mux_mapping import MuxMapping
    from qdash.datamodel.task_invocation import TaskInvocation
    from qdash.plugin_sdk import BaseBackend, RunResult
    from qdash.repository import FilesystemCalibDataSaver
    from qdash.workflow.engine.execution.record import ExecutionRecord
    from qdash.workflow.engine.task.backend_saver import BackendSaver
    from qdash.workflow.engine.task.history_recorder import TaskHistoryRecorder
    from qdash.workflow.engine.task.result_processor import TaskResultProcessor
    from qdash.workflow.engine.task.state_manager import TaskStateManager
    from qdash.workflow.engine.task.types import TaskProtocol

logger = logging.getLogger(__name__)

OutcomeListener = Callable[[str, str, str, "str | None"], None]
"""Called with ``(task_name, task_type, qid, error)`` once a distributed qid completes
(``error`` is ``None``) or fails."""


def _reject_validation_error(validation_error: str | None) -> None:
    """Raise when postprocess rejected the result for one distributed qid.

    Raised, not just recorded, so the failure carries the same
    ``PostprocessValidationError`` traceback as a ``TaskExecutor`` rejection and
    run triage classifies it as a validation failure.

    Raises
    ------
    PostprocessValidationError
        If ``validation_error`` is set.
    """
    if validation_error is not None and validation_error != "":
        raise PostprocessValidationError(validation_error)


def _reject_failed_r2(evaluation: R2Evaluation, task_name: str, qid: str) -> None:
    """Raise when a distributed qid's R² is missing, too low, or not finite.

    Raised before any output is committed, so a failed member keeps only its
    diagnostics and warnings and is recorded as failed.

    Raises
    ------
    ValueError
        If the R² evaluation did not pass.
    """
    if evaluation.passed:
        return
    evaluation.raise_if_failed()
    raise ValueError(f"{task_name} R² value is missing for qid {qid}")


class MuxDistributor:
    """Distributes MUX task results from a representative qubit to other qubits.

    Each member's R² is evaluated independently. A task with ``is_mux_level = True``
    that sets ``RunResult.r2`` must therefore give an entry for every member qid it
    distributes to, or omit ``r2`` entirely; a member missing from a non-empty
    ``r2`` is recorded as failed and none of its outputs are committed.

    Parameters
    ----------
    state_manager : TaskStateManager
        Manager for task state
    execution_id : str
        Current execution ID
    result_processor : TaskResultProcessor
        Processor for result validation
    data_saver : FilesystemCalibDataSaver
        Saver for figures and raw data
    history_recorder : TaskHistoryRecorder
        Recorder for task history
    backend_saver : BackendSaver
        Backend-specific persistence handler
    mux_mapping : MuxMapping | None
        The execution's MUX membership, pinned when the run was planned. A chip
        without a topology is pinned as :meth:`MuxMapping.legacy`. None means
        no mapping was pinned (for example the chip topology failed to
        resolve): MUX fan-out then raises :class:`MuxMappingError` and never
        reads the chip topology itself.
    input_resolver : TaskInputResolver | None
        Resolves each distributed qid's own inputs. Pass the executor's resolver
        so a re-execution records the qid's snapshot inputs; None resolves them
        from stored calibration only.
    on_outcome : OutcomeListener | None
        Told each distributed qid's terminal outcome, such as to emit its plugin event.
    publish_outputs : bool, default=True
        Whether accepted outputs update ``calib_data``. False stages them on the
        task result only, matching ``update_calibration_parameters=False``.
    """

    def __init__(
        self,
        state_manager: "TaskStateManager",
        execution_id: str,
        result_processor: "TaskResultProcessor",
        data_saver: "FilesystemCalibDataSaver",
        history_recorder: "TaskHistoryRecorder",
        backend_saver: "BackendSaver",
        mux_mapping: "MuxMapping | None" = None,
        input_resolver: TaskInputResolver | None = None,
        on_outcome: OutcomeListener | None = None,
        publish_outputs: bool = True,
    ) -> None:
        self._state_manager = state_manager
        self._execution_id = execution_id
        self._result_processor = result_processor
        self._artifacts = TaskArtifactSaver(state_manager, data_saver)
        self._history_recorder = history_recorder
        self._backend_saver = backend_saver
        self._mux_mapping = mux_mapping
        self._input_resolver = input_resolver or TaskInputResolver(state_manager)
        self._on_outcome = on_outcome
        self._publish_outputs = publish_outputs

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
        qualifying qids its caller asks for (``TaskExecutor.execute_batch``'s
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
        members: "Collection[str] | None" = None,
    ) -> None:
        """Distribute MUX task results to other qubits in the MUX.

        For MUX-level tasks, the task runs once for the representative qubit
        but produces results for all qubits in the MUX. This method calls
        postprocess for each other qubit to save their figures and output
        parameters.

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
        members : Collection[str] | None
            The MUX members that may receive the result; ``None`` fans out to every
            member. Members outside the representative's MUX are ignored.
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

        # Distributed results belong to the same planned call as the representative.
        representative = self._state_manager.get_task(
            task.get_name(), task.get_task_type(), representative_qid
        )
        # Members are canonical IDs; compare the representative in the same form
        # so that "Q12" never receives a second result as member "12".
        representative_member = canonical_qid(representative_qid)
        allowed = None if members is None else {canonical_qid(qid) for qid in members}
        for target_qid in mapping.qids_of(mux_id):
            if target_qid == representative_member:
                continue
            if allowed is not None and target_qid not in allowed:
                continue
            self._distribute_to_qid(
                task,
                backend,
                execution_record,
                run_result,
                target_qid,
                invocation=representative.invocation,
            )

    def _distribute_to_qid(
        self,
        task: "TaskProtocol",
        backend: "BaseBackend",
        execution_record: "ExecutionRecord",
        run_result: "RunResult",
        target_qid: str,
        invocation: "TaskInvocation | None" = None,
    ) -> None:
        """Postprocess, save, and record a MUX task result for a single qubit.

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
        target_qid : str
            The qubit ID to distribute results to
        """
        task_name = task.get_name()
        task_type = task.get_task_type()
        logger.debug("Processing MUX result for qid=%s (task=%s)", target_qid, task_name)

        try:
            distributed = self._state_manager.ensure_task_exists(task_name, task_type, target_qid)
            distributed.invocation = invocation
            self._state_manager.start_task(task_name, task_type, target_qid)
            # Recorded before postprocess so a rejected or failed result still
            # names the calibration it used and gets provenance USED edges.
            self._record_inputs(task, backend, target_qid, invocation)

            postprocess_result = task.postprocess(
                backend, self._execution_id, run_result, target_qid
            )

            if postprocess_result:
                self._state_manager.get_task(task_name, task_type, target_qid).warnings = list(
                    postprocess_result.warnings
                )
                # Artifacts are saved first so a rejected result keeps them for review.
                # As for the representative, a figure failure becomes a warning and
                # never skips the raw data or the backend save.
                self._artifacts.save_postprocess_artifacts(
                    postprocess_result, task_name, task_type, target_qid
                )
                # A rejected result publishes nothing and is not saved to the database.
                _reject_validation_error(postprocess_result.validation_error)
                outputs = (
                    validate_output_parameters(
                        state_manager=self._state_manager,
                        result_processor=self._result_processor,
                        execution_id=self._execution_id,
                        task=task,
                        output_parameters=postprocess_result.output_parameters,
                        qid=target_qid,
                    )
                    if postprocess_result.output_parameters
                    else None
                )
                # Each member is judged on its own R², not the representative's.
                _reject_failed_r2(
                    evaluate_r2(self._result_processor, task, run_result, target_qid),
                    task_name,
                    target_qid,
                )
                if outputs is not None:
                    commit_output_parameters(
                        self._state_manager, outputs, publish=self._publish_outputs
                    )
                self._backend_saver.save_mux_qid(task, execution_record, target_qid, backend)

            self._state_manager.update_task_status_to_completed(
                task_name, f"{task_name} completed (MUX distribution)", task_type, target_qid
            )
            self._notify(task_name, task_type, target_qid, None)

        except PostprocessValidationError as e:
            try:
                logger.warning(
                    "MUX result rejected for qid=%s (task=%s): %s",
                    target_qid,
                    task_name,
                    e,
                )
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
                self._record_failure(task_name, task_type, target_qid, e)
            finally:
                self._finish(task_name, task_type, target_qid, execution_record)

        except BaseException as e:
            # A cancellation (for example a Prefect timeout) bypasses the handlers
            # above. Roll back any committed outputs and fail the qid so the parent
            # finalization does not merge an unsaved result into the execution.
            # Cleanup errors are only logged so they never mask the cancellation.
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
        self._state_manager.end_task(task_name, task_type, target_qid)
        executed_task = self._state_manager.get_task(task_name, task_type, target_qid)
        try:
            self._history_recorder.record_task_result(
                executed_task, execution_record.to_datamodel()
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
            resolved = self._input_resolver.resolve_distributed_inputs(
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
            self._state_manager.put_input_parameters(
                task_name, dict(resolved), task.get_task_type(), target_qid
            )

    def _record_failure(
        self, task_name: str, task_type: str, target_qid: str, error: BaseException
    ) -> None:
        """Mark one distributed qid as failed, matching ``TaskExecutor._record_failure``.

        Outputs committed before the failure (for example when the database save
        raised) are rolled back, restoring the calib_data values they replaced.
        Must be called from the ``except`` block handling ``error`` so the active
        traceback is recorded.
        """
        self._state_manager.clear_output_parameters(task_name, task_type, target_qid)
        self._state_manager.update_task_status_to_failed(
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
