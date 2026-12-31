"""Single, batch and MUX execution share one result-handling path.

A MUX member goes through the same ``PostprocessApplier.apply`` and
``ResultSaver`` as a qid that ran itself, so it is judged on its own R²,
records its run parameters, quality metrics and provenance, and reaches the
result saver; a representative's validation failure is raised only after the
fan-out; and a storage failure for one qid never skips the others or the
execution update. Storage is faked by the fault-injection harness.
"""

from __future__ import annotations

import asyncio
import math
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock

import pytest
from typing_extensions import override

from qdash.common.mux_mapping import MuxMapping
from qdash.common.plugins import clear_event_bus
from qdash.datamodel.quality_metrics import QUALITY_METRIC_R2
from qdash.datamodel.task import BaseTaskResultModel, TaskStatusModel
from qdash.plugin_sdk import (
    CalibrationNoteCapability,
    OutputParameterModel,
    ParameterExportCapability,
    PostProcessResult,
    RunResult,
)
from qdash.workflow.execution.task.types import TaskExecutionError, TaskPersistenceError
from tests.qdash.workflow.execution.task.test_postprocess_fault_injection import (
    PARAM,
    PRIOR,
    _Harness,
    _Notes,
    _result,
    _Task,
    _value,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

MUX = MuxMapping.from_groups({0: ["0", "1", "2"]})


@pytest.fixture(autouse=True)
def _isolated_event_bus() -> Iterator[None]:
    clear_event_bus()
    yield
    clear_event_bus()


def _mux_harness(monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> _Harness:
    return _Harness(monkeypatch, ["0", "1", "2"], mux_mapping=MUX, **kwargs)


def _mux_task(representative: PostProcessResult, r2: dict[str, float]) -> _Task:
    return _Task(
        {"0": representative, "1": _result(value=6.5), "2": _result(value=5.7)},
        r2=r2,
        is_mux_level=True,
    )


def _invalid_value_result() -> PostProcessResult:
    result = _result(value=5.3)
    result.output_parameters[PARAM].value = math.inf
    return result


REPRESENTATIVE_FAILURES = [
    pytest.param(_result(value=5.3), {"0": 0.1}, "R² value too low", id="low_r2"),
    pytest.param(_result(value=5.3), {"0": math.nan}, "R² value is not finite", id="nan_r2"),
    pytest.param(
        PostProcessResult(output_parameters={"x90_gate_fidelity": OutputParameterModel(value=1.5)}),
        {"0": 0.99},
        "fidelity",
        id="fidelity_out_of_range",
    ),
    pytest.param(_invalid_value_result(), {"0": 0.99}, "finite", id="non_finite_output"),
    pytest.param(
        _result(value=5.3, validation_error="no dip found"),
        {"0": 0.99},
        "no dip found",
        id="validation_error",
    ),
]


@pytest.mark.parametrize(("representative", "r2", "message"), REPRESENTATIVE_FAILURES)
def test_single_representative_failure_still_fans_out(
    monkeypatch: pytest.MonkeyPatch,
    representative: PostProcessResult,
    r2: dict[str, float],
    message: str,
) -> None:
    harness = _mux_harness(monkeypatch)
    task = _mux_task(representative, {**r2, "1": 0.99, "2": 0.99})

    with pytest.raises(ValueError, match=message):
        harness.execute(task, "0")

    harness.assert_failed_without_outputs("0")
    harness.assert_completed_with("1", 6.5)
    harness.assert_completed_with("2", 5.7)


@pytest.mark.parametrize(("representative", "r2", "message"), REPRESENTATIVE_FAILURES)
def test_batch_representative_failure_still_fans_out(
    monkeypatch: pytest.MonkeyPatch,
    representative: PostProcessResult,
    r2: dict[str, float],
    message: str,
) -> None:
    harness = _mux_harness(monkeypatch)
    task = _mux_task(representative, {**r2, "1": 0.99, "2": 0.99})

    _, results = harness.runner.execute_batch(
        cast("Any", task),
        cast("Any", harness.backend),
        ["0"],
        execution_record=harness.record,
        mux_fanout={"0": ["1", "2"]},
    )

    assert results["0"].success is False
    assert message in results["0"].message
    harness.assert_failed_without_outputs("0")
    harness.assert_completed_with("1", 6.5)
    harness.assert_completed_with("2", 5.7)


class _HardwareStateUnknown(RuntimeError):
    """A plugin error that leaves the hardware state unknown, so the batch must end."""

    abort_batch_retry = True


def test_representative_batch_ending_error_is_not_deferred(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _mux_harness(monkeypatch)
    harness.notes.error = _HardwareStateUnknown("note store lost; hardware state unknown")
    task = _mux_task(_result(value=5.3), {"0": 0.99, "1": 0.99, "2": 0.99})

    with pytest.raises(TaskExecutionError, match="hardware state unknown"):
        harness.execute(task, "0")

    harness.assert_failed_without_outputs("0")
    # The batch-ending error stops the fan-out before any member is distributed.
    with pytest.raises(ValueError, match="not found"):
        harness.task("1")


@pytest.mark.parametrize(
    ("member_r2", "message"),
    [
        pytest.param(0.1, "R² value too low", id="low"),
        pytest.param(math.nan, "R² value is not finite", id="nan"),
    ],
)
def test_mux_member_r2_is_recorded_and_judged_like_a_single_run(
    monkeypatch: pytest.MonkeyPatch, member_r2: float, message: str
) -> None:
    harness = _mux_harness(monkeypatch)
    task = _mux_task(_result(value=5.3), {"0": 0.99, "1": member_r2, "2": 0.95})

    harness.execute(task, "0")

    harness.assert_completed_with("2", 5.7)
    harness.assert_failed_without_outputs("1")
    assert message in harness.task("1").message
    assert harness.task("2").quality_metrics == {QUALITY_METRIC_R2: 0.95}
    # A non-finite R² is judged but never stored as a quality metric.
    assert harness.task("1").quality_metrics.get(QUALITY_METRIC_R2) == (
        None if math.isnan(member_r2) else member_r2
    )
    # The rejected member still updates its calibration note, as a single run does.
    assert harness.notes.updates == ["0", "1", "2"]


def test_mux_members_record_the_runs_parameters_and_source_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _mux_harness(monkeypatch)
    harness.runner._outcomes.source_task_id = "task-source"
    harness.runner._mux_distributor._source_task_id = "task-source"
    sources: dict[str, str] = {}
    harness.history.set_source_task_id = lambda *, project_id, task_id, source_task_id: (
        sources.__setitem__(task_id, source_task_id)
    )

    class _SweepTask(_Task):
        @override
        def resolve_run_parameters(self, _backend: object, _qid: str) -> None:
            from qdash.plugin_sdk import RunParameterModel

            self.run_parameters = {"shots": RunParameterModel(value=2048, value_type="int")}

    task = _SweepTask(
        {"0": _result(value=5.3), "1": _result(value=6.5), "2": _result(value=5.7)},
        r2={"0": 0.99, "1": 0.99, "2": 0.99},
        is_mux_level=True,
    )

    harness.execute(task, "0")

    for qid in ("0", "1", "2"):
        assert harness.task(qid).run_parameters["shots"]["value"] == 2048
        assert harness.history.last(qid).run_parameters["shots"]["value"] == 2048
        assert sources[harness.task(qid).task_id] == "task-source"


def test_mux_members_respect_backend_accepts_task(monkeypatch: pytest.MonkeyPatch) -> None:
    harness = _mux_harness(monkeypatch)
    harness.backend.accepts_task = lambda _task: False
    task = _mux_task(_result(value=5.3), {"0": 0.99, "1": 0.99, "2": 0.99})

    harness.execute(task, "0")

    for qid in ("0", "1", "2"):
        assert harness.task(qid).status == TaskStatusModel.COMPLETED
        assert _value(harness.db.data[qid][PARAM]) == PRIOR.value
    assert harness.notes.updates == []


class _ParamsSyncBackend:
    """A backend with a calibration note and params files that records each sync."""

    name = "fault-injection"

    def __init__(self, notes: _Notes) -> None:
        self.synced: dict[str, set[str]] = {}
        updater = SimpleNamespace(
            update=lambda qid, params: self.synced.__setitem__(qid, set(params))
        )
        self._capabilities: dict[type, object] = {
            CalibrationNoteCapability: notes,
            ParameterExportCapability: SimpleNamespace(
                create_params_updater=lambda _chip_id=None: updater
            ),
        }

    def accepts_task(self, _task: object) -> bool:
        return True

    def get_capability(self, capability_type: type) -> object | None:
        return self._capabilities.get(capability_type)


def test_a_rejected_mux_member_never_syncs_backend_params(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _mux_harness(monkeypatch)
    backend = _ParamsSyncBackend(harness.notes)
    harness.backend = cast("Any", backend)
    task = _mux_task(_result(value=5.3), {"0": 0.99, "1": 0.1, "2": 0.99})

    harness.execute(task, "0")

    assert backend.synced == {"0": {PARAM}, "2": {PARAM}}
    harness.assert_failed_without_outputs("1")


def test_mux_members_stage_outputs_without_calibration_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _mux_harness(monkeypatch, update_calibration_parameters=False)
    task = _mux_task(_result(value=5.3), {"0": 0.99, "1": 0.99, "2": 0.99})

    harness.execute(task, "0")

    for qid in ("0", "1", "2"):
        model = harness.task(qid)
        assert model.status == TaskStatusModel.COMPLETED
        assert model.output_parameters[PARAM]["database_updated"] is False
        assert harness.state.calib_data.qubit[qid][PARAM] == PRIOR
        assert _value(harness.db.data[qid][PARAM]) == PRIOR.value


def test_batch_without_postprocess_result_completes_without_outputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _Harness(monkeypatch, ["0", "1"])
    task = _Task({"1": _result(value=6.5)}, r2={"0": 0.99, "1": 0.99})
    original = task.postprocess
    task.postprocess = lambda backend, qid, run_result: (  # ty: ignore[invalid-assignment]
        None if qid == "0" else original(backend, qid, run_result)
    )

    harness.execute_batch(task)

    assert harness.task("0").status == TaskStatusModel.COMPLETED
    assert harness.task("0").output_parameters == {}
    assert harness.state.calib_data.qubit["0"][PARAM] == PRIOR
    harness.assert_completed_with("1", 6.5)


def test_batch_unexpected_postprocess_error_still_postprocesses_later_qids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _Harness(monkeypatch, ["0", "1"])
    task = _Task(
        {"0": KeyError("fig"), "1": _result(value=6.5)},
        r2={"0": 0.99, "1": 0.99},
    )

    # Returned, not raised: the caller records each qid as stored, so the completed
    # qid is neither failed nor measured again.
    results = harness.execute_batch(task)

    assert not results["0"].success
    assert results["1"].success
    assert harness.task("0").status == TaskStatusModel.FAILED
    assert harness.task("1").status == TaskStatusModel.COMPLETED
    harness.assert_failed_without_outputs("0")
    harness.assert_completed_with("1", 6.5)
    assert harness.history.last("1").status == TaskStatusModel.COMPLETED


def _fail_history_for(harness: _Harness, qid: str, *, terminal_only: bool = True) -> None:
    original = harness.history.save

    def save(task: Any, execution_model: object) -> None:
        terminal = task.status in {TaskStatusModel.COMPLETED, TaskStatusModel.FAILED}
        if task.qid == qid and (terminal or not terminal_only):
            raise RuntimeError(f"history store unavailable for qid {qid}")
        original(task, execution_model)

    harness.history.save = save


class _CleanupSpy:
    """Record each execution update and whether a history write had failed before it.

    Chip history is snapshotted once per execution by ``finish_calibration``, never
    per task, so the snapshot repository must stay untouched.
    """

    def __init__(self, harness: _Harness) -> None:
        self.chip_history = MagicMock()
        harness.runner.history_recorder.chip_history_repo = self.chip_history
        self.history_failed = False
        self.updates_after_failure: list[bool] = []
        recorder = harness.runner.history_recorder
        record = recorder.record_task_result
        update = harness.runner._update_execution

        def recording_record(task: Any, execution_model: Any) -> None:
            try:
                record(task, execution_model)
            except Exception:
                self.history_failed = True
                raise

        def recording_update(execution_record: Any) -> Any:
            self.updates_after_failure.append(self.history_failed)
            return update(execution_record)

        recorder.record_task_result = recording_record
        harness.runner._update_execution = recording_update

    def assert_updated_after_history_failure(self) -> None:
        assert self.updates_after_failure[-1:] == [True]
        self.chip_history.create_history.assert_not_called()


def test_single_history_failure_still_updates_the_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _Harness(monkeypatch, ["0"])
    _fail_history_for(harness, "0")
    spy = _CleanupSpy(harness)
    task = _Task({"0": _result(value=5.3)}, r2={"0": 0.99})

    with pytest.raises(RuntimeError, match="history store unavailable"):
        harness.execute(task, "0")

    spy.assert_updated_after_history_failure()
    assert harness.record.calib_data.qubit["0"][PARAM].value == 5.3


def test_batch_history_failure_records_the_other_qids_and_updates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _Harness(monkeypatch, ["0", "1"])
    _fail_history_for(harness, "0")
    spy = _CleanupSpy(harness)
    task = _Task({"0": _result(value=5.3), "1": _result(value=6.5)}, r2={"0": 0.99, "1": 0.99})

    with pytest.raises(TaskPersistenceError, match="recording its results failed"):
        harness.execute_batch(task)

    assert harness.history.last("1").status == TaskStatusModel.COMPLETED
    spy.assert_updated_after_history_failure()


def test_mux_member_history_failure_distributes_the_rest_and_keeps_the_deferred_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _mux_harness(monkeypatch)
    _fail_history_for(harness, "1", terminal_only=False)
    spy = _CleanupSpy(harness)
    task = _mux_task(_result(value=5.3), {"0": 0.1, "1": 0.99, "2": 0.99})

    # A persistence error reaches the caller unwrapped: it says the run measured.
    with pytest.raises(TaskPersistenceError, match="MUX member 1") as raised:
        harness.execute(task, "0")

    assert any("R² value too low" in note for note in getattr(raised.value, "__notes__", []))
    # Member 2 comes after the failed member and is still distributed and recorded.
    harness.assert_completed_with("2", 5.7)
    assert harness.history.last("2").status == TaskStatusModel.COMPLETED
    assert harness.history.last("0").status == TaskStatusModel.FAILED
    spy.assert_updated_after_history_failure()


def test_mux_member_without_postprocess_result_completes_without_outputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _mux_harness(monkeypatch)
    task = _mux_task(_result(value=5.3), {"0": 0.99, "1": 0.99, "2": 0.99})
    original = task.postprocess

    def postprocess(backend: object, qid: str, run_result: RunResult) -> PostProcessResult | None:
        return None if qid == "1" else original(backend, qid, run_result)

    task.postprocess = postprocess  # ty: ignore[invalid-assignment]

    harness.execute(task, "0")

    assert harness.task("1").status == TaskStatusModel.COMPLETED
    assert harness.task("1").output_parameters == {}
    assert harness.state.calib_data.qubit["1"][PARAM] == PRIOR
    harness.assert_completed_with("2", 5.7)


class _CancelledRun(_Task):
    """A task whose run is cancelled, as a Prefect timeout cancels it.

    ``on_run`` runs first, so storage can be broken after the start was recorded.
    """

    def __init__(self, on_run: Callable[[], None]) -> None:
        super().__init__({})
        self._on_run = on_run

    @override
    def run(self, _backend: object, _qid: str) -> RunResult:
        self._on_run()
        raise asyncio.CancelledError

    @override
    def run_batch(self, _backend: object, _qids: list[str]) -> RunResult:
        self._on_run()
        raise asyncio.CancelledError


def _fail_every_history_write(harness: _Harness) -> None:
    def save(task: BaseTaskResultModel, execution_model: object) -> None:
        raise RuntimeError(f"history store unavailable for {task.task_id}")

    harness.history.save = save


def _run(harness: _Harness, task: _Task, mode: str) -> None:
    if mode == "single":
        harness.execute(task, "0")
    else:
        harness.execute_batch(task)


@pytest.mark.parametrize("mode", ["single", "batch"])
def test_history_failure_in_cleanup_never_masks_a_cancellation(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    harness = _Harness(monkeypatch, ["0", "1"])
    spy = _CleanupSpy(harness)
    task = _CancelledRun(lambda: _fail_every_history_write(harness))

    with pytest.raises(asyncio.CancelledError) as raised:
        _run(harness, task, mode)

    assert any("history store unavailable" in note for note in raised.value.__notes__)
    spy.assert_updated_after_history_failure()


def test_history_failure_in_cleanup_never_masks_a_representative_r2_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _mux_harness(monkeypatch)
    _fail_history_for(harness, "0")
    task = _mux_task(_result(value=5.3), {"0": 0.1, "1": 0.99, "2": 0.99})

    with pytest.raises(ValueError, match="R² value too low") as raised:
        harness.execute(task, "0")

    assert any("history store unavailable" in note for note in raised.value.__notes__)
    harness.assert_completed_with("1", 6.5)
    harness.assert_completed_with("2", 5.7)


def test_batch_validation_failure_is_not_masked_by_a_cleanup_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _Harness(monkeypatch, ["0"])
    _fail_history_for(harness, "0")
    task = _Task({"0": _result(value=5.3)}, r2={"0": 0.99})

    def run_batch(_backend: object, _qids: list[str]) -> RunResult:
        raise ValueError("sweep window is empty")

    task.run_batch = run_batch

    with pytest.raises(ValueError, match="sweep window is empty"):
        harness.execute_batch(task)


def test_a_wrapped_database_error_is_not_a_qid_validation_failure() -> None:
    from pymongo.errors import OperationFailure

    from qdash.workflow.execution.task.errors import is_qid_validation_failure

    wrapped = ValueError("could not store the fit")
    wrapped.__cause__ = OperationFailure("write conflict")

    assert not is_qid_validation_failure(wrapped)
    assert is_qid_validation_failure(ValueError("R² value too low"))
    assert not is_qid_validation_failure(TaskPersistenceError("history lost"))


def test_batch_persistence_failure_outranks_an_earlier_unexpected_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pymongo.errors import OperationFailure

    from qdash.workflow.service._internal.execution.call_errors import aborts_batch_retry

    harness = _Harness(monkeypatch, ["0", "1", "2"])
    write = harness.db.apply_parameters

    def apply_parameters(target: Any, parameters: Any, _options: Any) -> Any:
        if target.qid == "1":
            raise OperationFailure("write conflict")
        return write(target, parameters, _options)

    harness.db.apply_parameters = apply_parameters
    task = _Task(
        {"0": KeyError("fit"), "1": _result(value=6.5), "2": _result(value=5.7)},
        r2={"0": 0.99, "1": 0.99, "2": 0.99},
    )

    with pytest.raises(TaskPersistenceError, match="write conflict") as raised:
        harness.execute_batch(task)

    assert raised.value.abort_batch_retry is True
    assert aborts_batch_retry(raised.value)
    assert isinstance(raised.value.__cause__, OperationFailure)
    assert harness.task("0").status == TaskStatusModel.FAILED
    harness.assert_failed_without_outputs("0")
    harness.assert_failed_without_outputs("1")
    harness.assert_completed_with("2", 5.7)
    assert harness.history.last("2").status == TaskStatusModel.COMPLETED


@pytest.mark.parametrize("history_fails", [True, False])
def test_active_error_after_the_measurement_forbids_a_retry_only_when_cleanup_failed(
    monkeypatch: pytest.MonkeyPatch, history_fails: bool
) -> None:
    from qdash.workflow.service._internal.execution.call_errors import aborts_batch_retry

    harness = _Harness(monkeypatch, ["0", "1"])
    if history_fails:
        _fail_history_for(harness, "1")

    def record_post_batch_run_parameters(_task: object, _runner: object, _qids: list[str]) -> None:
        raise KeyError("sweep")

    # Raised after the batch run returned, so the batch counts as measured.
    monkeypatch.setattr(
        harness.runner._parameter_resolver,
        "record_post_batch_run_parameters",
        record_post_batch_run_parameters,
    )
    task = _Task({"0": _result(value=5.3), "1": _result(value=6.5)}, r2={"0": 0.99, "1": 0.99})

    with pytest.raises(TaskExecutionError, match="'sweep'") as raised:
        harness.execute_batch(task)

    # The active error stays what the caller sees; the failed recording after the
    # measurement must still stop the call runner from measuring again.
    assert not isinstance(raised.value, TaskPersistenceError)
    assert isinstance(raised.value.__cause__, KeyError)
    assert aborts_batch_retry(raised.value) is history_fails


def test_qid_postprocess_error_with_a_failed_cleanup_raises_a_persistence_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qdash.workflow.service._internal.execution.call_errors import aborts_batch_retry

    harness = _Harness(monkeypatch, ["0", "1"])
    _fail_history_for(harness, "1")
    task = _Task({"0": KeyError("fig"), "1": _result(value=6.5)}, r2={"0": 0.99, "1": 0.99})

    with pytest.raises(TaskPersistenceError, match="recording its results failed") as raised:
        harness.execute_batch(task)

    assert aborts_batch_retry(raised.value)
    assert harness.task("0").status == TaskStatusModel.FAILED


def test_repeated_mux_attempt_without_run_parameters_clears_the_members_sweep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _mux_harness(monkeypatch)

    class _SweepOnceTask(_Task):
        sweep = True

        @override
        def resolve_run_parameters(self, _backend: object, _qid: str) -> None:
            from qdash.plugin_sdk import RunParameterModel

            self.run_parameters = (
                {"shots": RunParameterModel(value=2048, value_type="int")} if self.sweep else {}
            )

    task = _SweepOnceTask(
        {"0": _result(value=5.3), "1": _result(value=6.5), "2": _result(value=5.7)},
        r2={"0": 0.99, "1": 0.99, "2": 0.99},
        is_mux_level=True,
    )
    harness.execute(task, "0")
    assert harness.task("1").run_parameters["shots"]["value"] == 2048

    # The representative's next attempt records no sweep; its members copy that
    # empty record instead of keeping the previous attempt's sweep.
    task.sweep = False
    harness.task("0").run_parameters = {}
    harness.execute(task, "0")

    for qid in ("1", "2"):
        assert harness.task(qid).run_parameters == {}
        assert harness.history.last(qid).run_parameters == {}


@pytest.mark.parametrize("mode", ["single", "batch", "mux"])
def test_repeated_attempt_without_r2_clears_the_previous_r2(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    harness = _mux_harness(monkeypatch) if mode == "mux" else _Harness(monkeypatch, ["0"])
    results: dict[str, PostProcessResult | Exception] = {"0": _result(value=5.3)}
    if mode == "mux":
        results.update({"1": _result(value=6.5), "2": _result(value=5.7)})
    qids = list(results)
    task = _Task(results, r2=dict.fromkeys(qids, 0.99), is_mux_level=mode == "mux")
    run = harness.execute_batch if mode == "batch" else lambda t: harness.execute(t, "0")

    run(task)
    assert all(harness.task(qid).quality_metrics[QUALITY_METRIC_R2] == 0.99 for qid in qids)

    task._r2 = None
    run(task)

    for qid in qids:
        assert QUALITY_METRIC_R2 not in harness.task(qid).quality_metrics


def _fail_db_save_for(harness: _Harness, qid: str) -> None:
    from pymongo.errors import OperationFailure

    write = harness.db.apply_parameters

    def apply_parameters(target: Any, parameters: Any, _options: Any) -> Any:
        if target.qid == failing:
            raise OperationFailure("write conflict")
        return write(target, parameters, _options)

    failing = qid
    harness.db.apply_parameters = apply_parameters


def _assert_representative_kept(harness: _Harness, qid: str, value: float) -> None:
    """The representative's saved result is neither failed nor rolled back."""
    assert value != PRIOR.value
    harness.assert_completed_with(qid, value)
    assert harness.history.last(qid).status == TaskStatusModel.COMPLETED


def test_mux_member_persistence_failure_keeps_the_saved_representative(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pymongo.errors import OperationFailure

    from qdash.workflow.service._internal.execution.call_errors import aborts_batch_retry

    harness = _mux_harness(monkeypatch)
    _fail_db_save_for(harness, "1")
    task = _mux_task(_result(value=5.3), {"0": 0.99, "1": 0.99, "2": 0.99})

    with pytest.raises(TaskPersistenceError, match="MUX member 1") as raised:
        harness.execute(task, "0")

    assert aborts_batch_retry(raised.value) is True
    assert isinstance(raised.value.__cause__, OperationFailure)
    _assert_representative_kept(harness, "0", 5.3)
    harness.assert_failed_without_outputs("1")
    # Member 2 comes after the failed member and is still distributed and recorded.
    harness.assert_completed_with("2", 5.7)
    assert harness.history.last("2").status == TaskStatusModel.COMPLETED


def test_batch_mux_member_persistence_failure_still_postprocesses_later_muxes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qdash.workflow.service._internal.execution.call_errors import aborts_batch_retry

    qids = ["0", "1", "2", "4", "5", "6"]
    harness = _Harness(
        monkeypatch,
        qids,
        mux_mapping=MuxMapping.from_groups({0: ["0", "1", "2"], 1: ["4", "5", "6"]}),
    )
    _fail_db_save_for(harness, "1")
    values = {"0": 5.3, "1": 6.5, "2": 5.7, "4": 5.1, "5": 5.2, "6": 5.4}
    task = _Task(
        {qid: _result(value=value) for qid, value in values.items()},
        r2=dict.fromkeys(qids, 0.99),
        is_mux_level=True,
    )

    with pytest.raises(TaskPersistenceError) as raised:
        harness.runner.execute_batch(
            cast("Any", task),
            cast("Any", harness.backend),
            ["0", "4"],
            execution_record=harness.record,
            mux_fanout={"0": ["1", "2"], "4": ["5", "6"]},
        )

    assert aborts_batch_retry(raised.value) is True
    _assert_representative_kept(harness, "0", 5.3)
    harness.assert_failed_without_outputs("1")
    harness.assert_completed_with("2", 5.7)
    # The next measured MUX is not skipped by the first MUX's storage failure.
    _assert_representative_kept(harness, "4", 5.1)
    for qid in ("5", "6"):
        harness.assert_completed_with(qid, values[qid])
        assert harness.history.last(qid).status == TaskStatusModel.COMPLETED


def test_a_persistence_error_forbids_a_retry_without_ending_the_batch() -> None:
    from qdash.workflow.execution.task.errors import (
        aborts_batch_retry,
        ends_batch,
        is_persistence_failure,
    )

    persistence = TaskPersistenceError("history lost")
    assert is_persistence_failure(persistence)
    assert aborts_batch_retry(persistence)
    assert not ends_batch(persistence)

    assert ends_batch(_HardwareStateUnknown("port not restored"))

    for cause in (asyncio.CancelledError(), _HardwareStateUnknown("port not restored")):
        chained = TaskPersistenceError("history lost")
        chained.__cause__ = cause
        assert ends_batch(chained)


def test_a_repeated_run_that_fails_to_start_is_recorded_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _Harness(monkeypatch, ["0"])
    task = _Task({"0": _result(value=5.3)}, r2={"0": 0.99})
    harness.execute(task, "0")
    harness.assert_completed_with("0", 5.3)

    def start_task(_self: object, _task_name: str, _task_type: str, _qid: str) -> None:
        raise RuntimeError("state store unavailable")

    # Fails before the status leaves the first run's COMPLETED.
    monkeypatch.setattr(type(harness.state), "start_task", start_task)

    with pytest.raises(TaskExecutionError, match="state store unavailable"):
        harness.execute(task, "0")

    assert harness.task("0").status == TaskStatusModel.FAILED
    assert harness.task("0").output_parameters == {}
    assert harness.history.last("0").status == TaskStatusModel.FAILED
