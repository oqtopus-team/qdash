"""Complete each measured qid of a run: postprocess, accept, record, and fan out.

``TaskRunner`` measures a single qid or a batch, then hands each measured qid to
:class:`TargetCompleter`, so a single run's qid and every batch qid complete the same way.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.workflow.execution.task.errors import (
    ends_batch,
    is_persistence_failure,
    is_qid_validation_failure,
)
from qdash.workflow.execution.task.results.postprocess_policy import postprocess_r2

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from qdash.plugin_sdk import BaseBackend, BatchRunner, PostProcessResult, RunResult
    from qdash.workflow.execution.record.record import ExecutionRecord
    from qdash.workflow.execution.task.outcomes import TaskOutcomeRecorder
    from qdash.workflow.execution.task.results.mux_distributor import MuxDistributor
    from qdash.workflow.execution.task.results.postprocess_policy import PostprocessApplier
    from qdash.workflow.execution.task.types import (
        BackendProtocol,
        TaskExecutionResult,
        TaskProtocol,
    )


class TargetCompleter:
    """Postprocess measured qids, record each outcome, and fan MUX results out.

    Each qid whose outcome is recorded, and its event emitted, joins the caller's
    ``terminal_qids``, so a later error does not record and emit it again.
    """

    def __init__(
        self,
        *,
        postprocess: PostprocessApplier,
        outcomes: TaskOutcomeRecorder,
        mux_distributor: MuxDistributor,
    ) -> None:
        self._postprocess = postprocess
        self._outcomes = outcomes
        self._mux_distributor = mux_distributor

    def complete_batch(
        self,
        task: TaskProtocol,
        runner: BatchRunner,
        backend: BaseBackend,
        run_result: RunResult,
        results: dict[str, TaskExecutionResult],
        execution_record: ExecutionRecord | None,
        terminal_qids: set[str],
        mux_fanout: Mapping[str, Sequence[str]] | None = None,
        member_results: dict[str, TaskExecutionResult] | None = None,
    ) -> None:
        """Postprocess and persist each batch qid, recording validation failures per qid.

        Each qid goes through :meth:`complete` as a single run's qid does, with
        ``runner``'s ``postprocess`` tried before the task's.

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
                self.complete(
                    task,
                    backend,
                    run_result,
                    result,
                    execution_record,
                    terminal_qids,
                    runner=runner,
                    fan_out=qid in fanout,
                    members=fanout.get(qid),
                    member_results=member_results,
                    raise_rejection=False,
                )
            except Exception as e:
                if ends_batch(e):
                    raise
                if qid not in terminal_qids:
                    self._outcomes.record_failure(result, e)
                    terminal_qids.add(qid)
                if not is_persistence_failure(e):
                    continue
                if persistence_failure is None:
                    persistence_failure = e
                else:
                    persistence_failure.add_note(f"A later qid of the batch also failed: {e!r}")
        if persistence_failure is not None:
            raise persistence_failure

    def complete(
        self,
        task: TaskProtocol,
        backend: BaseBackend,
        run_result: RunResult,
        result: TaskExecutionResult,
        execution_record: ExecutionRecord | None,
        terminal_qids: set[str],
        *,
        fan_out: bool,
        raise_rejection: bool,
        runner: BatchRunner | None = None,
        members: Sequence[str] | None = None,
        member_results: dict[str, TaskExecutionResult] | None = None,
    ) -> None:
        """Postprocess one measured qid, record its outcome, then fan its result out.

        The qid joins ``terminal_qids`` once its outcome is recorded. When ``fan_out``
        is set and postprocess returned a result, it goes to the MUX ``members`` (every
        member when ``None``), whose own results ``member_results`` receives. A
        representative that fans out and is rejected is recorded failed, and its
        rejection is raised after the fan-out only with ``raise_rejection``, so it
        never withholds the members' results. Any other error is raised with the qid
        unrecorded.
        """
        postprocess_result = self.run_postprocess(task, backend, run_result, result.qid, runner)
        # A task that returns no postprocess result completes without outputs.
        representative_error = self._apply_and_record(
            task,
            backend,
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
                member_results=member_results,
            )
        if raise_rejection and representative_error is not None:
            raise representative_error

    def run_postprocess(
        self,
        task: TaskProtocol,
        backend: BackendProtocol,
        run_result: RunResult,
        qid: str,
        runner: BatchRunner | None = None,
    ) -> PostProcessResult:
        """Run ``qid``'s postprocessing.

        A batch's ``runner`` postprocesses the qid first; when it returns ``None``,
        or outside a batch, the task's ``postprocess`` does.
        """
        if runner is not None:
            postprocess_result = runner.postprocess(backend, qid, run_result)
            if postprocess_result is not None:
                return postprocess_result
        return task.postprocess(backend, qid, run_result)

    def _apply_and_record(
        self,
        task: TaskProtocol,
        backend: BaseBackend,
        postprocess_result: PostProcessResult | None,
        result: TaskExecutionResult,
        execution_record: ExecutionRecord | None,
        *,
        fan_out: bool,
    ) -> Exception | None:
        """Apply one qid's result and record its outcome before any MUX fan-out.

        Recording first means a member's later failure never rolls back a result
        that was already saved. A representative that fans out (``fan_out``) and is
        rejected is recorded failed, and the rejection is returned so the caller
        raises it only after the fan-out: it must not withhold the members' results.
        Any other error is raised unrecorded.

        The R² the postprocess result reports in ``quality_metrics`` is set on
        ``result``, also when the result is rejected.
        """
        reported_r2 = postprocess_r2(postprocess_result)
        result.r2 = {result.qid: reported_r2} if reported_r2 is not None else None
        if postprocess_result:
            try:
                result.output_parameters = self._postprocess.apply(
                    task, backend, postprocess_result, result.qid, execution_record, result=result
                )
            except Exception as e:
                if not fan_out or not is_qid_validation_failure(e):
                    raise
                self._outcomes.record_failure(result, e)
                return e
        self._outcomes.mark_completed(result, f"{result.task_name} is completed", "Completed")
        written = result.calibration_write
        result.published = written is not None and written.applied
        return None
