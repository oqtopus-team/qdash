"""Batch execution of a QM task: one QUA program measures several qubits simultaneously.

A Quantum Machines cluster has no readout MUX: any qubits of the QuAM state can share a
program, each with its own drive and its own frequency-multiplexed readout. A task that can
play its experiment on several qubits at once implements :meth:`QMTask.batch_program
<qdash_qm.tasks.base.QMTask.batch_program>` and returns a :class:`QMBatchRunner` as its
``batch_runner``.

The runner keeps each qid's inputs and run parameters as the task runner resolves them, builds
each qid's request as a run of that qid alone would, and runs the qids that share their run
parameters (so their sweep) as one program under one cluster claim. Each qid gets its own
result, raw data and postprocessing; a qid whose inputs or request are invalid fails alone,
before the cluster is claimed.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from typing_extensions import override

from qdash.plugin_sdk import BatchRunner, BatchSpec, RunResult
from qdash_qm.backend import QuaBatchRequest

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping

    from qdash.plugin_sdk import (
        BaseBackend,
        InputParameterModel,
        PostProcessResult,
        RunParameterModel,
    )
    from qdash_qm.backend import QuaProgramRequest, QuaProgramResult
    from qdash_qm.tasks.base import QMTask

__all__ = ["MAX_QUBITS_PER_PROGRAM", "QMBatchResults", "QMBatchRunner"]

MAX_QUBITS_PER_PROGRAM: Final = 64
"""The most qubits a runner puts in one program; the backend's ``BatchCapability`` (its
``max_batch_qubits`` option, else its QuAM qubit count) usually bounds a batch first."""


@dataclass(frozen=True)
class QMBatchResults:
    """What a batch measured: each qid's own program result, and why the others did not run.

    Attributes:
        results: The result of each qid that ran, its own streams only.
        errors: Why each qid that did not run was left out.

    """

    results: Mapping[str, QuaProgramResult]
    errors: Mapping[str, str]


class QMBatchRunner(BatchRunner):
    """Runs a QM task on several qubits in simultaneous QUA programs."""

    def __init__(self, task: QMTask, *, max_targets: int = MAX_QUBITS_PER_PROGRAM) -> None:
        """Run ``task``'s batches, at most ``max_targets`` qubits per program."""
        self.task = task
        self.max_targets = max_targets
        self._inputs: dict[str, dict[str, InputParameterModel]] = {}
        self._input_errors: dict[str, str] = {}
        self._runs: dict[str, dict[str, RunParameterModel]] = {}

    @property
    @override
    def batch_spec(self) -> BatchSpec:
        """Simultaneous qubits; qubits that share a port (a feedline) still share a program."""
        return BatchSpec(
            max_targets=self.max_targets,
            mode="simultaneous",
            target_kind="one_qubit",
            disjoint_resources=False,
        )

    @override
    def resolve_inputs(self, backend: BaseBackend, qid: str) -> None:
        """Resolve and check ``qid``'s inputs as a run of it alone would.

        A re-execution starts from the snapshot inputs applied for ``qid``. A qid whose inputs
        are missing or invalid fails alone in :meth:`run`.
        """
        task = self.task
        shared = task.input_parameters
        declarations = type(task).input_spec
        self._input_errors.pop(qid, None)
        self._inputs.pop(qid, None)
        if task.input_parameters_from_snapshot:
            task.input_parameters = {
                name: model.model_copy(deep=True) for name, model in shared.items()
            }
        else:
            task.input_parameters = {
                name: spec.create_model() for name, spec in declarations.items()
            }
        try:
            task.resolve_inputs(backend, qid)
            for name, declaration in declarations.items():
                declaration.validate_effective_value(name, task.input_parameters[name].value)
            self._inputs[qid] = task.input_parameters
        except ValueError as error:
            self._input_errors[qid] = str(error)
        finally:
            task.input_parameters = shared

    @override
    def input_parameters(self, qid: str) -> Mapping[str, InputParameterModel] | None:
        return self._inputs.get(qid)

    @override
    def record_run_parameters(self, qid: str) -> None:
        self._runs[qid] = {
            name: model.model_copy(deep=True) for name, model in self.task.run_parameters.items()
        }

    @contextmanager
    def _own(self, qid: str) -> Generator[None]:
        """Let the task's single-qubit code read ``qid``'s own inputs and run parameters."""
        task = self.task
        shared, shared_runs = task.input_parameters, task.run_parameters
        task.input_parameters = self._inputs.get(qid, shared)
        task.run_parameters = self._runs.get(qid, shared_runs)
        try:
            yield
        finally:
            task.input_parameters, task.run_parameters = shared, shared_runs

    def _run_key(self, qid: str) -> str:
        runs = self._runs.get(qid, self.task.run_parameters)
        return repr(sorted((name, model.model_dump()) for name, model in runs.items()))

    @override
    def run(self, backend: BaseBackend, qids: list[str]) -> RunResult:
        """Measure the qids that share their run parameters in one program each.

        Raises:
            ClusterBusyError: If the cluster, its queue, or its ports stay busy too long; the
                whole batch fails, as a single run would.

        """
        task = self.task
        qm_backend = task.qm_backend(backend)
        errors = {qid: self._input_errors[qid] for qid in qids if qid in self._input_errors}
        requests: dict[str, QuaProgramRequest] = {}
        groups: dict[str, list[str]] = {}
        for qid in qids:
            if qid in errors:
                continue
            with self._own(qid):
                try:
                    requests[qid] = task.build_request(qm_backend.resolve_qubit(qid))
                except (TypeError, ValueError) as error:
                    errors[qid] = str(error)
                    continue
            groups.setdefault(self._run_key(qid), []).append(qid)
        results: dict[str, QuaProgramResult] = {}
        for group in groups.values():
            if len(group) == 1:
                results[group[0]] = qm_backend.run_qua_program(requests[group[0]])
                continue
            members = tuple(requests[qid] for qid in group)
            batch = QuaBatchRequest(members, build=task.batch_program(members))
            results.update(zip(group, qm_backend.run_qua_batch(batch), strict=True))
        return RunResult(raw_result=QMBatchResults(results=results, errors=errors))

    @override
    def extract_raw_data(
        self, backend: BaseBackend, qids: list[str], run_result: RunResult
    ) -> dict[str, list[Any]] | None:
        """Each measured qid's raw data from its own result, as after a run of it alone."""
        batch = run_result.raw_result
        if not isinstance(batch, QMBatchResults):
            return None
        return {
            qid: self.task.extract_raw_data(backend, qid, RunResult(raw_result=batch.results[qid]))
            for qid in qids
            if qid in batch.results
        }

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult | None:
        """Postprocess ``qid`` from its own result, with its own inputs and run parameters.

        A qid the batch left out is rejected with the reason.
        """
        batch = run_result.raw_result
        if not isinstance(batch, QMBatchResults):
            return None
        task = self.task
        error = batch.errors.get(qid)
        if error is None and qid not in batch.results:
            error = "the batch produced no result for it"
        if error is not None:
            return task.reject(task.rejection(qid, error))
        with self._own(qid):
            return task.postprocess(backend, qid, RunResult(raw_result=batch.results[qid]))
