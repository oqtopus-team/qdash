"""Characterize the task lifecycle contract ``TaskRunner`` keeps today.

These tests pin the observable order and outcomes of single and batch execution so a
lifecycle refactor (issue #2576) can be checked against them. They run the real
``TaskRunner``, ``TaskState``, ``ExecutionRecord``, ``TaskResultProcessor`` and
``ResultSaver``, replacing only storage (calibration database, history, figures and raw
data) with in-memory fakes.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, cast
from unittest.mock import MagicMock

import plotly.graph_objects as go
import pytest
from pydantic import ValidationError
from typing_extensions import override

from qdash.common.plugins import clear_event_bus, get_event_bus
from qdash.datamodel.task import TaskStatusModel
from qdash.plugin_sdk import (
    BackendCapability,
    BaseBackend,
    BatchRunner,
    BeforeEvent,
    BeforeTaskEvent,
    BeforeTaskRunHook,
    InputParameterModel,
    InputParameterSpec,
    OutputParameterModel,
    OutputParameterSpec,
    PluginEvent,
    PostProcessResult,
    RunParameterModel,
    RunResult,
    TaskCompletedEvent,
    TaskWarning,
)
from qdash.repository.calibration_state import CalibrationWriteResult
from qdash.repository.inmemory import InMemoryExecutionRepository
from qdash.workflow.execution.record.record import ExecutionRecord
from qdash.workflow.execution.task.errors import aborts_batch_retry
from qdash.workflow.execution.task.inputs.parameter_resolver import TaskParameterResolver
from qdash.workflow.execution.task.results.result_processor import TaskResultProcessor
from qdash.workflow.execution.task.results.result_saver import ResultSaver
from qdash.workflow.execution.task.runner import TaskRunner
from qdash.workflow.execution.task.state import TaskState
from qdash.workflow.execution.task.types import (
    PostprocessValidationError,
    TaskExecutionError,
    TaskPersistenceError,
)
from tests.qdash.workflow.execution.task.batch_fakes import MethodBatchRunner

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from qdash.repository.calibration_state import CalibrationTarget, CalibrationWriteOptions

TASK = "CheckQubitFrequency"
PARAM = "qubit_frequency"
EXECUTION_ID = "exec-lifecycle"


class PyMongoError(Exception):
    """Stands in for ``pymongo.errors.PyMongoError``, which the engine matches by name."""


class _CalibrationDb:
    """The calibration state store; a qid in ``fail_for`` raises a database error."""

    def __init__(self) -> None:
        self.data: dict[str, dict[str, Any]] = {}
        self.fail_for: set[str] = set()

    def apply_parameters(
        self,
        target: CalibrationTarget,
        parameters: Mapping[str, Any],
        _options: CalibrationWriteOptions,
    ) -> CalibrationWriteResult:
        if target.qid in self.fail_for:
            raise PyMongoError(f"database unavailable for qid {target.qid}")
        stored = self.data.setdefault(target.qid, {})
        previous = {name: stored[name] for name in parameters if name in stored}
        stored.update(parameters)
        return CalibrationWriteResult(
            applied=True, created=False, previous_values=previous, updated_values=dict(parameters)
        )

    def read_parameters(
        self, target: CalibrationTarget, names: Sequence[str] | None = None
    ) -> dict[str, Any] | None:
        stored = self.data.get(target.qid, {})
        return {name: item for name, item in stored.items() if names is None or name in names}


class _DataSaver:
    def save_figures(
        self, figures: list[Any], task_name: str, task_type: str, qid: str, **_kwargs: Any
    ) -> tuple[list[str], list[str]]:
        return [f"fig/{qid}.png"], [f"fig/{qid}.json"]

    def save_raw_data(
        self, raw_data: list[Any], task_name: str, task_type: str, qid: str, **_kwargs: Any
    ) -> list[str]:
        return [f"raw/{qid}.nc"]


@dataclass(frozen=True)
class _RecordingRunHook(BeforeTaskRunHook):
    events: list[str] = field(default_factory=list, compare=False)

    @override
    def before_task_run(self, task_name: str, qid: str) -> None:
        self.events.append(f"BeforeTaskRunHook:{qid}")


class _Backend(BaseBackend):
    """A connected backend with a recording before-run check and no live calibration reads."""

    name = "lifecycle"

    def __init__(self, events: list[str]) -> None:
        self._hook = _RecordingRunHook(events=events)

    @override
    def connect(self) -> None:
        pass

    @override
    def disconnect(self) -> None:
        pass

    @property
    def is_connected(self) -> bool:
        return True

    @override
    def version(self) -> str:
        return "0"

    def get_instance(self) -> object:
        return object()

    @override
    def get_capabilities(self) -> tuple[BackendCapability, ...]:
        return (self._hook,)

    @override
    def get_qubit_calibration_data(self, qid: str) -> dict[str, Any]:
        raise AssertionError(f"live calibration read for qid {qid}")


class _Task:
    """A qubit task that logs each lifecycle call in ``events``."""

    backend = "lifecycle"
    is_mux_level = False
    r2_threshold = 0.7
    input_spec: ClassVar[dict[str, InputParameterSpec]] = {}
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = {}

    @property
    def batch_runner(self) -> BatchRunner | None:
        return MethodBatchRunner(self)

    def __init__(
        self,
        events: list[str],
        results: Mapping[str, PostProcessResult] | None = None,
        r2: dict[str, float] | None = None,
    ) -> None:
        self.events = events
        self.input_parameters: dict[str, Any] = {}
        self.input_parameters_from_snapshot = False
        self.input_overrides: dict[str, Any] = {}
        self.run_overrides: dict[str, Any] = {}
        self.run_parameters: dict[str, Any] = {}
        self.results: dict[str, PostProcessResult] = dict(results or {})
        self.r2 = r2
        self.run_inputs: dict[str, object] = {}

    def get_name(self) -> str:
        return TASK

    def get_task_type(self) -> str:
        return "qubit"

    def is_qubit_task(self) -> bool:
        return True

    def is_coupling_task(self) -> bool:
        return False

    def resolve_inputs(self, backend: Any, qid: str) -> None:
        self.events.append("resolve_inputs")

    def validate_run_snapshot(self, parameters: Mapping[str, Any]) -> None:
        return None

    def resolve_run_parameters(self, backend: Any, qid: str) -> None:
        self.events.append("resolve_run_parameters")

    def prepare_run(self, backend: Any, qid: str) -> None:
        self.events.append("prepare_run")

    def run(self, backend: Any, qid: str) -> RunResult:
        self.events.append("run")
        self.run_inputs = {name: model.value for name, model in self.input_parameters.items()}
        return RunResult(raw_result={})

    def run_batch(self, backend: Any, qids: list[str]) -> RunResult:
        self.events.append(f"run_batch:{','.join(qids)}")
        return RunResult(raw_result={})

    def extract_raw_data(self, backend: Any, qid: str, run_result: RunResult) -> list[Any]:
        self.events.append("extract_raw_data")
        return [[1.0, 2.0]]

    def batch_raw_data(
        self, backend: Any, qids: list[str], run_result: RunResult
    ) -> dict[str, list[Any]]:
        self.events.append(f"batch_raw_data:{','.join(qids)}")
        return {qid: [[1.0, 2.0]] for qid in qids}

    def postprocess(self, backend: Any, qid: str, run_result: RunResult) -> PostProcessResult:
        self.events.append(f"postprocess:{qid}")
        return _reporting_r2(self.results.get(qid, _result()), self.r2, qid)


class _InputTask(_Task):
    """A task with two database inputs; its resolve_inputs finds only ``readout_amplitude``."""

    input_spec: ClassVar[dict[str, InputParameterSpec]] = {
        PARAM: InputParameterSpec.required_database(unit="GHz"),
        "readout_amplitude": InputParameterSpec.required_database(),
    }

    def __init__(self, events: list[str], *, resolve_inputs_raises: bool) -> None:
        super().__init__(events, r2={"0": 0.99})
        self.input_parameters = {
            PARAM: InputParameterModel(value=None, unit="GHz"),
            "readout_amplitude": InputParameterModel(value=None),
        }
        self.resolve_inputs_raises = resolve_inputs_raises

    @override
    def resolve_inputs(self, backend: Any, qid: str) -> None:
        self.events.append("resolve_inputs")
        # Keep what the database had before reporting what it lacks, as QDash tasks do.
        self.input_parameters["readout_amplitude"].value = 0.05
        if self.resolve_inputs_raises:
            raise ValueError(f"{PARAM} is missing from the database")


class _SnapshotTask(_InputTask):
    """Reads the database only when its inputs did not come from a snapshot."""

    @override
    def resolve_inputs(self, backend: Any, qid: str) -> None:
        self.events.append(f"resolve_inputs:from_snapshot={self.input_parameters_from_snapshot}")
        if not self.input_parameters_from_snapshot:
            backend.get_qubit_calibration_data(qid)

    @override
    def run(self, backend: Any, qid: str) -> RunResult:
        self.events.append(f"run:from_snapshot={self.input_parameters_from_snapshot}")
        self.run_inputs = {name: model.value for name, model in self.input_parameters.items()}
        self.run_inputs["shots"] = self.run_parameters["shots"].value
        return RunResult(raw_result={})


def _reporting_r2(
    result: PostProcessResult, r2: dict[str, float] | None, qid: str
) -> PostProcessResult:
    """``result`` with ``r2[qid]`` as its ``"r2"`` quality metric, when ``r2`` has one."""
    if r2 is None or qid not in r2:
        return result
    return result.model_copy(update={"quality_metrics": {**result.quality_metrics, "r2": r2[qid]}})


def _result(value: float = 5.3, **kwargs: Any) -> PostProcessResult:
    return PostProcessResult(
        output_parameters={PARAM: OutputParameterModel(value=value, unit="GHz")},
        figures=[go.Figure()],
        **kwargs,
    )


class _Run:
    """A TaskRunner over real state, with in-memory storage, for one execution."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        qids: list[str],
        *,
        snapshot_loader: Any = None,
    ) -> None:
        self.events: list[str] = []
        self.db = _CalibrationDb()
        monkeypatch.setattr(
            "qdash.repository.calibration_state.MongoCalibrationStateStore", lambda: self.db
        )
        self.backend = _Backend(self.events)
        self.state = TaskState(qids=qids)
        self.record = ExecutionRecord.create(
            username="alice",
            execution_id=EXECUTION_ID,
            calib_data_path="/tmp/calib",
            chip_id="chip-1",
            project_id="project-1",
            repository=InMemoryExecutionRepository(),
        )
        # Each qid that reached the result saver: saved (True) or only noted as rejected.
        self.saves: list[tuple[str, bool]] = []
        original_save = ResultSaver.save
        original_note = ResultSaver.record_rejected_note
        events = self.events
        saves = self.saves

        def recording_save(
            saver: ResultSaver, task: Any, record: Any, qid: str, backend: Any, **kwargs: Any
        ) -> None:
            events.append("ResultSaver.save")
            saves.append((qid, True))
            original_save(saver, task, record, qid, backend, **kwargs)

        def recording_note(
            saver: ResultSaver, task: Any, record: Any, qid: str, backend: Any
        ) -> None:
            events.append("ResultSaver.record_rejected_note")
            saves.append((qid, False))
            original_note(saver, task, record, qid, backend)

        monkeypatch.setattr(ResultSaver, "save", recording_save)
        monkeypatch.setattr(ResultSaver, "record_rejected_note", recording_note)
        self.runner = TaskRunner(
            state=self.state,
            calib_dir="/tmp/calib",
            execution_id=EXECUTION_ID,
            task_manager_id="tm-1",
            result_processor=TaskResultProcessor(),
            history_recorder=MagicMock(),
            data_saver=cast("Any", _DataSaver()),
            snapshot_loader=snapshot_loader,
        )

    def execute(self, task: _Task, qid: str = "0") -> None:
        self.runner.execute(cast("Any", task), self.backend, qid, execution_record=self.record)

    def execute_batch(self, task: _Task, qids: list[str]) -> dict[str, Any]:
        _, results = self.runner.execute_batch(
            cast("Any", task), self.backend, qids, execution_record=self.record
        )
        return results

    def task(self, qid: str) -> Any:
        return self.state.get_task(TASK, "qubit", qid)


@pytest.fixture(autouse=True)
def _isolated_event_bus() -> Iterator[None]:
    clear_event_bus()
    yield
    clear_event_bus()


def _record_plugin_events(events: list[str]) -> None:
    def before(event: BeforeEvent) -> None:
        if isinstance(event, BeforeTaskEvent):
            events.append(f"BeforeTaskEvent:{event.qid}")

    def after(event: PluginEvent) -> None:
        if isinstance(event, TaskCompletedEvent):
            events.append(f"TaskCompletedEvent:{event.qid}")

    get_event_bus().register_before_hook("lifecycle-before", before)
    get_event_bus().register_hook("lifecycle-after", after, events=("task.completed",))


def _record_input_steps(monkeypatch: pytest.MonkeyPatch, events: list[str]) -> None:
    apply_input_overrides = TaskParameterResolver.apply_input_overrides
    validate = TaskParameterResolver.validate_effective_inputs

    def recording_overrides(resolver: TaskParameterResolver, task: Any, *args: Any) -> None:
        events.append("input_overrides")
        apply_input_overrides(resolver, task, *args)

    def recording_validate(task: Any) -> None:
        events.append("validate_effective_inputs")
        validate(task)

    monkeypatch.setattr(TaskParameterResolver, "apply_input_overrides", recording_overrides)
    monkeypatch.setattr(
        TaskParameterResolver, "validate_effective_inputs", staticmethod(recording_validate)
    )


def test_single_execution_runs_every_hook_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    run = _Run(monkeypatch, ["0"])
    _record_plugin_events(run.events)
    _record_input_steps(monkeypatch, run.events)

    run.execute(_Task(run.events, r2={"0": 0.99}))

    assert run.events == [
        "BeforeTaskEvent:0",
        "resolve_inputs",
        "input_overrides",
        "validate_effective_inputs",
        "resolve_run_parameters",
        "prepare_run",
        "BeforeTaskRunHook:0",
        "run",
        "extract_raw_data",
        "postprocess:0",
        "ResultSaver.save",
        "TaskCompletedEvent:0",
    ]
    assert run.task("0").status == TaskStatusModel.COMPLETED
    assert run.db.data["0"][PARAM].value == 5.3


@pytest.mark.parametrize("resolve_inputs_raises", [False, True], ids=["partial", "raises"])
def test_input_overrides_supply_inputs_resolve_inputs_did_not_resolve(
    monkeypatch: pytest.MonkeyPatch, resolve_inputs_raises: bool
) -> None:
    run = _Run(monkeypatch, ["0"])
    task = _InputTask(run.events, resolve_inputs_raises=resolve_inputs_raises)
    task.input_overrides = {PARAM: 5.2}

    run.execute(task)

    # A resolve_inputs that reports a missing input (ValueError) is logged, not fatal: the
    # values it kept and the explicit override together make the effective inputs.
    assert task.run_inputs == {PARAM: 5.2, "readout_amplitude": 0.05}
    recorded = run.task("0").input_parameters
    assert recorded[PARAM].value == 5.2
    assert recorded["readout_amplitude"].value == 0.05
    assert run.task("0").status == TaskStatusModel.COMPLETED


@pytest.mark.parametrize("resolve_inputs_raises", [False, True], ids=["partial", "raises"])
def test_an_unresolved_input_without_an_override_fails_before_any_hardware_work(
    monkeypatch: pytest.MonkeyPatch, resolve_inputs_raises: bool
) -> None:
    run = _Run(monkeypatch, ["0"])
    task = _InputTask(run.events, resolve_inputs_raises=resolve_inputs_raises)

    with pytest.raises(ValueError, match=f"Input parameter '{PARAM}' was not resolved"):
        run.execute(task)

    assert run.events == ["resolve_inputs"]
    assert run.task("0").status == TaskStatusModel.FAILED
    assert run.saves == []


class _UnavailableDatabaseTask(_InputTask):
    """Its resolve_inputs cannot reach the calibration database at all."""

    @override
    def resolve_inputs(self, backend: Any, qid: str) -> None:
        self.events.append("resolve_inputs")
        raise RuntimeError("calibration database unavailable")


def test_an_operational_resolve_inputs_error_fails_the_task_even_with_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _Run(monkeypatch, ["0"])
    task = _UnavailableDatabaseTask(run.events, resolve_inputs_raises=False)
    task.input_overrides = {PARAM: 5.2, "readout_amplitude": 0.05}

    # Only a missing-input ValueError is left to the overrides; an outage is not hidden.
    with pytest.raises(TaskExecutionError, match="calibration database unavailable"):
        run.execute(task)

    assert run.events == ["resolve_inputs"]
    assert run.task("0").status == TaskStatusModel.FAILED
    assert run.saves == []


class _RejectingPreprocessTask(_InputTask):
    """Resolves its inputs (or not), then fails resolve_inputs with ``error``."""

    def __init__(self, events: list[str], error: Exception, *, resolve: bool) -> None:
        super().__init__(events, resolve_inputs_raises=False)
        self.error = error
        self.resolve = resolve

    @override
    def resolve_inputs(self, backend: Any, qid: str) -> None:
        self.events.append("resolve_inputs")
        if self.resolve:
            self.input_parameters[PARAM].value = 5.1
            self.input_parameters["readout_amplitude"].value = 0.05
        raise self.error


class _NoInputRejectingTask(_Task):
    """Declares no inputs; its resolve_inputs rejects the device configuration."""

    @override
    def resolve_inputs(self, backend: Any, qid: str) -> None:
        self.events.append("resolve_inputs")
        raise ValueError("invalid device configuration")


def _validation_error() -> ValidationError:
    try:
        InputParameterModel(value=math.nan)
    except ValidationError as error:
        return error
    raise AssertionError("ParameterModel accepted NaN")


@pytest.mark.parametrize("resolve", [True, False], ids=["resolved", "unresolved"])
def test_a_validation_error_in_resolve_inputs_fails_the_task_before_it_runs(
    monkeypatch: pytest.MonkeyPatch, resolve: bool
) -> None:
    run = _Run(monkeypatch, ["0"])
    task = _RejectingPreprocessTask(run.events, _validation_error(), resolve=resolve)
    # Even overrides that would supply every input do not hide a ValidationError.
    task.input_overrides = {PARAM: 5.2, "readout_amplitude": 0.05}

    with pytest.raises(ValidationError):
        run.execute(task)

    assert run.events == ["resolve_inputs"]
    assert run.task("0").status == TaskStatusModel.FAILED
    assert run.saves == []


def test_a_value_error_with_every_input_resolved_fails_the_task_before_it_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _Run(monkeypatch, ["0"])
    task = _RejectingPreprocessTask(
        run.events, ValueError("invalid device configuration"), resolve=True
    )

    with pytest.raises(ValueError, match="invalid device configuration"):
        run.execute(task)

    assert run.events == ["resolve_inputs"]
    assert run.task("0").status == TaskStatusModel.FAILED
    assert run.saves == []


def test_a_value_error_from_a_task_without_inputs_fails_it_before_it_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _Run(monkeypatch, ["0"])
    task = _NoInputRejectingTask(run.events, r2={"0": 0.99})

    with pytest.raises(ValueError, match="invalid device configuration"):
        run.execute(task)

    assert run.events == ["resolve_inputs"]
    assert run.task("0").status == TaskStatusModel.FAILED
    assert run.saves == []


def test_snapshot_reexecution_keeps_snapshot_inputs_without_live_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot_loader = MagicMock()
    snapshot_loader.requires_snapshot.return_value = True
    snapshot_loader.get_snapshot.return_value = (
        {PARAM: {"value": 5.1, "unit": "GHz"}, "readout_amplitude": {"value": 0.04}},
        {"shots": {"value": 512, "value_type": "int"}},
    )
    run = _Run(monkeypatch, ["0"], snapshot_loader=snapshot_loader)
    task = _SnapshotTask(run.events, resolve_inputs_raises=False)
    task.run_parameters = {"shots": RunParameterModel(value=1024, value_type="int")}

    run.execute(task)

    # The snapshot is applied before resolve_inputs, which therefore never reads the
    # database (the backend raises on a live read), and the flag holds through the run.
    assert "resolve_inputs:from_snapshot=True" in run.events
    assert "run:from_snapshot=True" in run.events
    assert task.input_parameters_from_snapshot is True
    assert task.run_inputs == {PARAM: 5.1, "readout_amplitude": 0.04, "shots": 512}
    recorded = run.task("0")
    assert recorded.input_parameters[PARAM].value == 5.1
    assert recorded.run_parameters["shots"]["value"] == 512
    assert recorded.status == TaskStatusModel.COMPLETED


def test_a_rejected_result_keeps_its_figures_and_warnings_but_publishes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _Run(monkeypatch, ["0"])
    warning = TaskWarning(code="weak_peak", message="the peak is barely above the noise")
    rejected = _result(value=6.5, validation_error="fit diverged", warnings=[warning])
    task = _Task(run.events, results={"0": rejected}, r2={"0": 0.99})

    with pytest.raises(PostprocessValidationError, match="fit diverged"):
        run.execute(task)

    recorded = run.task("0")
    assert recorded.status == TaskStatusModel.FAILED
    assert recorded.figure_path == ["fig/0.png"]
    assert recorded.json_figure_path == ["fig/0.json"]
    assert recorded.raw_data_path == ["raw/0.nc"]
    assert recorded.warnings == [warning]
    assert recorded.output_parameters == {}
    assert PARAM not in run.state.calib_data.qubit.get("0", {})
    assert run.db.data == {}
    # The rejected result is never saved; it only records its calibration note.
    assert run.saves == [("0", False)]


def test_a_batch_validation_failure_fails_only_its_own_qid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _Run(monkeypatch, ["0", "1", "2"])
    task = _Task(
        run.events,
        results={"1": _result(validation_error="fit diverged")},
        r2={"0": 0.99, "1": 0.99, "2": 0.99},
    )

    results = run.execute_batch(task, ["0", "1", "2"])

    assert {qid: result.success for qid, result in results.items()} == {
        "0": True,
        "1": False,
        "2": True,
    }
    assert [run.task(qid).status for qid in ("0", "1", "2")] == [
        TaskStatusModel.COMPLETED,
        TaskStatusModel.FAILED,
        TaskStatusModel.COMPLETED,
    ]
    assert sorted(run.db.data) == ["0", "2"]
    assert [event for event in run.events if event.startswith("run_batch")] == ["run_batch:0,1,2"]


def test_a_batch_persistence_failure_stops_retries_after_saving_the_siblings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _Run(monkeypatch, ["0", "1", "2"])
    run.db.fail_for = {"1"}
    task = _Task(run.events, r2={"0": 0.99, "1": 0.99, "2": 0.99})

    with pytest.raises(TaskPersistenceError) as caught:
        run.execute_batch(task, ["0", "1", "2"])

    # The hardware already measured every qid, so the batch must not be measured again.
    assert caught.value.abort_batch_retry is True
    assert aborts_batch_retry(caught.value)
    assert [event for event in run.events if event.startswith("run_batch")] == ["run_batch:0,1,2"]
    # The siblings after the failing qid are still postprocessed and saved.
    assert [run.task(qid).status for qid in ("0", "1", "2")] == [
        TaskStatusModel.COMPLETED,
        TaskStatusModel.FAILED,
        TaskStatusModel.COMPLETED,
    ]
    assert sorted(run.db.data) == ["0", "2"]
    assert run.task("1").output_parameters == {}
    assert PARAM not in run.state.calib_data.qubit.get("1", {})


def test_a_batch_checks_every_qid_before_its_single_measurement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _Run(monkeypatch, ["0", "1"])
    _record_plugin_events(run.events)
    task = _Task(run.events, r2={"0": 0.99, "1": 0.99})

    run.execute_batch(task, ["0", "1"])

    assert run.events == [
        "BeforeTaskEvent:0",
        "BeforeTaskEvent:1",
        "resolve_run_parameters",
        "resolve_run_parameters",
        "BeforeTaskRunHook:0",
        "BeforeTaskRunHook:1",
        "run_batch:0,1",
        "batch_raw_data:0,1",
        "postprocess:0",
        "ResultSaver.save",
        "TaskCompletedEvent:0",
        "postprocess:1",
        "ResultSaver.save",
        "TaskCompletedEvent:1",
    ]


def test_execution_without_a_record_skips_the_backend_save(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _Run(monkeypatch, ["0"])

    run.runner.execute(cast("Any", _Task(run.events, r2={"0": 0.99})), run.backend, "0")

    assert run.saves == []
    assert run.db.data == {}
    assert run.task("0").status == TaskStatusModel.COMPLETED
