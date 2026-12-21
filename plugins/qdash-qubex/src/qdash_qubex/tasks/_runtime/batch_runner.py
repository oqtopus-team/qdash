"""A ``BatchRunner`` assembled from a task's own batch steps.

A Qubex task whose batch measures whole MUXes (the CW bring-up tasks, Configure,
CheckAdaptiveChevron, CheckWaveform) keeps the batch logic beside its single-qubit logic, because both
share the task's per-MUX state. It returns a :class:`CallableBatchRunner` of those
steps as its ``batch_runner``, so the executor drives them without the task
overriding any batch hook of ``BaseTask``. One-qubit tasks that measure each MUX
slot as a group use ``OneQubitBatchRunner`` instead.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from typing_extensions import override

from qdash.plugin_sdk import BatchRunner

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from qdash.plugin_sdk import RunParameterModel, RunResult
    from qdash_qubex.backend import QubexBackend

    RunBatch = Callable[[QubexBackend, list[str]], RunResult]
    PrepareInputs = Callable[[QubexBackend, str], None]
    PrepareMuxParticipants = Callable[[Mapping[str, list[str]]], None]
    PostRunParameters = Callable[[str], "Mapping[str, RunParameterModel] | None"]
    ExtractRawData = Callable[[QubexBackend, RunResult, list[str]], dict[str, list[Any]]]


class CallableBatchRunner(BatchRunner):
    """Runs a batch with the steps a task passes in; an omitted step does nothing.

    ``run`` measures the batch. ``prepare_inputs``, ``prepare_mux_participants``,
    ``post_run_parameters``, and ``extract_raw_data`` implement the
    :class:`~qdash.plugin_sdk.BatchRunner` hooks of the same names; without
    ``extract_raw_data`` the task's ``extract_batch_raw_data`` extracts the raw data.
    """

    def __init__(
        self,
        run: RunBatch,
        *,
        prepare_inputs: PrepareInputs | None = None,
        prepare_mux_participants: PrepareMuxParticipants | None = None,
        post_run_parameters: PostRunParameters | None = None,
        extract_raw_data: ExtractRawData | None = None,
    ) -> None:
        self._run = run
        self._prepare_inputs = prepare_inputs
        self._prepare_mux_participants = prepare_mux_participants
        self._post_run_parameters = post_run_parameters
        self._extract_raw_data = extract_raw_data

    @override
    def prepare_inputs(self, backend: QubexBackend, qid: str) -> None:
        if self._prepare_inputs is not None:
            self._prepare_inputs(backend, qid)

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
        self, backend: QubexBackend, run_result: RunResult, qids: list[str]
    ) -> dict[str, list[Any]] | None:
        if self._extract_raw_data is None:
            return None
        return self._extract_raw_data(backend, run_result, qids)
