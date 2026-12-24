"""The conformance kit postprocesses a batch result as the executor does: by the runner's
``postprocess``, or by the task's when the runner returns ``None`` or there is no runner."""

from __future__ import annotations

from functools import cached_property
from typing import Any, ClassVar

import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    BatchRunner,
    FigureArtifact,
    OutputParameterSpec,
    PostProcessResult,
    PreProcessResult,
    RunResult,
)
from qdash.plugin_sdk.testing import assert_task_conforms, isolated_task_registry


class PostBackend(BaseBackend):
    name = "post_lab"

    def __init__(self) -> None:
        self.instance: object | None = None

    @override
    def connect(self) -> None:
        self.instance = object()

    @override
    def get_instance(self) -> object:
        return self.instance


class PostRunner(BatchRunner):
    """Returns ``result`` from ``postprocess`` and records each call."""

    def __init__(self, result: object) -> None:
        self.result = result
        self.calls: list[tuple[str, str, object]] = []

    @override
    def run(self, backend: Any, qids: list[str]) -> RunResult:
        return RunResult(raw_result={"batch": list(qids)})

    @override
    def postprocess(
        self, backend: Any, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult | None:
        self.calls.append((execution_id, qid, run_result.raw_result))
        return self.result  # ty: ignore[invalid-explicit-return]


class PostTask(BaseTask):
    """Records the run results its ``postprocess`` receives."""

    name = ""
    backend = "post_lab"
    task_type = "qubit"
    output_spec: ClassVar = {"t1": OutputParameterSpec(unit="μs")}
    postprocessed: ClassVar[list[object]] = []

    @override
    def preprocess(self, backend: BaseBackend, qid: str) -> PreProcessResult:
        return PreProcessResult()

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return RunResult(raw_result={"single": qid})

    @override
    def postprocess(
        self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        type(self).postprocessed.append(run_result.raw_result)
        self.output_parameters["t1"].value = 10.0
        return PostProcessResult(output_parameters=self.output_parameters)


class RunnerPostTask(PostTask):
    """Runs batches through a :class:`PostRunner` that returns ``runner_result``."""

    runner_result: ClassVar[object] = None
    runners: ClassVar[list[PostRunner]] = []

    @cached_property
    @override
    def batch_runner(self) -> PostRunner:
        runner = PostRunner(self.runner_result)
        type(self).runners.append(runner)
        return runner


def _task(runner_result: object) -> type[RunnerPostTask]:
    class BatchPostTask(RunnerPostTask):
        name = "BatchPostTask"

    BatchPostTask.runner_result = runner_result
    BatchPostTask.runners = []
    BatchPostTask.postprocessed = []
    return BatchPostTask


def _check(task_cls: type[BaseTask]) -> PostProcessResult | None:
    backend = PostBackend()
    backend.connect()
    return assert_task_conforms(task_cls, backend=backend, qid="2", execution_id="exec-7")


def test_runner_postprocess_result_is_used_without_the_task_fallback() -> None:
    accepted = PostProcessResult(
        output_parameters={}, figures=[FigureArtifact(plotly_json={"data": [], "layout": {}})]
    )
    with isolated_task_registry():
        task_cls = _task(accepted)
        assert _check(task_cls) is not None

    ((runner,),) = (task_cls.runners,)
    assert runner.calls == [("exec-7", "2", {"batch": ["2"]})]
    # Only the single-qid run reached the task's postprocess.
    assert task_cls.postprocessed == [{"single": "2"}]


def test_task_postprocess_handles_the_batch_when_the_runner_returns_none() -> None:
    with isolated_task_registry():
        task_cls = _task(None)
        assert _check(task_cls) is not None

    assert [len(runner.calls) for runner in task_cls.runners] == [1]
    assert task_cls.postprocessed == [{"single": "2"}, {"batch": ["2"]}]


def test_task_postprocess_handles_a_legacy_batch_run() -> None:
    with isolated_task_registry():

        class LegacyBatchTask(PostTask):
            name = "LegacyBatchTask"
            postprocessed: ClassVar[list[object]] = []

            @override
            def batch_run(self, backend: BaseBackend, qids: list[str]) -> RunResult:
                return RunResult(raw_result={"legacy": list(qids)})

        assert _check(LegacyBatchTask) is not None

    assert LegacyBatchTask.postprocessed == [{"single": "2"}, {"legacy": ["2"]}]


@pytest.mark.parametrize(
    ("runner_result", "message"),
    [
        pytest.param(
            {"t1": 1.0},
            r"batch_runner\.postprocess\(\) returned dict, not a PostProcessResult",
            id="wrong-type",
        ),
        pytest.param(
            PostProcessResult(output_parameters={}, validation_error="fit failed"),
            r"rejected its result on qid '2': fit failed",
            id="rejected",
        ),
        pytest.param(
            PostProcessResult(output_parameters={}, figures=[object()]),
            r"figure 0 is a object, which QDash cannot save",
            id="unsavable-figure",
        ),
        pytest.param(
            PostProcessResult(output_parameters={}, raw_data=[object()]),
            r"PostProcessResult\.raw_data",
            id="unsavable-raw-data",
        ),
    ],
)
def test_batch_postprocess_violations_fail_the_check(runner_result: object, message: str) -> None:
    with isolated_task_registry(), pytest.raises(AssertionError, match=message):
        _check(_task(runner_result))
