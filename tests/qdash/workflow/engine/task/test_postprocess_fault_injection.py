"""Fault injection: no unvalidated calibration output survives a failed task.

These tests run the real ``TaskRunner``, ``TaskState``, ``ExecutionRecord``,
``TaskHistoryRecorder`` with ``ProvenanceRecorder``, and the pre-push params sync,
replacing only storage (figures, raw data, calibration database, history,
provenance, params files) with recording fakes so a failure can be injected at
each step of postprocessing.
"""

from __future__ import annotations

import asyncio
import logging
import math
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar, cast

import plotly.graph_objects as go
import pytest
from typing_extensions import override

from qdash.common.mux_mapping import MuxMapping
from qdash.common.plugins import clear_event_bus
from qdash.datamodel.task import (
    BaseTaskResultModel,
    CalibDataModel,
    NativeExportRecord,
    NativeExportStatus,
    TaskStatusModel,
)
from qdash.plugin_sdk import (
    BatchRunner,
    CalibrationNoteCapability,
    InputParameterModel,
    InputParameterSpec,
    OutputParameterModel,
    OutputParameterSpec,
    ParameterExportCapability,
    ParameterModel,
    PostProcessResult,
    RunResult,
    TaskWarning,
)
from qdash.repository.backend_apply_lease import LeaseHolder, hold_backend_resources
from qdash.repository.calibration_state import (
    CalibrationState,
    CalibrationWriteResult,
    TargetRevision,
)
from qdash.repository.filesystem import FIGURE_SAVE_FAILED
from qdash.repository.inmemory import InMemoryExecutionRepository
from qdash.workflow.engine.execution.record import ExecutionRecord
from qdash.workflow.engine.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.engine.task.results.provenance_recorder import ProvenanceRecorder
from qdash.workflow.engine.task.results.result_processor import TaskResultProcessor
from qdash.workflow.engine.task.results.result_saver import (
    BACKEND_PARAMS_EXPORT_FAILED,
    ResultSaver,
)
from qdash.workflow.engine.task.runner import TaskRunner
from qdash.workflow.engine.task.state import TaskState
from qdash.workflow.engine.task.types import TaskExecutionError, TaskExecutionResult
from qdash.workflow.service._internal.runtime.publication import (
    PublicationContext,
    sync_backend_params_before_push,
)
from qdash.workflow.service.github import GitHubPushConfig
from tests.qdash.workflow.engine.task.batch_fakes import MethodBatchRunner

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence
    from datetime import datetime

    from qdash.repository.calibration_state import CalibrationTarget, CalibrationWriteOptions

TASK = "CheckQubitFrequency"
PARAM = "qubit_frequency"
EXECUTION_ID = "exec-new"
PRIOR = ParameterModel(
    parameter_name=PARAM, value=4.9, unit="GHz", execution_id="exec-old", task_id="task-old"
)


class _RecordingHistoryRepo:
    """Task result history that keeps a deep copy of every saved state."""

    def __init__(self) -> None:
        self.saved: list[BaseTaskResultModel] = []
        self.native_exports: list[NativeExportStatus] = []

    def save(self, task: BaseTaskResultModel, execution_model: object) -> None:
        self.saved.append(task.model_copy(deep=True))

    def set_source_task_id(self, *, project_id: str | None, task_id: str, source_task_id: str):
        return None

    def update_progress(
        self, *, project_id: str | None, task_ids: Sequence[str], progress: object
    ) -> None:
        return None

    def update_raw_data_path(self, **_kwargs: Any) -> None:
        return None

    def update_native_export(
        self,
        *,
        project_id: str | None,
        task_id: str,
        native_export: NativeExportRecord,
        expected: NativeExportRecord | None = None,
        unclaimed_at: datetime | None = None,
    ) -> bool:
        self.native_exports.append(native_export.status)
        return True

    def find_native_export(
        self, *, project_id: str | None, task_id: str
    ) -> tuple[bool, NativeExportRecord | None]:
        return any(task.task_id == task_id for task in self.saved), None

    def insert_task_result_if_absent(
        self, task: BaseTaskResultModel, execution_model: object
    ) -> bool:
        self.save(task, execution_model)
        return True

    def mark_native_export_resync_requested(self, **_kwargs: Any) -> bool:
        return False

    def last(self, qid: str) -> BaseTaskResultModel:
        return next(t for t in reversed(self.saved) if cast("Any", t).qid == qid)

    def list_by_execution(self, **_kwargs: Any) -> list[BaseTaskResultModel]:
        """Completed results as MongoDB keeps them: one upserted row per task ID."""
        latest = {task.task_id: task for task in self.saved}
        return [t for t in latest.values() if t.status == TaskStatusModel.COMPLETED]


class _ProvenanceRepos:
    """Parameter versions, relations and activities recorded by ``ProvenanceRecorder``."""

    def __init__(self) -> None:
        self.versions: list[dict[str, Any]] = []
        self.relations: list[dict[str, Any]] = []
        self.activities: list[dict[str, Any]] = []

    def create_version(self, **kwargs: Any) -> SimpleNamespace:
        self.versions.append(kwargs)
        return SimpleNamespace(entity_id=f"{kwargs['parameter_name']}:{kwargs['task_id']}")

    def get_current(self, **_kwargs: Any) -> None:
        return None

    def get_by_entity_id(self, _entity_id: str) -> None:
        return None

    def create_relation(self, **kwargs: Any) -> None:
        self.relations.append(kwargs)

    def create_activity(self, **kwargs: Any) -> None:
        self.activities.append(kwargs)

    def relation_types(self) -> set[str]:
        return {str(r["relation_type"]) for r in self.relations}


class _CalibrationDb:
    """Calibration state store whose write can be made to fail."""

    def __init__(self) -> None:
        self.data: dict[str, dict[str, Any]] = {}
        self.fail_for: set[str] = set()

    def apply_parameters(
        self,
        target: CalibrationTarget,
        parameters: Mapping[str, Any],
        options: CalibrationWriteOptions,
    ) -> CalibrationWriteResult:
        del options
        if target.qid in self.fail_for:
            raise RuntimeError(f"database unavailable for qid {target.qid}")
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

    def read_state(self, target: CalibrationTarget) -> CalibrationState:
        return CalibrationState(dict(self.data.get(target.qid, {})), TargetRevision("doc", 1))

    def delete_parameter(
        self, target: CalibrationTarget, name: str, options: CalibrationWriteOptions
    ) -> CalibrationWriteResult:
        raise AssertionError("a workflow never deletes a parameter")


class _Notes:
    """Calibration note capability whose update can be made to fail."""

    def __init__(self) -> None:
        self.updates: list[str | None] = []
        self.error: Exception | None = None

    def update_note(self, *, qid: str | None, **_kwargs: Any) -> None:
        if self.error is not None:
            raise self.error
        self.updates.append(qid)


class _Backend:
    name = "fault-injection"

    def __init__(self, notes: _Notes) -> None:
        self._notes = notes

    def accepts_task(self, _task: object) -> bool:
        return True

    def get_capability(self, capability_type: type) -> object | None:
        return self._notes if capability_type is CalibrationNoteCapability else None


class _FailingExport:
    """A params updater whose export fails for the qids in ``fail_for``."""

    def __init__(self, fail_for: set[str]) -> None:
        self.fail_for = fail_for
        self.exported: dict[str, dict[str, Any]] = {}

    def target_files(self, params: dict[str, Any]) -> set[str]:
        return {f"{name}.yaml" for name in params}

    def update(self, qid: str, params: dict[str, Any]) -> set[str]:
        if qid in self.fail_for:
            raise OSError(f"params repository is read-only for qid {qid}")
        self.exported[qid] = {name: _value(parameter) for name, parameter in params.items()}
        return self.target_files(params)


class _ExportingBackend(_Backend):
    """A backend that also exports accepted outputs to its parameter files."""

    def __init__(self, notes: _Notes, export: _FailingExport) -> None:
        super().__init__(notes)
        self._parameter_export = SimpleNamespace(create_params_updater=lambda _chip_id=None: export)

    @override
    def get_capability(self, capability_type: type) -> object | None:
        if capability_type is ParameterExportCapability:
            return self._parameter_export
        return super().get_capability(capability_type)


class _ParamsFiles:
    """Backend params files written by the pre-push sync."""

    def __init__(self) -> None:
        self.synced: dict[str, dict[str, Any]] = {}

    def target_files(self, params: dict[str, Any]) -> set[str]:
        return {f"{name}.yaml" for name in params}

    def update(self, qid: str, params: dict[str, Any]) -> set[str]:
        self.synced[qid] = {name: _value(parameter) for name, parameter in params.items()}
        return self.target_files(params)


class _ParamsBackend:
    """A backend that keeps params files, used only by the pre-push sync."""

    name = "fault-injection-params"

    def __init__(self, files: _ParamsFiles) -> None:
        self._parameter_export = SimpleNamespace(create_params_updater=lambda _chip_id=None: files)

    def get_capability(self, capability_type: type) -> object | None:
        return self._parameter_export if capability_type is ParameterExportCapability else None


class _DataSaver:
    """Figure and raw data storage whose figure save can be made to fail."""

    def __init__(self) -> None:
        self.figure_error: Exception | None = None
        self.figure_error_qids: set[str] | None = None

    def save_figures(
        self,
        figures: list[Any],
        task_name: str,
        task_type: str,
        qid: str,
        output_dir: str | None = None,
        warnings: list[TaskWarning] | None = None,
    ) -> tuple[list[str], list[str]]:
        if self.figure_error is not None and (
            self.figure_error_qids is None or qid in self.figure_error_qids
        ):
            raise self.figure_error
        return [f"fig/{qid}.png"], [f"fig/{qid}.json"]

    def save_raw_data(
        self, raw_data: list[Any], task_name: str, task_type: str, qid: str, **_kwargs: Any
    ) -> list[str]:
        return [f"raw/{qid}.nc"]


def with_reported_r2(result: PostProcessResult, r2: float) -> PostProcessResult:
    """``result`` reporting ``r2`` as its ``"r2"`` quality metric.

    A non-finite R² is set without validation, as only a result changed after it was
    built can hold one, so QDash's own R² check is exercised.
    """
    metrics = {**result.quality_metrics, "r2": r2}
    if math.isfinite(r2):
        return result.model_copy(update={"quality_metrics": metrics})
    changed = result.model_copy()
    changed.quality_metrics = metrics
    return changed


class _Task:
    """A qubit task whose postprocess result, and the R² it reports, is chosen per qid."""

    backend = "fault-injection"
    input_spec: ClassVar[dict[str, InputParameterSpec]] = {}
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = {}

    @property
    def batch_runner(self) -> BatchRunner | None:
        return MethodBatchRunner(self)

    def __init__(
        self,
        results: dict[str, PostProcessResult | Exception],
        r2: dict[str, float] | None = None,
        *,
        is_mux_level: bool = False,
    ) -> None:
        self.name = TASK
        self.r2_threshold = 0.7
        self.is_mux_level = is_mux_level
        self.input_parameters: dict[str, Any] = {}
        self.input_parameters_from_snapshot = False
        self.input_overrides: dict[str, Any] = {}
        self.run_overrides: dict[str, Any] = {}
        self.run_parameters: dict[str, Any] = {}
        self._results = results
        self._r2 = r2

    def get_name(self) -> str:
        return self.name

    def get_task_type(self) -> str:
        return "qubit"

    def is_qubit_task(self) -> bool:
        return True

    def is_coupling_task(self) -> bool:
        return False

    def resolve_inputs(self, _backend: object, _qid: str) -> None:
        return None

    def validate_run_snapshot(self, _parameters: object) -> None:
        return None

    def prepare_run(self, _backend: object, _qid: str) -> None:
        return None

    def resolve_run_parameters(self, _backend: object, _qid: str) -> None:
        return None

    def run(self, _backend: object, _qid: str) -> RunResult:
        return RunResult(raw_result={})

    def run_batch(self, _backend: object, _qids: list[str]) -> RunResult:
        return RunResult(raw_result={})

    def extract_raw_data(self, _backend: object, _qid: str, _run_result: RunResult) -> list[Any]:
        return [[1.0, 2.0, 3.0]]

    def batch_raw_data(
        self, _backend: object, qids: list[str], _run_result: RunResult
    ) -> dict[str, list[Any]]:
        return {qid: [[1.0, 2.0, 3.0]] for qid in qids}

    def postprocess(self, _backend: object, qid: str, _run_result: RunResult) -> PostProcessResult:
        result = self._results[qid]
        if isinstance(result, Exception):
            raise result
        if self._r2 is None or qid not in self._r2:
            return result
        return with_reported_r2(result, self._r2[qid])


class _DownstreamTask(_Task):
    """A later task that reads its input from the execution's calib_data."""

    def __init__(self, state: TaskState, qids: list[str]) -> None:
        super().__init__({qid: PostProcessResult(output_parameters={}) for qid in qids})
        self.name = "CheckRabi"
        self._state = state
        self.seen: dict[str, object] = {}

    @override
    def resolve_inputs(self, _backend: object, _qid: str) -> None:
        self.seen[_qid] = _value(self._state.get_qubit_calib_data(_qid)[PARAM])


def _value(stored: Any) -> object:
    """The value of a parameter stored in the fake database as a model or dict."""
    return stored["value"] if isinstance(stored, dict) else stored.value


def _result(value: float = 5.1, **kwargs: Any) -> PostProcessResult:
    return PostProcessResult(
        output_parameters={PARAM: OutputParameterModel(value=value, unit="GHz")},
        figures=[go.Figure()],
        **kwargs,
    )


class _Harness:
    """A TaskRunner wired to real state with fake storage and a prior valid value."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        qids: list[str],
        *,
        update_calibration_parameters: bool = True,
        mux_mapping: MuxMapping | None = None,
    ) -> None:
        self.qids = qids
        self.db = _CalibrationDb()
        self.notes = _Notes()
        self.backend = _Backend(self.notes)
        self.saver = _DataSaver()
        self.history = _RecordingHistoryRepo()
        self.provenance = _ProvenanceRepos()
        self.result_processor = TaskResultProcessor()
        monkeypatch.setattr(
            "qdash.repository.calibration_state.MongoCalibrationStateStore", lambda: self.db
        )

        self.state = TaskState(qids=qids)
        self.record = ExecutionRecord.create(
            username="alice",
            execution_id=EXECUTION_ID,
            calib_data_path="/tmp/calib",
            chip_id="chip-1",
            project_id="project-1",
            repository=InMemoryExecutionRepository(),
        )
        # A previous execution left a valid value in calib_data and the database.
        prior = CalibDataModel(qubit={qid: {PARAM: PRIOR} for qid in qids})
        self.state.calib_data = prior.model_copy(deep=True)
        self.record.merge_calib_data(prior.model_copy(deep=True))
        for qid in qids:
            self.db.data[qid] = {PARAM: PRIOR.model_dump()}

        recorder = TaskHistoryRecorder(
            task_result_history_repo=self.history,
            chip_history_repo=cast("Any", SimpleNamespace(create_history=lambda **_kw: None)),
            provenance_recorder=ProvenanceRecorder(
                parameter_version_repo=cast("Any", self.provenance),
                provenance_relation_repo=cast("Any", self.provenance),
                activity_repo=cast("Any", self.provenance),
            ),
        )
        self.runner = TaskRunner(
            state=self.state,
            calib_dir="/tmp/calib",
            execution_id=EXECUTION_ID,
            task_manager_id="tm-1",
            result_processor=self.result_processor,
            history_recorder=recorder,
            data_saver=cast("Any", self.saver),
            update_calibration_parameters=update_calibration_parameters,
            mux_mapping=mux_mapping,
        )

    def execute(self, task: _Task, qid: str) -> None:
        self.runner.execute(
            cast("Any", task), cast("Any", self.backend), qid, execution_record=self.record
        )

    def execute_batch(self, task: _Task) -> dict[str, TaskExecutionResult]:
        _, results = self.runner.execute_batch(
            cast("Any", task), cast("Any", self.backend), self.qids, execution_record=self.record
        )
        return results

    def task(self, qid: str) -> BaseTaskResultModel:
        return self.state.get_task(TASK, "qubit", qid)

    def downstream_inputs(self) -> dict[str, object]:
        """The PARAM value each qid's next task resolves from calib_data."""
        downstream = _DownstreamTask(self.state, self.qids)
        for qid in self.qids:
            self.execute(downstream, qid)
        return downstream.seen

    def sync_params_before_push(self, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
        """Run the pre-push params YAML sync and return the values it wrote per qid."""
        monkeypatch.setattr(
            "qdash.repository.task_result_history.MongoTaskResultHistoryRepository",
            lambda: self.history,
        )
        files = _ParamsFiles()
        context = PublicationContext(
            record=self.record,
            backend=cast("Any", _ParamsBackend(files)),
            chip_id="chip-1",
            project_id="project-1",
            execution_id=EXECUTION_ID,
            push_config=GitHubPushConfig(),
            github_integration=None,
            calibration_state=self.db,
        )
        resources = hold_backend_resources((), LeaseHolder("test", "a test"), wait_seconds=0)
        sync_backend_params_before_push(context, logging.getLogger(__name__), resources)
        return {qid: params.get(PARAM) for qid, params in files.synced.items()}

    def assert_failed_without_outputs(self, qid: str) -> None:
        """The qid failed and its unvalidated value reached nothing; the prior value stands."""
        task = self.task(qid)
        assert task.status == TaskStatusModel.FAILED
        assert task.output_parameters == {}
        assert task.output_parameter_names == []
        assert self.state.calib_data.qubit[qid][PARAM] == PRIOR
        assert self.record.calib_data.qubit[qid][PARAM] == PRIOR
        assert self.state.get_published_parameter_names(TASK, "qubit", qid) == set()
        assert _value(self.db.data[qid][PARAM]) == PRIOR.value
        history = self.history.last(qid)
        assert history.status == TaskStatusModel.FAILED
        assert history.output_parameters == {}
        assert history.output_parameter_names == []
        task_ids = {v["task_id"] for v in self.provenance.versions}
        assert task.task_id not in task_ids
        generated = [
            r
            for r in self.provenance.relations
            if r["relation_type"] != "used" and str(r["source_id"]).endswith(task.task_id)
        ]
        assert generated == []
        # The failed run is still recorded as an activity.
        assert task.task_id in {a["task_id"] for a in self.provenance.activities}

    def assert_completed_with(self, qid: str, value: float) -> None:
        task = self.task(qid)
        assert task.status == TaskStatusModel.COMPLETED
        assert task.output_parameters[PARAM]["value"] == value
        assert task.output_parameter_names == [PARAM]
        assert self.state.calib_data.qubit[qid][PARAM].value == value
        assert self.record.calib_data.qubit[qid][PARAM].value == value
        assert _value(self.db.data[qid][PARAM]) == value
        assert task.task_id in {v["task_id"] for v in self.provenance.versions}


@pytest.fixture(autouse=True)
def _isolated_event_bus() -> Iterator[None]:
    clear_event_bus()
    yield
    clear_event_bus()


def _assert_figure_save_warning(harness: _Harness, qid: str) -> None:
    task = harness.task(qid)
    assert task.figure_path == []
    assert task.json_figure_path == []
    assert [w.code for w in task.warnings] == [FIGURE_SAVE_FAILED]


def test_figure_save_error_keeps_the_validated_result(monkeypatch: pytest.MonkeyPatch) -> None:
    # Visualization is not part of the result: a figure failure is only a warning.
    harness = _Harness(monkeypatch, ["0"])
    harness.saver.figure_error = OSError("disk full")
    task = _Task({"0": _result(value=5.3)})

    harness.execute(task, "0")

    harness.assert_completed_with("0", 5.3)
    _assert_figure_save_warning(harness, "0")
    assert harness.task("0").raw_data_path == ["raw/0.nc"]


def test_figure_save_error_does_not_hide_a_validation_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _Harness(monkeypatch, ["0"])
    harness.saver.figure_error = OSError("disk full")
    task = _Task({"0": _result(validation_error="fit diverged")})

    with pytest.raises(ValueError, match="fit diverged"):
        harness.execute(task, "0")

    harness.assert_failed_without_outputs("0")
    _assert_figure_save_warning(harness, "0")
    # Raw data saved before postprocess is still referenced for diagnosis.
    assert harness.task("0").raw_data_path == ["raw/0.nc"]


@pytest.mark.parametrize("step", ["validate_r2", "validate_fidelity", "validate_output_values"])
def test_unexpected_validation_error_fails_without_publishing(
    monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    harness = _Harness(monkeypatch, ["0"])

    def explode(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError(f"{step} crashed")

    monkeypatch.setattr(harness.result_processor, step, explode)
    task = _Task({"0": _result()}, r2={"0": 0.99})

    with pytest.raises(TaskExecutionError, match="crashed"):
        harness.execute(task, "0")

    harness.assert_failed_without_outputs("0")
    # Diagnostics are saved before outputs are judged.
    assert harness.task("0").figure_path == ["fig/0.png"]
    assert harness.task("0").raw_data_path == ["raw/0.nc"]


@pytest.mark.parametrize("failure", ["database", "note"])
def test_backend_save_error_rolls_back_to_the_prior_value(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    harness = _Harness(monkeypatch, ["0"])
    if failure == "database":
        harness.db.fail_for = {"0"}
    else:
        harness.notes.error = RuntimeError("note store unavailable")
    task = _Task({"0": _result()}, r2={"0": 0.99})

    with pytest.raises(TaskExecutionError, match="unavailable"):
        harness.execute(task, "0")

    harness.assert_failed_without_outputs("0")
    assert harness.task("0").figure_path == ["fig/0.png"]


def test_failed_rerun_keeps_the_previous_valid_value(monkeypatch: pytest.MonkeyPatch) -> None:
    harness = _Harness(monkeypatch, ["0"])
    task = _Task({"0": _result(value=6.5)}, r2={"0": 0.2})

    with pytest.raises(ValueError, match="R² value too low"):
        harness.execute(task, "0")

    harness.assert_failed_without_outputs("0")
    # The failed backend save still updates the calibration note.
    assert harness.notes.updates == ["0"]
    assert harness.downstream_inputs() == {"0": PRIOR.value}
    assert harness.sync_params_before_push(monkeypatch) == {"0": PRIOR.value}


def test_validation_error_keeps_the_previous_valid_value(monkeypatch: pytest.MonkeyPatch) -> None:
    harness = _Harness(monkeypatch, ["0"])
    task = _Task({"0": _result(value=6.5, validation_error="out of range")}, r2={"0": 0.99})

    with pytest.raises(ValueError, match="out of range"):
        harness.execute(task, "0")

    harness.assert_failed_without_outputs("0")
    assert harness.notes.updates == ["0"]
    assert harness.task("0").figure_path == ["fig/0.png"]


def test_accepted_result_replaces_the_previous_value(monkeypatch: pytest.MonkeyPatch) -> None:
    harness = _Harness(monkeypatch, ["0"])

    harness.execute(_Task({"0": _result(value=5.3)}, r2={"0": 0.99}), "0")

    harness.assert_completed_with("0", 5.3)
    assert harness.provenance.relation_types() >= {"wasGeneratedBy"}
    assert harness.downstream_inputs() == {"0": 5.3}
    assert harness.sync_params_before_push(monkeypatch) == {"0": 5.3}


@pytest.mark.parametrize(
    ("retry_r2", "retry_error"),
    [
        pytest.param({"0": 0.2}, "R² value too low", id="low_r2"),
        pytest.param({"0": math.nan}, "R² value is not finite", id="nan_r2"),
    ],
)
def test_failed_retry_keeps_the_first_attempts_value(
    monkeypatch: pytest.MonkeyPatch, retry_r2: dict[str, float], retry_error: str
) -> None:
    harness = _Harness(monkeypatch, ["0"])
    harness.execute(_Task({"0": _result(value=5.3)}, r2={"0": 0.99}), "0")
    harness.assert_completed_with("0", 5.3)
    first_attempt = harness.history.last("0")
    assert first_attempt.output_parameters[PARAM]["database_updated"] is True

    retry = _Task({"0": _result(value=6.5)}, r2=retry_r2)
    with pytest.raises(ValueError, match=retry_error):
        harness.execute(retry, "0")

    task = harness.task("0")
    assert task.output_parameters == {}
    assert task.output_parameter_names == []
    assert harness.state.get_published_parameter_names(TASK, "qubit", "0") == set()
    retry_history = harness.history.last("0")
    assert retry_history.output_parameters == {}
    assert retry_history.output_parameter_names == []
    # The retry neither republishes nor discards the first attempt's valid value.
    assert harness.state.calib_data.qubit["0"][PARAM].value == 5.3
    assert harness.record.calib_data.qubit["0"][PARAM].value == 5.3
    assert _value(harness.db.data["0"][PARAM]) == 5.3
    # The retry is its own result, so the first attempt's completed row survives.
    assert retry_history.task_id != first_attempt.task_id
    assert harness.history.list_by_execution()[0].task_id == first_attempt.task_id
    assert harness.downstream_inputs() == {"0": 5.3}
    assert harness.sync_params_before_push(monkeypatch) == {"0": 5.3}
    assert harness.task("0").figure_path == ["fig/0.png"]


def test_staged_result_stays_out_of_calib_data(monkeypatch: pytest.MonkeyPatch) -> None:
    harness = _Harness(monkeypatch, ["0"], update_calibration_parameters=False)

    harness.execute(_Task({"0": _result(value=5.3)}, r2={"0": 0.99}), "0")

    task = harness.task("0")
    assert task.status == TaskStatusModel.COMPLETED
    assert task.output_parameters[PARAM]["value"] == 5.3
    assert task.output_parameters[PARAM]["database_updated"] is False
    assert harness.state.calib_data.qubit["0"][PARAM] == PRIOR
    assert harness.record.calib_data.qubit["0"][PARAM] == PRIOR
    assert _value(harness.db.data["0"][PARAM]) == PRIOR.value
    # A staged output is recorded in history but creates no parameter version.
    assert harness.provenance.versions == []


def test_batch_validation_failure_fails_only_its_qid(monkeypatch: pytest.MonkeyPatch) -> None:
    harness = _Harness(monkeypatch, ["0", "1"])
    task = _Task({"0": _result(value=5.3), "1": _result(value=6.5)}, r2={"0": 0.99, "1": 0.1})

    harness.execute_batch(task)

    harness.assert_completed_with("0", 5.3)
    harness.assert_failed_without_outputs("1")


def test_batch_unexpected_error_rolls_back_its_qid(monkeypatch: pytest.MonkeyPatch) -> None:
    harness = _Harness(monkeypatch, ["0", "1"])
    harness.db.fail_for.add("1")
    task = _Task({"0": _result(value=5.3), "1": _result(value=6.5)}, r2={"0": 0.99, "1": 0.99})

    results = harness.execute_batch(task)

    assert results["0"].success
    assert not results["1"].success
    harness.assert_completed_with("0", 5.3)
    harness.assert_failed_without_outputs("1")


@pytest.mark.parametrize(
    "inject",
    [
        pytest.param(lambda h: h.db.fail_for.add("1"), id="database"),
        pytest.param(lambda h: None, id="validation_error"),
        pytest.param(lambda h: None, id="postprocess_crash"),
    ],
)
def test_mux_distribution_failure_rolls_back_only_that_qid(
    monkeypatch: pytest.MonkeyPatch,
    inject: Callable[[_Harness], object],
    request: pytest.FixtureRequest,
) -> None:
    harness = _Harness(
        monkeypatch, ["0", "1", "2"], mux_mapping=MuxMapping.from_groups({0: ["0", "1", "2"]})
    )
    inject(harness)
    case = request.node.callspec.id
    member_result: PostProcessResult | Exception = _result(value=6.5)
    if case == "validation_error":
        member_result = _result(value=6.5, validation_error="out of range")
    elif case == "postprocess_crash":
        member_result = RuntimeError("postprocess crashed")
    task = _Task(
        {"0": _result(value=5.3), "1": member_result, "2": _result(value=5.7)},
        r2={"0": 0.99, "1": 0.99, "2": 0.99},
        is_mux_level=True,
    )

    harness.execute(task, "0")

    harness.assert_completed_with("0", 5.3)
    harness.assert_completed_with("2", 5.7)
    harness.assert_failed_without_outputs("1")
    if case in {"database", "validation_error"}:
        # Diagnostics saved before the member was rejected stay referenced.
        assert harness.task("1").figure_path == ["fig/1.png"]
        assert harness.task("1").json_figure_path == ["fig/1.json"]


@pytest.mark.parametrize("mode", ["batch", "mux"])
def test_figure_save_error_keeps_each_qids_result(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    mux_mapping = MuxMapping.from_groups({0: ["0", "1"]}) if mode == "mux" else None
    harness = _Harness(monkeypatch, ["0", "1"], mux_mapping=mux_mapping)
    harness.saver.figure_error_qids = {"1"}
    harness.saver.figure_error = OSError("disk full")
    task = _Task(
        {"0": _result(value=5.3), "1": _result(value=6.5)},
        r2={"0": 0.99, "1": 0.99},
        is_mux_level=mode == "mux",
    )

    if mode == "mux":
        harness.execute(task, "0")
    else:
        harness.execute_batch(task)

    harness.assert_completed_with("0", 5.3)
    harness.assert_completed_with("1", 6.5)
    assert harness.task("0").figure_path == ["fig/0.png"]
    _assert_figure_save_warning(harness, "1")


@pytest.mark.parametrize(
    ("member_r2", "message"),
    [
        pytest.param({"1": 0.1}, "R² value too low", id="low"),
        pytest.param({"1": math.nan}, "R² value is not finite", id="nan"),
    ],
)
def test_mux_member_r2_failure_fails_only_that_member(
    monkeypatch: pytest.MonkeyPatch, member_r2: dict[str, float], message: str
) -> None:
    harness = _Harness(
        monkeypatch, ["0", "1", "2"], mux_mapping=MuxMapping.from_groups({0: ["0", "1", "2"]})
    )
    warning = TaskWarning(code="large_residuals", message="fit residuals are large")
    task = _Task(
        {
            "0": _result(value=5.3),
            "1": _result(value=6.5, warnings=[warning]),
            "2": _result(value=5.7),
        },
        r2={"0": 0.99, "2": 0.99, **member_r2},
        is_mux_level=True,
    )

    harness.execute(task, "0")

    harness.assert_completed_with("0", 5.3)
    harness.assert_completed_with("2", 5.7)
    harness.assert_failed_without_outputs("1")
    member = harness.task("1")
    assert message in member.message
    assert member.figure_path == ["fig/1.png"]
    assert member.json_figure_path == ["fig/1.json"]
    assert member.warnings == [warning]
    assert harness.downstream_inputs() == {"0": 5.3, "1": PRIOR.value, "2": 5.7}
    assert harness.sync_params_before_push(monkeypatch) == {
        "0": 5.3,
        "1": PRIOR.value,
        "2": 5.7,
    }


def test_mux_member_cancelled_during_save_rolls_back_its_outputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _Harness(
        monkeypatch, ["0", "1", "2"], mux_mapping=MuxMapping.from_groups({0: ["0", "1", "2"]})
    )
    original_save = ResultSaver.save

    def cancel_for_member(self: ResultSaver, task: Any, record: Any, qid: str, *args: Any) -> None:
        if qid == "1":
            # The member's outputs are already committed to calib_data at this point.
            assert harness.state.calib_data.qubit["1"][PARAM].value == 6.5
            raise asyncio.CancelledError
        original_save(self, task, record, qid, *args)

    monkeypatch.setattr(ResultSaver, "save", cancel_for_member)
    task = _Task(
        {"0": _result(value=5.3), "1": _result(value=6.5), "2": _result(value=5.7)},
        r2={"0": 0.99, "1": 0.99, "2": 0.99},
        is_mux_level=True,
    )

    with pytest.raises(asyncio.CancelledError):
        harness.execute(task, "0")
    # The caller fails the runs a cancellation left running and finalizes the record.
    harness.runner.fail_running_tasks(
        TASK, "qubit", ["0"], TimeoutError("task timed out"), harness.record
    )

    harness.assert_failed_without_outputs("1")
    # The cancellation stopped the fan-out before the remaining member.
    assert harness.state.calib_data.qubit["2"][PARAM] == PRIOR
    assert harness.record.calib_data.qubit["2"][PARAM] == PRIOR


def test_mux_member_history_error_does_not_mask_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _Harness(
        monkeypatch, ["0", "1", "2"], mux_mapping=MuxMapping.from_groups({0: ["0", "1", "2"]})
    )
    original_save = ResultSaver.save
    original_record = TaskHistoryRecorder.record_task_result

    def cancel_for_member(self: ResultSaver, task: Any, record: Any, qid: str, *args: Any) -> None:
        if qid == "1":
            raise asyncio.CancelledError
        original_save(self, task, record, qid, *args)

    def fail_for_member(self: TaskHistoryRecorder, task: Any, *args: Any) -> None:
        if task.qid == "1":
            raise TaskExecutionError("history store unavailable")
        original_record(self, task, *args)

    monkeypatch.setattr(ResultSaver, "save", cancel_for_member)
    monkeypatch.setattr(TaskHistoryRecorder, "record_task_result", fail_for_member)
    task = _Task(
        {"0": _result(value=5.3), "1": _result(value=6.5), "2": _result(value=5.7)},
        r2={"0": 0.99, "1": 0.99, "2": 0.99},
        is_mux_level=True,
    )

    with pytest.raises(asyncio.CancelledError):
        harness.execute(task, "0")
    harness.runner.fail_running_tasks(
        TASK, "qubit", ["0"], TimeoutError("task timed out"), harness.record
    )

    member = harness.task("1")
    assert member.status == TaskStatusModel.FAILED
    assert member.output_parameters == {}
    assert member.output_parameter_names == []
    assert harness.state.get_published_parameter_names(TASK, "qubit", "1") == set()
    assert harness.state.calib_data.qubit["1"][PARAM] == PRIOR
    assert harness.record.calib_data.qubit["1"][PARAM] == PRIOR
    assert _value(harness.db.data["1"][PARAM]) == PRIOR.value


def _assert_export_failure_warning(harness: _Harness, qid: str) -> None:
    for recorded in (harness.task(qid), harness.history.last(qid)):
        [warning] = recorded.warnings
        assert warning.code == BACKEND_PARAMS_EXPORT_FAILED
        assert "read-only" in warning.message
        assert "calibration database" in warning.message


def test_backend_params_export_failure_keeps_the_published_result_with_a_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _Harness(monkeypatch, ["0"])
    export = _FailingExport(fail_for={"0"})
    harness.backend = _ExportingBackend(harness.notes, export)

    harness.execute(_Task({"0": _result(value=5.3)}, r2={"0": 0.99}), "0")

    # The database already holds the value; the export failure neither rolls it back
    # nor fails the task, and it stays visible on the result and in its history.
    harness.assert_completed_with("0", 5.3)
    _assert_export_failure_warning(harness, "0")
    assert export.exported == {}
    assert harness.downstream_inputs() == {"0": 5.3}


def test_batch_backend_params_export_failure_warns_only_its_qid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _Harness(monkeypatch, ["0", "1"])
    export = _FailingExport(fail_for={"1"})
    harness.backend = _ExportingBackend(harness.notes, export)
    batch_run_calls: list[list[str]] = []
    task = _Task({"0": _result(value=5.3), "1": _result(value=6.5)}, r2={"0": 0.99, "1": 0.99})
    original_batch_run = task.run_batch

    def counting_batch_run(backend: object, qids: list[str]) -> RunResult:
        batch_run_calls.append(list(qids))
        return original_batch_run(backend, qids)

    monkeypatch.setattr(task, "run_batch", counting_batch_run)

    results = harness.execute_batch(task)

    assert all(result.success for result in results.values())
    harness.assert_completed_with("0", 5.3)
    harness.assert_completed_with("1", 6.5)
    assert harness.task("0").warnings == []
    _assert_export_failure_warning(harness, "1")
    assert export.exported == {"0": {PARAM: 5.3}}
    assert batch_run_calls == [["0", "1"]]


def _cancelled(_qid: str, _params: dict[str, Any]) -> set[str]:
    raise asyncio.CancelledError


def test_interrupted_backend_params_export_stays_pending_in_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _Harness(monkeypatch, ["0"])
    export = _FailingExport(fail_for=set())
    monkeypatch.setattr(export, "update", _cancelled)
    harness.backend = _ExportingBackend(harness.notes, export)

    with pytest.raises(asyncio.CancelledError):
        harness.execute(_Task({"0": _result(value=5.3)}, r2={"0": 0.99}), "0")
    harness.runner.fail_running_tasks(
        TASK, "qubit", ["0"], TimeoutError("task timed out"), harness.record
    )

    # Claimed when published, and again for the write that was cancelled.
    assert harness.history.native_exports == [NativeExportStatus.PENDING] * 2
    # The run is recorded as failed without outputs, yet the database holds what it published.
    last = harness.history.last("0")
    assert last.status == TaskStatusModel.FAILED
    assert last.output_parameters == {}
    assert last.native_export is not None
    assert last.native_export.status == NativeExportStatus.PENDING
    assert last.native_export.parameter_versions[PARAM]["value"] == 5.3
    assert _value(harness.db.data["0"][PARAM]) == 5.3


def test_mux_member_export_is_checkpointed_before_its_run_is_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _Harness(monkeypatch, ["0", "1"], mux_mapping=MuxMapping.from_groups({0: ["0", "1"]}))
    harness.backend = _ExportingBackend(harness.notes, _FailingExport(fail_for=set()))
    task = _Task(
        {"0": _result(value=5.3), "1": _result(value=6.5)},
        r2={"0": 0.99, "1": 0.99},
        is_mux_level=True,
    )

    harness.execute(task, "0")

    first, *_, last = [t for t in harness.history.saved if cast("Any", t).qid == "1"]
    assert first.status == TaskStatusModel.RUNNING
    assert first.output_parameters == {}
    assert first.native_export is not None
    assert first.native_export.status == NativeExportStatus.PENDING
    assert last.status == TaskStatusModel.COMPLETED
    assert last.native_export is not None
    assert last.native_export.status == NativeExportStatus.COMPLETED


class _DeferredMissingInputTask(_Task):
    """Leaves a required input missing and an undeclared input's error changed to inf."""

    input_spec: ClassVar[dict[str, InputParameterSpec]] = {
        PARAM: InputParameterSpec.required_database(unit="GHz")
    }

    def __init__(self) -> None:
        super().__init__({"0": _result()}, r2={"0": 0.99})
        # An explicit override supplies exactly the input resolve_inputs did not find.
        self.input_overrides = {PARAM: 5.2}
        self.measured = False

    @override
    def resolve_inputs(self, _backend: object, _qid: str) -> None:
        amplitude = InputParameterModel(value=0.1, error=0.01)
        amplitude.error = math.inf
        self.input_parameters = {
            PARAM: InputParameterModel(value=None, unit="GHz"),
            "readout_amplitude": amplitude,
        }
        msg = f"Required input parameter missing: {PARAM}"
        raise ValueError(msg)

    @override
    def run(self, _backend: object, _qid: str) -> RunResult:
        self.measured = True
        return super().run(_backend, _qid)


def _non_finite_inputs(inputs: dict[str, Any]) -> list[str]:
    """The ``name.field`` of every stored input whose value or error is not finite."""
    found = []
    for name, parameter in inputs.items():
        fields = parameter if isinstance(parameter, dict) else parameter.model_dump()
        for field in ("value", "error"):
            number = fields.get(field)
            if isinstance(number, float) and not math.isfinite(number):
                found.append(f"{name}.{field}")
    return found


def test_an_input_changed_before_a_deferred_missing_input_error_is_never_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _Harness(monkeypatch, ["0"])
    task = _DeferredMissingInputTask()

    with pytest.raises(ValueError, match="'readout_amplitude' is invalid"):
        harness.execute(task, "0")

    assert not task.measured
    assert harness.task("0").status == TaskStatusModel.FAILED
    assert _non_finite_inputs(harness.task("0").input_parameters) == []
    assert harness.history.saved, "the task's start and failure are recorded in history"
    for saved in harness.history.saved:
        assert _non_finite_inputs(saved.input_parameters) == []
