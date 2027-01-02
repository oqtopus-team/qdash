"""Batch execution of two-qubit tasks over several couplings in one Qubex session.

A coupling task whose ``batch_runner`` is a :class:`TwoQubitBatchRunner` measures a
batch of couplings (``"0-1"``, ``"4-5"``, ...) that the scheduler already chose not to
conflict, in one backend session, instead of one task run per coupling. It shares the
one-qubit runner's machinery (:class:`~qdash_qubex.tasks._multiplexed.one_qubit.OneQubitBatchRunner`):
each coupling's inputs are resolved from its own stored calibration, every coupling's
context is restored and checked with the task's ``prepare_run`` before the first
measurement, a coupling whose inputs, context or measurement fail on their data fails
alone, and a cancellation or an error that left the hardware state unknown ends the
batch.

The couplings are one group, split by ``max_targets_per_acquisition``. With the task's
``measure_group`` each part is one Qubex call; without it, which is the case of every
two-qubit Qubex routine today, each coupling runs in turn with the task's own ``run``.
``run`` saves the calibration note after every measurement; in a batch those saves are
held back and the note is saved once, after the last coupling, so a batch of N
couplings writes it once instead of N times. A task whose ``run`` never saves the note
leaves it unsaved in a batch too.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

from typing_extensions import override

from qdash.plugin_sdk import BatchSpec, RunResult
from qdash_qubex.tasks._multiplexed.one_qubit import (
    MeasureGroup,
    MissingResult,
    OneQubitBatchRunner,
    QubitGroupResults,
)
from qdash_qubex.tasks._runtime.batch_errors import deferred_note_saves, measured_batch_scope

if TYPE_CHECKING:
    from qdash_qubex.backend import QubexBackend
    from qdash_qubex.tasks.base import QubexTask

# Couplings one Qubex call measures together: two qubits each, as many qubits as a
# one-qubit group of ``MAX_TARGETS_PER_ACQUISITION``.
MAX_COUPLINGS_PER_ACQUISITION: Final = 8


class TwoQubitBatchRunner(OneQubitBatchRunner):
    """The ``batch_runner`` of a two-qubit Qubex task: measures its couplings in one session.

    The task keeps its own base class and returns one runner per task instance as its
    ``batch_runner`` (a ``functools.cached_property``), as for one-qubit tasks. A target
    is labeled with its Qubex coupling label (``"Q00-Q01"``). ``measure_group``, when
    given, measures part of the couplings with one Qubex call and returns each
    coupling's result; ``reports_r2`` says whether the task's ``fit_r2`` reads an R² for
    a coupling. ``save_after_batch`` False drops the note saves the couplings' runs ask
    for instead of saving once at the end.
    """

    def __init__(
        self,
        task: QubexTask,
        *,
        measure_group: MeasureGroup | None = None,
        reports_r2: bool = False,
        max_targets_per_acquisition: int = MAX_COUPLINGS_PER_ACQUISITION,
        missing_result: MissingResult | None = None,
        save_after_batch: bool = True,
    ) -> None:
        super().__init__(
            task,
            measure_group=measure_group,
            reports_r2=reports_r2,
            max_targets_per_acquisition=max_targets_per_acquisition,
            missing_result=missing_result,
        )
        self.saves_after_batch = save_after_batch

    @property
    @override
    def batch_spec(self) -> BatchSpec:
        """Up to ``max_targets_per_acquisition`` couplings on distinct hardware, measured
        in one Qubex call with ``measure_group``, else one after another in one session."""
        return BatchSpec(
            max_targets=self.max_targets_per_acquisition,
            mode="session_sequential" if self.measures_each_qubit else "simultaneous",
            target_kind="two_qubit",
            disjoint_resources=True,
        )

    @override
    def target_label(self, backend: QubexBackend, qid: str) -> str:
        """The Qubex coupling label of coupling ``qid``, such as ``"Q00-Q01"``."""
        return self.task.get_coupling_label(backend, qid)

    @override
    def plan_groups(self, backend: QubexBackend, qids: list[str]) -> list[list[str]]:
        """Every coupling in one group, in order: the scheduler chose them not to conflict."""
        return [qids] if qids else []

    @override
    def run(self, backend: QubexBackend, qids: list[str]) -> RunResult:
        """Measure ``qids`` in one session and save the calibration note once at the end.

        Every note save the couplings' runs (or the group calls) ask for is held back;
        when any did, the note is saved once after the last coupling, within the batch's
        :func:`measured_batch_scope`, so a failed write never measures the batch again.
        """
        with measured_batch_scope(self.task):
            with deferred_note_saves(self.task) as deferred:
                result = self._run_groups(backend, qids)
            if deferred.requested and self.saves_after_batch:
                self.task.save_calibration(backend)
        return result

    @override
    def extract_raw_data(
        self, backend: QubexBackend, qids: list[str], run_result: RunResult
    ) -> dict[str, list[Any]]:
        """Each coupling's raw data, as the task's ``extract_raw_data`` gives it after a run.

        A coupling measured with the task's ``run`` holds that run's own result, which the
        task extracts as after a single run; group calls are split as for one qubit.
        """
        batch = run_result.raw_result
        if not isinstance(batch, QubitGroupResults) or not self.measures_each_qubit:
            return super().extract_raw_data(backend, qids, run_result)
        return {
            qid: (
                self.task.extract_raw_data(backend, qid, RunResult(raw_result=batch.results[qid]))
                if qid in batch.results
                else []
            )
            for qid in qids
        }
