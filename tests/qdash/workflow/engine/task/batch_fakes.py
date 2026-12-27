"""A ``BatchRunner`` for fake tasks that keep their batch steps as their own methods."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from typing_extensions import override

from qdash.plugin_sdk import BatchRunner

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.plugin_sdk import RunParameterModel, RunResult


class MethodBatchRunner(BatchRunner):
    """Runs a fake task's batch with the task's ``run_batch`` method.

    The optional task methods ``batch_raw_data(backend, qids, run_result)``,
    ``post_run_parameters(qid)``, and ``prepare_batch_mux_participants(participants)``
    back the runner hooks of the same purpose. Without them the task runner extracts each
    qid with the task's ``extract_raw_data`` and keeps the run parameters it recorded
    before the run. Each lookup happens at call time, so a test can replace a task
    method with a mock after the runner exists.
    """

    def __init__(self, task: Any) -> None:
        self.task = task

    @override
    def prepare_mux_participants(self, participants_by_rep: Mapping[str, list[str]]) -> None:
        prepare = getattr(self.task, "prepare_batch_mux_participants", None)
        if prepare is not None:
            prepare(participants_by_rep)

    @override
    def run(self, backend: Any, qids: list[str]) -> RunResult:
        return cast("RunResult", self.task.run_batch(backend, qids))

    @override
    def post_run_parameters(self, qid: str) -> Mapping[str, RunParameterModel] | None:
        hook = getattr(self.task, "post_run_parameters", None)
        if hook is None:
            return None
        return cast("Mapping[str, RunParameterModel] | None", hook(qid))

    @override
    def extract_raw_data(
        self, backend: Any, qids: list[str], run_result: RunResult
    ) -> dict[str, list[Any]] | None:
        extract = getattr(self.task, "batch_raw_data", None)
        if extract is None:
            return None
        return cast("dict[str, list[Any]]", extract(backend, qids, run_result))
