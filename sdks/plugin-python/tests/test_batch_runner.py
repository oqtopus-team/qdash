"""A task runs batches through its ``BatchRunner``, or through a legacy ``batch_run``."""

from __future__ import annotations

from functools import cached_property
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    BatchRunner,
    InputParameterModel,
    OutputParameterSpec,
    PostProcessResult,
    PreProcessResult,
    RunParameterSpec,
    RunResult,
    batch_run_stub,
)
from qdash.plugin_sdk.stability import get_api_stability
from qdash.plugin_sdk.testing import assert_task_conforms, isolated_task_registry

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path


class RunnerBackend(BaseBackend):
    name = "runner_lab"

    def __init__(self) -> None:
        self.instance: object | None = None

    @override
    def connect(self) -> None:
        self.instance = object()

    @override
    def get_instance(self) -> object:
        return self.instance


class SavesItself:
    """A NetCDFArtifact without NumPy: it writes a placeholder file."""

    def save_netcdf(self, path: Path) -> Path:
        path.write_bytes(b"CDF")
        return path


class RunOnly(BatchRunner):
    @override
    def run(self, backend: Any, qids: list[str]) -> RunResult:
        return RunResult(raw_result=list(qids))


class RecordingRunner(BatchRunner):
    """Records the hooks it receives and the shots the task resolved for each qid."""

    def __init__(self, task: BaseTask, raw_data: dict[str, list[Any]] | None) -> None:
        self.task = task
        self.raw_data = raw_data
        self.calls: list[tuple[str, object]] = []
        self.shots: dict[str, object] = {}

    @override
    def prepare_inputs(self, backend: Any, qid: str) -> None:
        self.calls.append(("prepare_inputs", qid))

    @override
    def record_run_parameters(self, qid: str) -> None:
        self.calls.append(("record_run_parameters", qid))
        self.shots[qid] = self.task.run_parameters["shots"].value

    @override
    def prepare_mux_participants(self, participants_by_rep: Mapping[str, list[str]]) -> None:
        self.calls.append(("prepare_mux_participants", dict(participants_by_rep)))

    @override
    def run(self, backend: Any, qids: list[str]) -> RunResult:
        self.calls.append(("run", list(qids)))
        return RunResult(raw_result=None)

    @override
    def extract_raw_data(
        self, backend: Any, run_result: RunResult, qids: list[str]
    ) -> dict[str, list[Any]] | None:
        self.calls.append(("extract_raw_data", list(qids)))
        return self.raw_data


class StubTask(BaseTask):
    name = ""
    backend = "runner_lab"
    task_type = "qubit"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = dict[str, OutputParameterSpec]()
    run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
        "shots": RunParameterSpec(value_type="int", default=128)
    }

    @override
    def preprocess(self, backend: BaseBackend, qid: str) -> PreProcessResult:
        return PreProcessResult()

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return RunResult(raw_result=None)

    @override
    def postprocess(
        self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        return PostProcessResult(output_parameters={})


class RunnerTask(StubTask):
    """A task whose runner returns ``raw_data`` and falls back to ``extract_batch_raw_data``."""

    raw_data: ClassVar[dict[str, list[Any]] | None] = None
    fallback: ClassVar[dict[str, list[Any]]] = {}

    @cached_property
    @override
    def batch_runner(self) -> RecordingRunner:
        return RecordingRunner(self, self.raw_data)

    @override
    def resolve_run_parameters(self, backend: BaseBackend, qid: str) -> None:
        self.run_parameters["shots"].value = 1000 + int(qid)

    @override
    def extract_raw_data(self, run_result: RunResult) -> list[Any]:
        return [SavesItself()]

    @override
    def extract_batch_raw_data(
        self, backend: BaseBackend, run_result: RunResult, qids: list[str]
    ) -> dict[str, list[Any]]:
        return self.fallback


def test_batch_runner_is_a_stable_exported_contract() -> None:
    assert get_api_stability("BatchRunner") == "stable"
    with pytest.raises(TypeError, match="abstract"):
        BatchRunner()  # ty: ignore[abstract-class-instantiation]


def test_every_hook_but_run_defaults_to_doing_nothing() -> None:
    runner = RunOnly()
    run_result = runner.run(object(), ["0", "1"])

    runner.prepare_inputs(object(), "0")
    runner.record_run_parameters("0")
    runner.prepare_mux_participants({"0": ["0", "1"]})
    assert run_result.raw_result == ["0", "1"]
    assert runner.input_parameters("0") is None
    assert runner.post_run_parameters("0") is None
    assert runner.extract_raw_data(object(), run_result, ["0"]) is None
    assert runner.postprocess(object(), "exec", run_result, "0") is None


def test_a_task_without_a_runner_or_batch_run_runs_one_qid_at_a_time() -> None:
    assert BaseTask.supports_batch_run() is False
    assert not StubTask.supports_batch_run()
    assert StubTask().batch_runner is None


def test_a_cached_runner_makes_a_task_batch_capable_with_one_runner_per_instance() -> None:
    task = RunnerTask()

    assert RunnerTask.supports_batch_run()
    first_runner = task.batch_runner
    assert task.batch_runner is first_runner
    assert RunnerTask().batch_runner is not task.batch_runner
    assert task.batch_runner.task is task


def test_a_class_level_runner_makes_a_task_batch_capable() -> None:
    class SharedRunnerTask(StubTask):
        batch_runner = RunOnly()

    assert SharedRunnerTask.supports_batch_run()
    assert isinstance(SharedRunnerTask().batch_runner, RunOnly)


def test_a_task_may_switch_off_an_inherited_runner() -> None:
    class NoBatchTask(RunnerTask):
        batch_runner = None

    assert not NoBatchTask.supports_batch_run()
    assert NoBatchTask().batch_runner is None


def test_a_legacy_batch_run_still_makes_a_task_batch_capable() -> None:
    class LegacyTask(StubTask):
        @override
        def batch_run(self, backend: BaseBackend, qids: list[str]) -> RunResult:
            return RunResult(raw_result=None)

    class StubbedTask(StubTask):
        @override
        @batch_run_stub
        def batch_run(self, backend: BaseBackend, qids: list[str]) -> RunResult:
            raise NotImplementedError

    assert LegacyTask.supports_batch_run()
    assert LegacyTask().batch_runner is None
    assert not StubbedTask.supports_batch_run()


def test_a_runner_wins_over_a_stubbed_batch_run() -> None:
    class RunnerWithStubTask(RunnerTask):
        @override
        @batch_run_stub
        def batch_run(self, backend: BaseBackend, qids: list[str]) -> RunResult:
            raise NotImplementedError

    assert RunnerWithStubTask.supports_batch_run()


def test_input_parameters_may_return_any_mapping() -> None:
    class InputRunner(RunOnly):
        @override
        def input_parameters(self, qid: str) -> Mapping[str, InputParameterModel] | None:
            return {"f": InputParameterModel(parameter_name="f", value=float(qid))}

    inputs = InputRunner().input_parameters("5")

    assert inputs is not None
    assert inputs["f"].value == 5.0


def _registered(
    raw_data: dict[str, list[Any]] | None, fallback: dict[str, list[Any]]
) -> type[RunnerTask]:
    class ConformingRunnerTask(RunnerTask):
        name = "ConformingRunnerTask"

    ConformingRunnerTask.raw_data = raw_data
    ConformingRunnerTask.fallback = fallback
    return ConformingRunnerTask


def _check(task_cls: type[BaseTask], **kwargs: Any) -> PostProcessResult | None:
    backend = RunnerBackend()
    backend.connect()
    return assert_task_conforms(task_cls, backend=backend, qid="3", **kwargs)


def test_conformance_kit_runs_the_runner_lifecycle_as_the_executor_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[RecordingRunner] = []
    original = RecordingRunner.__init__

    def recording_init(self: RecordingRunner, *args: Any) -> None:
        original(self, *args)
        created.append(self)

    monkeypatch.setattr(RecordingRunner, "__init__", recording_init)
    with isolated_task_registry():
        assert _check(_registered({"3": [SavesItself()]}, {})) is not None

    (runner,) = created
    assert runner.calls == [
        ("prepare_inputs", "3"),
        ("record_run_parameters", "3"),
        ("prepare_mux_participants", {}),
        ("run", ["3"]),
        ("extract_raw_data", ["3"]),
    ]
    assert runner.shots == {"3": 1003}


def test_conformance_kit_checks_the_runners_batch_raw_data() -> None:
    with (
        isolated_task_registry(),
        pytest.raises(AssertionError, match=r"\['3'\] returned no raw data"),
    ):
        _check(_registered({}, {"3": [SavesItself()]}), require_raw_data=True)


def test_conformance_kit_falls_back_to_extract_batch_raw_data() -> None:
    with isolated_task_registry():
        assert _check(_registered(None, {"3": [SavesItself()]}), require_raw_data=True) is not None
        with pytest.raises(AssertionError, match=r"\['3'\] returned no raw data"):
            _check(_registered(None, {}), require_raw_data=True)
