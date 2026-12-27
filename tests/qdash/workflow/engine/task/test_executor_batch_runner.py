"""TaskExecutor runs a task's batch through its ``BatchRunner``, which a batch requires."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar
from unittest.mock import MagicMock

import pytest
from typing_extensions import override

from qdash.datamodel.task import QubitTaskModel, TaskStatusModel
from qdash.plugin_sdk import (
    BatchRunner,
    InputParameterModel,
    InputParameterSpec,
    OutputParameterModel,
    OutputParameterSpec,
    PostProcessResult,
    RunParameterModel,
    RunResult,
)
from qdash.workflow.engine.task.artifacts import extract_batch_raw_data
from qdash.workflow.engine.task.executor import TaskExecutor
from qdash.workflow.engine.task.types import TaskExecutionError

if TYPE_CHECKING:
    from collections.abc import Mapping


class _Session:
    name = "test-session"


class RecordingRunner(BatchRunner):
    """Records every hook in ``events`` and the shots the task resolved for each qid."""

    def __init__(self, task: RunnerTask) -> None:
        self.task = task
        self.events = task.events
        self.shots: dict[str, object] = {}
        self.participants: Mapping[str, list[str]] | None = None
        self.raw_data: dict[str, list[Any]] | None = None
        self.changed: dict[str, dict[str, RunParameterModel]] = {}
        self.error: BaseException | None = None

    @override
    def resolve_inputs(self, backend: Any, qid: str) -> None:
        self.events.append(f"resolve_inputs:{qid}")

    @override
    def input_parameters(self, qid: str) -> Mapping[str, InputParameterModel] | None:
        if qid == "8":
            return None
        return {"readout_amplitude": InputParameterModel(value=0.01 * int(qid))}

    @override
    def record_run_parameters(self, qid: str) -> None:
        self.events.append(f"record_run_parameters:{qid}")
        self.shots[qid] = self.task.run_parameters["shots"].value

    @override
    def prepare_mux_participants(self, participants_by_rep: Mapping[str, list[str]]) -> None:
        self.events.append("prepare_mux_participants")
        self.participants = participants_by_rep

    @override
    def run(self, backend: Any, qids: list[str]) -> RunResult:
        self.events.append(f"run:{','.join(qids)}")
        if self.error is not None:
            raise self.error
        return RunResult(raw_result={qid: {} for qid in qids})

    @override
    def post_run_parameters(self, qid: str) -> Mapping[str, RunParameterModel] | None:
        return self.changed.get(qid)

    @override
    def extract_raw_data(
        self, backend: Any, qids: list[str], run_result: RunResult
    ) -> dict[str, list[Any]] | None:
        self.events.append(f"extract_raw_data:{','.join(qids)}")
        return self.raw_data


class RunnerTask:
    """A task with a runner that records the task hooks a batch calls."""

    persist_calibration_note = True
    is_mux_level = False
    input_spec: ClassVar[dict[str, InputParameterSpec]] = {}
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = {}
    name = "CheckRunner"
    r2_threshold = 0.7
    backend = "fake"

    def __init__(self) -> None:
        self.events: list[str] = []
        self.input_parameters: dict[str, Any] = {}
        self.input_parameters_from_snapshot = False
        self.input_overrides: dict[str, Any] = {}
        self.run_overrides: dict[str, Any] = {}
        self.run_parameters: dict[str, Any] = {
            "shots": RunParameterModel(value=128, value_type="int")
        }
        self.batch_runner = RecordingRunner(self)

    def get_name(self) -> str:
        return self.name

    def get_task_type(self) -> str:
        return "qubit"

    def is_qubit_task(self) -> bool:
        return True

    def is_coupling_task(self) -> bool:
        return False

    def resolve_inputs(self, backend: Any, qid: str) -> None:
        raise AssertionError("batch execution runs no resolve_inputs")

    def validate_run_snapshot(self, parameters: Mapping[str, Any]) -> None:
        pass

    def prepare_run(self, backend: Any, qid: str) -> None:
        raise AssertionError("batch execution runs no prepare_run")

    def resolve_run_parameters(self, backend: Any, qid: str) -> None:
        self.events.append(f"resolve_run_parameters:{qid}")

    def run(self, backend: Any, qid: str) -> RunResult:
        raise AssertionError("batch execution runs no single run")

    def extract_raw_data(self, backend: Any, qid: str, run_result: RunResult) -> list[Any]:
        self.events.append(f"extract_raw_data:{qid}")
        return [{"fallback": qid}]

    def postprocess(self, backend: Any, qid: str, run_result: RunResult) -> PostProcessResult:
        self.events.append(f"postprocess:{qid}")
        return PostProcessResult(
            output_parameters={"f": OutputParameterModel(value=5.0)}, quality_metrics={"r2": 0.99}
        )


class TaskWithoutRunner(RunnerTask):
    """A task that provides no ``BatchRunner``, so it supports only single runs."""

    def __init__(self) -> None:
        super().__init__()
        self.batch_runner = None


@pytest.fixture
def state_manager() -> MagicMock:
    manager = MagicMock()
    manager.get_task.return_value = QubitTaskModel(
        name="CheckRunner", qid="0", task_id="task-001", status=TaskStatusModel.RUNNING
    )
    return manager


@pytest.fixture
def data_saver() -> MagicMock:
    saver = MagicMock()
    saver.save_figures.return_value = ([], [])
    saver.save_raw_data.side_effect = lambda raw, _name, _type, qid, **_kw: [f"/{qid}.nc"]
    return saver


def _executor(
    state_manager: MagicMock, data_saver: MagicMock, snapshot_loader: Any = None
) -> TaskExecutor:
    result_processor = MagicMock()
    result_processor.attach_metadata.return_value = {}
    return TaskExecutor(
        state_manager=state_manager,
        calib_dir="/tmp/calib",
        execution_id="exec-001",
        task_manager_id="tm-001",
        result_processor=result_processor,
        data_saver=data_saver,
        snapshot_loader=snapshot_loader,
    )


def _record_puts(state_manager: MagicMock, events: list[str]) -> None:
    state_manager.put_input_parameters.side_effect = lambda _name, params, _type, qid: (
        events.append(f"put_inputs:{qid}:{params['readout_amplitude'].value}")
    )
    state_manager.put_run_parameters.side_effect = lambda _name, params, _type, qid: events.append(
        f"put_run:{qid}:{params['shots']['value']}"
    )


def test_the_executor_drives_every_runner_hook_in_order(
    state_manager: MagicMock, data_saver: MagicMock
) -> None:
    task = RunnerTask()
    task.batch_runner.raw_data = {"0": [{"raw": 0}], "4": [{"raw": 4}], "8": []}
    _record_puts(state_manager, task.events)

    _, results = _executor(state_manager, data_saver).execute_batch(
        task,
        _Session(),  # ty: ignore[invalid-argument-type]
        ["0", "4", "8"],
    )

    assert task.events == [
        "resolve_inputs:0",
        "put_inputs:0:0.0",
        "resolve_run_parameters:0",
        "put_run:0:128",
        "record_run_parameters:0",
        "resolve_inputs:4",
        "put_inputs:4:0.04",
        "resolve_run_parameters:4",
        "put_run:4:128",
        "record_run_parameters:4",
        # qid 8 has no resolved inputs, so none are recorded for it.
        "resolve_inputs:8",
        "resolve_run_parameters:8",
        "put_run:8:128",
        "record_run_parameters:8",
        "prepare_mux_participants",
        "run:0,4,8",
        "extract_raw_data:0,4,8",
        "postprocess:0",
        "postprocess:4",
        "postprocess:8",
    ]
    assert all(result.success for result in results.values())
    assert {qid: result.r2 for qid, result in results.items()} == {
        "0": {"0": 0.99},
        "4": {"4": 0.99},
        "8": {"8": 0.99},
    }
    # Only the qids the runner extracted raw data for save any.
    assert [call.args[3] for call in data_saver.save_raw_data.call_args_list] == ["0", "4"]


def test_each_qid_records_the_run_parameters_its_own_snapshot_replays(
    state_manager: MagicMock, data_saver: MagicMock
) -> None:
    snapshot_loader = MagicMock()
    snapshot_loader.requires_snapshot.return_value = True
    replayed = {"0": {"shots": {"value": 64, "value_type": "int"}}, "4": {}}
    snapshot_loader.get_snapshot.side_effect = lambda _name, qid, *_rest: ({}, replayed[qid])
    task = RunnerTask()

    _executor(state_manager, data_saver, snapshot_loader).execute_batch(
        task,
        _Session(),  # ty: ignore[invalid-argument-type]
        ["0", "4"],
    )

    # qid 4's snapshot holds no run parameters, so it keeps the task's own, not qid 0's.
    assert task.batch_runner.shots == {"0": 64, "4": 128}


def test_mux_participants_go_to_the_runner_with_each_representative_first() -> None:
    task = RunnerTask()

    TaskExecutor._prepare_batch_mux_participants(task.batch_runner, {"0": ["1", "2"], "4": []})
    assert task.batch_runner.participants == {"0": ["0", "1", "2"], "4": ["4"]}

    TaskExecutor._prepare_batch_mux_participants(task.batch_runner, None)
    assert task.batch_runner.participants == {}
    assert "legacy:prepare_batch_mux_participants" not in task.events


def test_run_parameters_the_runner_changed_are_recorded_again_after_the_run(
    state_manager: MagicMock, data_saver: MagicMock
) -> None:
    task = RunnerTask()
    task.batch_runner.changed = {"4": {"shots": RunParameterModel(value=4096, value_type="int")}}
    _record_puts(state_manager, task.events)

    _executor(state_manager, data_saver).execute_batch(
        task,
        _Session(),  # ty: ignore[invalid-argument-type]
        ["0", "4"],
    )

    run_and_after = task.events[task.events.index("run:0,4") :]
    assert [event for event in run_and_after if event.startswith("put_run")] == ["put_run:4:4096"]


def test_run_parameters_the_runner_changed_are_recorded_when_its_run_fails(
    state_manager: MagicMock, data_saver: MagicMock
) -> None:
    task = RunnerTask()
    task.batch_runner.changed = {"0": {"shots": RunParameterModel(value=4096, value_type="int")}}
    task.batch_runner.error = RuntimeError("instrument timeout")
    _record_puts(state_manager, task.events)

    with pytest.raises(TaskExecutionError) as raised:
        _executor(state_manager, data_saver).execute_batch(
            task,
            _Session(),  # ty: ignore[invalid-argument-type]
            ["0", "4"],
        )

    assert str(raised.value.__cause__) == "instrument timeout"
    assert task.events[-1] == "put_run:0:4096"


def test_a_runner_without_raw_data_falls_back_to_the_tasks_extraction() -> None:
    task = RunnerTask()
    run_result = RunResult(raw_result={})

    extracted = extract_batch_raw_data(task, task.batch_runner, MagicMock(), ["0", "4"], run_result)

    assert extracted == {"0": [{"fallback": "0"}], "4": [{"fallback": "4"}]}
    assert task.events == ["extract_raw_data:0,4", "extract_raw_data:0", "extract_raw_data:4"]


def test_runner_raw_data_is_limited_to_the_requested_qids() -> None:
    task = RunnerTask()
    task.batch_runner.raw_data = {"0": [{"raw": 0}], "9": [{"raw": 9}]}

    extracted = extract_batch_raw_data(
        task, task.batch_runner, MagicMock(), ["0", "4"], RunResult(raw_result={})
    )

    assert extracted == {"0": [{"raw": 0}], "4": []}
    assert "extract_raw_data:0" not in task.events


@pytest.mark.parametrize(
    "value",
    [None, MagicMock(), object()],
    ids=["none", "mock", "not-a-runner"],
)
def test_a_batch_fails_before_any_hardware_work_without_a_batch_runner(
    state_manager: MagicMock, data_saver: MagicMock, value: object
) -> None:
    task: Any = TaskWithoutRunner()
    task.batch_runner = value

    with pytest.raises(TaskExecutionError) as raised:
        _executor(state_manager, data_saver).execute_batch(
            task,
            _Session(),  # ty: ignore[invalid-argument-type]
            ["0", "4"],
        )

    assert isinstance(raised.value.__cause__, NotImplementedError)
    assert "does not support batch execution" in str(raised.value.__cause__)
    assert task.events == []
    failed = state_manager.update_task_status_to_failed.call_args_list
    assert sorted(call.args[3] for call in failed) == ["0", "4"]


class PostprocessingRunner(RecordingRunner):
    """Postprocesses qid ``0`` itself and leaves every other qid to the task."""

    @override
    def postprocess(
        self, backend: Any, qid: str, run_result: RunResult
    ) -> PostProcessResult | None:
        self.events.append(f"runner.postprocess:{qid}")
        if qid != "0":
            return None
        return PostProcessResult(output_parameters={}, validation_error="unwrapped by runner")


def test_a_runner_postprocess_replaces_the_tasks_and_none_falls_back_to_it(
    state_manager: MagicMock, data_saver: MagicMock
) -> None:
    task = RunnerTask()
    task.batch_runner = PostprocessingRunner(task)

    _, results = _executor(state_manager, data_saver).execute_batch(
        task,
        _Session(),  # ty: ignore[invalid-argument-type]
        ["0", "4"],
    )

    assert [event for event in task.events if "postprocess" in event] == [
        "runner.postprocess:0",
        "runner.postprocess:4",
        "postprocess:4",
    ]
    assert not results["0"].success
    assert "unwrapped by runner" in results["0"].message
    assert results["4"].success


def test_a_single_run_never_calls_the_runner_postprocess(
    state_manager: MagicMock, data_saver: MagicMock
) -> None:
    class SingleRunTask(RunnerTask):
        @override
        def resolve_inputs(self, backend: Any, qid: str) -> None:
            pass

        @override
        def prepare_run(self, backend: Any, qid: str) -> None:
            pass

        @override
        def run(self, backend: Any, qid: str) -> RunResult:
            return RunResult(raw_result={qid: {}})

    task = SingleRunTask()
    task.batch_runner = PostprocessingRunner(task)

    _, result = _executor(state_manager, data_saver).execute(
        task,
        _Session(),  # ty: ignore[invalid-argument-type]
        "0",
    )

    assert result.success
    assert [event for event in task.events if "postprocess" in event] == ["postprocess:0"]
