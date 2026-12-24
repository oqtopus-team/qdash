"""The runner a task hands QDash to measure several qids in one experiment."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.plugin_sdk.parameters import InputParameterModel, RunParameterModel
    from qdash.plugin_sdk.results import PostProcessResult, RunResult

__all__ = ["BatchRunner"]


class BatchRunner(ABC):
    """How a task measures a batch of qids in one run.

    A task opts into batch execution by returning a runner from
    :attr:`BaseTask.batch_runner <qdash.plugin_sdk.BaseTask.batch_runner>`. A runner
    usually holds per-qid state for one batch, so a task creates one per task instance,
    typically with ``functools.cached_property``.

    Batch execution runs neither the task's ``resolve_inputs`` nor its ``prepare_run``. For
    each qid, after applying the qid's re-execution snapshot, the executor calls
    :meth:`resolve_inputs`, records :meth:`input_parameters`, calls the task's
    ``resolve_run_parameters`` and records the run parameters, and then calls
    :meth:`record_run_parameters`. It then calls :meth:`prepare_mux_participants` and
    :meth:`run` once for every qid, re-records each :meth:`post_run_parameters`, saves
    :meth:`extract_raw_data` (or, when that returns ``None``, the task's
    ``extract_raw_data`` for each qid), and postprocesses each qid with
    :meth:`postprocess`, or with the task's ``postprocess`` when that returns ``None``.

    Every hook takes its arguments in the order ``(backend, qids | qid, run_result)``, as
    the task's hooks do.

    Only :meth:`run` is required; every other hook defaults to doing nothing.
    """

    def resolve_inputs(self, backend: Any, qid: str) -> None:
        """Resolve ``qid``'s own calibration inputs before its run parameters are recorded.

        The executor calls this right after it applies ``qid``'s snapshot, so a
        re-execution resolves the snapshot's inputs. The default does nothing.
        """

    def input_parameters(self, qid: str) -> Mapping[str, InputParameterModel] | None:
        """The inputs resolved for ``qid``, which the executor records on its result.

        Return ``None`` when the runner resolved no inputs for ``qid``; the default.
        """
        return None

    def record_run_parameters(self, qid: str) -> None:
        """Keep the run parameters the task just resolved and recorded for ``qid``.

        The executor calls this after the task's ``resolve_run_parameters`` for ``qid``,
        while the task's ``run_parameters`` hold ``qid``'s values, so a runner whose
        qids may have different run parameters (each replaying its own snapshot) can
        measure each with its own. The default does nothing.
        """

    def prepare_mux_participants(self, participants_by_rep: Mapping[str, list[str]]) -> None:
        """Receive each MUX representative with the qubits of its MUX that still run.

        Each list starts with the representative. Every batch replaces the previous
        value, and a batch that fans out no MUX-level result passes ``{}``. The default
        does nothing.
        """

    @abstractmethod
    def run(self, backend: Any, qids: list[str]) -> RunResult:
        """Measure every qid of the batch and return one result for all of them.

        ``RunResult.r2`` maps each qid to its own R², and :meth:`postprocess` (or the
        task's ``postprocess``) receives the returned result once per qid.
        """

    def post_run_parameters(self, qid: str) -> Mapping[str, RunParameterModel] | None:
        """``qid``'s run parameters when :meth:`run` changed them, else ``None``.

        The executor re-records them on ``qid``'s result after :meth:`run`, also when
        :meth:`run` raised, so a qid whose measurement differed from what was recorded
        before the run (such as a retry with a wider sweep) names what ran. The default
        returns ``None``.
        """
        return None

    def extract_raw_data(
        self, backend: Any, qids: list[str], run_result: RunResult
    ) -> dict[str, list[Any]] | None:
        """Return raw artifacts grouped by qid for the batch result, or ``None``.

        Each list follows the rules of :meth:`BaseTask.extract_raw_data
        <qdash.plugin_sdk.BaseTask.extract_raw_data>`; a qid left out saves nothing.
        ``None``, the default, extracts each qid with the task's ``extract_raw_data``
        from the batch ``run_result``.
        """
        return None

    def postprocess(
        self, backend: Any, qid: str, run_result: RunResult
    ) -> PostProcessResult | None:
        """Postprocess ``qid`` from a batch ``run_result``, or return ``None`` to use ``task.postprocess``.

        The executor calls this once for each qid of the batch, after
        :meth:`extract_raw_data`. A runner overrides it when the batch result needs
        unwrapping before the task's single-qid ``postprocess`` can read it, such as
        a result that holds each qid's part separately or a qid the batch skipped.
        MUX members that a MUX-level result fans out to are always postprocessed by
        the task's ``postprocess``. ``None``, the default, passes ``run_result``
        unchanged to the task's ``postprocess``.
        """
        return None
