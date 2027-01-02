"""A ``BatchRunner`` assembled from a task's own batch steps.

A Qubex task whose batch measures whole MUXes (the CW bring-up tasks, Configure,
CheckAdaptiveChevron, CheckWaveform) keeps the batch logic beside its single-qubit logic, because both
share the task's per-MUX state. It returns a :class:`CallableBatchRunner` of those
steps as its ``batch_runner``, so the task runner drives them without the task
overriding any batch hook of ``BaseTask``. One-qubit tasks that measure each MUX
slot as a group use ``OneQubitBatchRunner`` instead.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from typing_extensions import override

from qdash.plugin_sdk import BatchRunner, BatchSpec

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from qdash.plugin_sdk import RunParameterModel, RunResult
    from qdash_qubex.backend import QubexBackend
    from qdash_qubex.tasks.base import QubexTask

    RunBatch = Callable[[QubexBackend, list[str]], RunResult]
    ResolveInputs = Callable[[QubexBackend, str], None]
    PrepareMuxParticipants = Callable[[Mapping[str, list[str]]], None]
    PostRunParameters = Callable[[str], "Mapping[str, RunParameterModel] | None"]
    ExtractRawData = Callable[[QubexBackend, list[str], RunResult], dict[str, list[Any]]]


def multiplexed_batch_spec(multiplexed: bool) -> BatchSpec:
    """What a task with a ``multiplex_qubits`` run parameter batches, up to the backend's own
    bound: the qubits of whole MUXes, which share their readout line. With the parameter off
    it measures a batch one qubit after another, so no qubit gains from sharing one."""
    return BatchSpec(
        max_targets=16, target_kind="one_qubit", grouping="mux" if multiplexed else "none"
    )


class CallableBatchRunner(BatchRunner):
    """Runs ``task``'s batch with the steps it passes in; an omitted step does nothing.

    ``run`` measures the batch. ``resolve_inputs``, ``prepare_mux_participants``,
    ``post_run_parameters``, and ``extract_raw_data`` implement the
    :class:`~qdash.plugin_sdk.BatchRunner` hooks of the same names; without
    ``extract_raw_data`` the task's ``batch_raw_data_by_qid`` extracts the raw data.
    ``batch_spec`` says what one batch of the workflow engine may hold; the default is one
    target.
    """

    def __init__(
        self,
        task: QubexTask,
        run: RunBatch,
        *,
        resolve_inputs: ResolveInputs | None = None,
        prepare_mux_participants: PrepareMuxParticipants | None = None,
        post_run_parameters: PostRunParameters | None = None,
        extract_raw_data: ExtractRawData | None = None,
        batch_spec: BatchSpec | None = None,
    ) -> None:
        self._task = task
        self._run = run
        self._resolve_inputs = resolve_inputs
        self._prepare_mux_participants = prepare_mux_participants
        self._post_run_parameters = post_run_parameters
        self._extract_raw_data = extract_raw_data
        self._batch_spec = BatchSpec() if batch_spec is None else batch_spec

    @property
    @override
    def batch_spec(self) -> BatchSpec:
        return self._batch_spec

    @override
    def resolve_inputs(self, backend: QubexBackend, qid: str) -> None:
        if self._resolve_inputs is not None:
            self._resolve_inputs(backend, qid)

    @override
    def prepare_mux_participants(self, participants_by_rep: Mapping[str, list[str]]) -> None:
        if self._prepare_mux_participants is not None:
            self._prepare_mux_participants(participants_by_rep)

    @override
    def run(self, backend: QubexBackend, qids: list[str]) -> RunResult:
        return self._run(backend, qids)

    @override
    def post_run_parameters(self, qid: str) -> Mapping[str, RunParameterModel] | None:
        return None if self._post_run_parameters is None else self._post_run_parameters(qid)

    @override
    def extract_raw_data(
        self, backend: QubexBackend, qids: list[str], run_result: RunResult
    ) -> dict[str, list[Any]]:
        if self._extract_raw_data is None:
            return self._task.batch_raw_data_by_qid(backend, qids, run_result)
        return self._extract_raw_data(backend, qids, run_result)
