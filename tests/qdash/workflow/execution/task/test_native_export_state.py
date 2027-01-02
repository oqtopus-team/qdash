"""The durable record of whether published values reached a backend's native parameters."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar, cast

import pytest

from qdash.datamodel.execution import ExecutionModel, ExecutionStatusModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.task import (
    CouplingTaskModel,
    NativeExportRecord,
    NativeExportStatus,
    QubitTaskModel,
    TaskStatusModel,
)
from qdash.plugin_sdk import (
    ParameterExportCapability,
    ParameterModel,
    ParamsApplyRecord,
    ParamsFieldUndo,
    ParamsFileUndo,
    ParamsRollbackResult,
    ParamsUpdater,
    VerifiedParamsUpdater,
)
from qdash.repository.calibration_state import CalibrationTarget
from qdash.repository.inmemory import InMemoryTaskResultHistoryRepository
from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.execution.task.results.native_export import (
    export_current,
    export_parameters,
    undo_export,
)
from qdash.workflow.execution.task.results.result_saver import (
    BACKEND_PARAMS_EXPORT_FAILED,
    ResultSaver,
)
from tests.qdash.workflow.execution.task.export_fakes import (
    TARGET,
    MinimalUpdater,
    VerifiedUpdater,
    calibration_store,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from qdash.datamodel.task import BaseTaskResultModel
    from qdash.repository.calibration_state import InMemoryCalibrationStateStore
    from qdash.workflow.execution.record.record import ExecutionRecord

S = NativeExportStatus
RECORD = cast(
    "ExecutionRecord",
    SimpleNamespace(execution_id="exec-1", chip_id="chip-1", project_id="proj-1"),
)


class _Task:
    output_spec: ClassVar[dict[str, Any]] = {}

    def __init__(self, task_type: str = "qubit") -> None:
        self._task_type = task_type

    def get_name(self) -> str:
        return "CheckQubit"

    def get_task_type(self) -> str:
        return self._task_type

    def is_qubit_task(self) -> bool:
        return self._task_type == "qubit"

    def is_coupling_task(self) -> bool:
        return self._task_type == "coupling"


class _Backend:
    """A backend whose only capability is the exporter ``create`` returns, if any."""

    name = "fake"

    def __init__(self, create: Callable[[], ParamsUpdater | None] | None = None) -> None:
        self._create = create

    def accepts_task(self, _task: object) -> bool:
        return True

    def get_capability(self, capability_type: type) -> object | None:
        if capability_type is not ParameterExportCapability or self._create is None:
            return None
        create = self._create
        return SimpleNamespace(create_params_updater=lambda _chip_id=None: create())


def _model(values: dict[str, float | None], task_type: str = "qubit") -> BaseTaskResultModel:
    outputs = {
        name: ParameterModel(value=value, unit="GHz", execution_id="exec-1", task_id="task-1")
        for name, value in values.items()
    }
    model_type = QubitTaskModel if task_type == "qubit" else CouplingTaskModel
    return model_type(
        task_id="task-1",
        name="CheckQubit",
        qid="1" if task_type == "qubit" else "1-2",
        status=TaskStatusModel.RUNNING,
        output_parameters=outputs,
    )


def _save(
    model: BaseTaskResultModel,
    backend: _Backend,
    store: InMemoryCalibrationStateStore | None = None,
    *,
    task_type: str = "qubit",
    qid: str = "1",
    **options: Any,
) -> NativeExportRecord:
    state = SimpleNamespace(get_task=lambda *_args: model)
    saver = ResultSaver(
        cast("Any", state),
        "alice",
        "/tmp/calib",
        "tm-1",
        calibration_state=store or calibration_store(),
        **options,
    )
    saver.save(cast("Any", _Task(task_type)), RECORD, qid, cast("Any", backend))
    assert model.native_export is not None
    return model.native_export


def _statuses(record: NativeExportRecord) -> dict[str, NativeExportStatus]:
    return {item.parameter_name: item.status for item in record.parameter_outcomes}


def _unavailable() -> ParamsUpdater | None:
    raise RuntimeError("no parameter directory at https://bot:hunter2pw@git.example/config")


def test_the_undo_of_an_export_is_handed_over_as_it_is_made() -> None:
    updater, undos = VerifiedUpdater(), []
    updater.native = {"a": 4.0}
    model = _model({"a": 5.0, "b": 6.0})
    saver = ResultSaver(
        cast("Any", SimpleNamespace(get_task=lambda *_args: model)),
        "alice",
        "/tmp/calib",
        "tm-1",
        calibration_state=calibration_store(),
    )
    backend = cast("Any", _Backend(lambda: updater))
    saver.save(cast("Any", _Task()), RECORD, "1", backend, on_export=undos.append)

    assert updater.native == {"a": 5.0, "b": 6.0}
    (undo,) = undos
    values = {"a": {"value": 5.0}, "b": {"value": 6.0}}
    assert undo_export(updater, undo, values, {}, {}) == ({"a.yaml": {"a"}, "b.yaml": {"b"}}, None)
    assert updater.native == {"a": 4.0}


def test_an_export_that_wrote_nothing_or_cannot_undo_has_no_undo() -> None:
    held, minimal = VerifiedUpdater(), MinimalUpdater()
    held.native = {"a": 5.0}
    for updater in (held, minimal):
        result = export_parameters(updater, "1", {"a": {"value": 5.0}}, verify_first=True)
        assert result.status == S.COMPLETED
        assert result.apply_record is None


def test_an_export_that_failed_part_way_can_be_undone() -> None:
    updater = VerifiedUpdater()
    updater.fail_at = "b"
    values = {"a": {"value": 5.0}, "b": {"value": 6.0}}

    result = export_parameters(updater, "1", values)

    assert result.status == S.FAILED and updater.native == {"a": 5.0}
    assert result.apply_record is not None
    assert undo_export(updater, result.apply_record, values, {}, {})[1] is None
    assert updater.native == {}


def test_an_export_that_followed_a_newer_value_is_undone_to_what_was_there_before() -> None:
    updater = VerifiedUpdater()
    updater.native = {"a": 4.0}
    newer = {"a": {"value": 9.0, "task_id": "t2"}}

    result, replaced = export_current(
        updater, "1", {"a": {"value": 5.0, "task_id": "t1"}}, read=lambda _names: newer
    )

    assert replaced == {"a"} and updater.native == {"a": 9.0}
    assert result.apply_record is not None
    assert undo_export(updater, result.apply_record, newer, {}, {})[1] is None
    assert updater.native == {"a": 4.0}


def test_only_the_files_of_removed_parameters_are_undone() -> None:
    updater = VerifiedUpdater()
    values = {"a": {"value": 5.0}, "b": {"value": 6.0}}
    record = export_parameters(updater, "1", values).apply_record
    assert record is not None

    assert undo_export(updater, record, {"a": values["a"]}, {}, {"b": values["b"]})[1] is None

    assert updater.native == {"b": 6.0}


def test_a_file_that_also_holds_a_kept_parameter_is_left_and_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    updater = VerifiedUpdater()
    values = {"a": {"value": 5.0}, "b": {"value": 6.0}}
    record = export_parameters(updater, "1", values).apply_record
    assert record is not None
    monkeypatch.setattr(updater, "target_files", lambda _parameters: {"a.yaml", "b.yaml"})

    files, left = undo_export(updater, record, {"a": values["a"]}, {}, {"b": values["b"]})

    assert files == {} and left is not None and "a.yaml: also holds parameters" in left
    assert updater.native == {"a": 5.0, "b": 6.0}


def test_a_file_with_parameters_to_restore_and_to_remove_is_left_and_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    updater = VerifiedUpdater()
    updater.native = {"a": 4.0, "b": 4.0}
    values = {"a": {"value": 5.0}, "b": {"value": 6.0}}
    record = export_parameters(updater, "1", values).apply_record
    assert record is not None
    a, b = {"a": values["a"]}, {"b": values["b"]}

    with monkeypatch.context() as patched:
        patched.setattr(updater, "target_files", lambda _parameters: {"a.yaml", "b.yaml"})
        files, left = undo_export(updater, record, a, b, {})
    assert files == {} and left is not None and "a.yaml: holds both parameters" in left
    assert updater.native == {"a": 5.0, "b": 6.0}

    assert undo_export(updater, record, a, b, {}) == ({"a.yaml": {"a"}, "b.yaml": {"b"}}, None)
    assert updater.native == {"a": 4.0}


def test_removing_a_field_lets_the_exporter_take_back_what_else_it_added(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    updater = VerifiedUpdater()
    undo = ParamsFileUndo(
        existed=True,
        previous_data={"a": 4.0, "other": 1.0},
        fields={"a": ParamsFieldUndo(had_value=True, previous=4.0, written=5.0)},
        added_unit="ns",
    )
    asked: list[ParamsApplyRecord] = []

    def rollback(record: ParamsApplyRecord) -> ParamsRollbackResult:
        asked.append(record)
        return ParamsRollbackResult(restored=("a.yaml:a",), removed_files=(), conflicts=())

    monkeypatch.setattr(updater, "rollback", rollback)

    result = undo_export(
        updater, ParamsApplyRecord({"a.yaml": undo}), {}, {"a": {"value": 5.0}}, {}
    )

    assert result == ({"a.yaml": {"a"}}, None)
    # An exporter removes the unit it added only once the file holds ``previous_data`` again.
    removal = replace(
        undo,
        previous_data={"other": 1.0},
        fields={"a": ParamsFieldUndo(had_value=False, previous=None, written=5.0)},
    )
    assert asked == [ParamsApplyRecord({"a.yaml": removal})]


def test_a_recorded_file_no_parameter_maps_to_is_named_while_the_others_are_undone() -> None:
    updater = VerifiedUpdater()
    values = {"a": {"value": 5.0}, "b": {"value": 6.0}}
    record = export_parameters(updater, "1", values).apply_record
    assert record is not None
    updater.unmapped = {"b"}

    files, left = undo_export(updater, record, values, {}, {})

    assert files == {"a.yaml": {"a"}}
    assert left == "b.yaml: none of the exported parameters maps to this file any more"
    assert updater.native == {"b": 6.0}


def test_fakes_match_the_sdk_contracts() -> None:
    assert isinstance(VerifiedUpdater(), VerifiedParamsUpdater)
    assert isinstance(MinimalUpdater(), ParamsUpdater)
    assert not isinstance(MinimalUpdater(), VerifiedParamsUpdater)


def test_verified_export_records_the_published_versions_and_files() -> None:
    model = _model({"a": 5.0, "b": 0.0})
    updater = VerifiedUpdater()

    record = _save(model, _Backend(lambda: updater))

    assert record.status == S.COMPLETED
    assert record.verified is True
    assert (record.backend, record.chip_id, record.qid) == ("fake", "chip-1", "1")
    assert record.target_type == "qubit"
    assert record.published_parameters == ["a", "b"]
    assert record.parameter_versions["a"]["value"] == 5.0
    assert record.parameter_versions["a"]["task_id"] == "task-1"
    assert record.changed_files == record.verified_files == ["a.yaml", "b.yaml"]
    assert _statuses(record) == {"a": S.COMPLETED, "b": S.COMPLETED}
    assert record.attempts == 1
    assert record.error is None
    assert record.updated_at is not None
    # A measured zero is a value.
    assert updater.native == {"a": 5.0, "b": 0.0}
    assert model.warnings == []


def test_exporter_creation_failure_keeps_the_database_write() -> None:
    model = _model({"a": 5.0})
    store = calibration_store()

    record = _save(model, _Backend(_unavailable), store)

    stored = store.read_parameters(TARGET)
    assert stored is not None
    assert stored["a"]["value"] == 5.0
    assert model.output_parameters["a"]["database_updated"] is True
    assert model.status == TaskStatusModel.RUNNING
    assert record.status == S.FAILED
    assert record.attempts == 1
    assert record.verified is False
    [warning] = model.warnings
    assert warning.code == BACKEND_PARAMS_EXPORT_FAILED
    for text in (record.error, warning.message):
        assert text is not None
        assert "RuntimeError: no parameter directory" in text
        assert "hunter2pw" not in text


def test_mapping_failure_is_inside_the_export_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    updater = VerifiedUpdater()

    def broken(_parameters: object) -> set[str]:
        raise ValueError("parameter_file_map must be a mapping")

    monkeypatch.setattr(updater, "target_files", broken)

    record = _save(_model({"a": 5.0}), _Backend(lambda: updater))

    assert record.status == S.FAILED
    assert record.error == "ValueError: parameter_file_map must be a mapping"
    assert updater.writes == []


def test_failed_write_names_the_parameters_that_landed() -> None:
    model = _model({"a": 5.0, "b": 6.0})
    updater = VerifiedUpdater()
    updater.fail_at = "b"

    record = _save(model, _Backend(lambda: updater))

    assert record.status == S.FAILED
    assert record.error == "OSError: disk full while writing b.yaml"
    assert _statuses(record) == {"a": S.COMPLETED, "b": S.FAILED}
    assert record.verified_files == ["a.yaml"]
    assert record.verified is False
    assert model.output_parameters["b"]["database_updated"] is True
    assert [warning.code for warning in model.warnings] == [BACKEND_PARAMS_EXPORT_FAILED]


@pytest.mark.parametrize(
    ("lost", "status", "verified_files"),
    [({"b"}, S.PARTIAL, ["a.yaml"]), ({"a", "b"}, S.FAILED, [])],
)
def test_verification_mismatch(
    lost: set[str], status: NativeExportStatus, verified_files: list[str]
) -> None:
    model = _model({"a": 5.0, "b": 6.0})
    updater = VerifiedUpdater()
    updater.lost = lost

    record = _save(model, _Backend(lambda: updater))

    assert record.status == status
    assert record.verified is False
    assert record.verified_files == verified_files
    assert record.error is not None
    assert "Verification did not cover the target files" in record.error
    assert [warning.code for warning in model.warnings] == [BACKEND_PARAMS_EXPORT_FAILED]


def test_unmapped_outputs_are_not_a_successful_export() -> None:
    model = _model({"a": 5.0, "b": 6.0})
    updater = VerifiedUpdater(unmapped={"a", "b"})

    record = _save(model, _Backend(lambda: updater))

    assert record.status == S.NOT_APPLICABLE
    assert record.unmapped_parameters == ["a", "b"]
    assert record.verified is False
    assert record.attempts == 0
    assert updater.writes == []
    assert model.warnings == []


def test_partly_mapped_outputs_are_partial_without_a_warning() -> None:
    model = _model({"a": 5.0, "b": 6.0})
    updater = VerifiedUpdater(unmapped={"b"})

    record = _save(model, _Backend(lambda: updater))

    assert record.status == S.PARTIAL
    assert record.verified is True
    assert record.unmapped_parameters == ["b"]
    assert _statuses(record) == {"a": S.COMPLETED, "b": S.NOT_APPLICABLE}
    assert updater.writes == [{"a": 5.0}]
    assert model.warnings == []


def test_missing_measurement_is_left_out_of_the_export() -> None:
    updater = VerifiedUpdater()

    record = _save(_model({"a": 5.0, "b": None}), _Backend(lambda: updater))

    assert record.status == S.PARTIAL
    assert _statuses(record) == {"a": S.COMPLETED, "b": S.NOT_APPLICABLE}
    assert record.unmapped_parameters == []
    assert updater.writes == [{"a": 5.0}]


def test_unverifiable_exporter_never_claims_verification() -> None:
    updater = MinimalUpdater()

    record = _save(_model({"a": 5.0}), _Backend(lambda: updater))

    assert record.status == S.COMPLETED
    assert record.verified is False
    assert record.changed_files == record.verified_files == []
    assert updater.native == {"a": 5.0}


def test_unverifiable_exporter_failure_leaves_its_effect_unknown() -> None:
    updater = MinimalUpdater()
    updater.error = OSError("device busy")

    record = _save(_model({"a": 5.0}), _Backend(lambda: updater))

    assert record.status == S.FAILED
    assert _statuses(record) == {"a": S.UNKNOWN}


@pytest.mark.parametrize("backend", [_Backend(), _Backend(lambda: None)])
def test_backend_without_an_exporter(backend: _Backend) -> None:
    model = _model({"a": 5.0})

    record = _save(model, backend)

    assert record.status == S.NOT_APPLICABLE
    assert record.published_parameters == ["a"]
    assert record.attempts == 0
    assert model.output_parameters["a"]["database_updated"] is True


def test_staged_outputs_are_never_offered_for_export() -> None:
    model = _model({"a": 5.0})
    updater = VerifiedUpdater()

    record = _save(model, _Backend(lambda: updater), update_calibration_parameters=False)

    assert record.status == S.NOT_APPLICABLE
    assert record.published_parameters == []
    assert record.parameter_versions == {}
    assert model.output_parameters["a"]["database_updated"] is False
    assert updater.writes == []


def test_result_without_outputs() -> None:
    record = _save(_model({}), _Backend(VerifiedUpdater))

    assert record.status == S.NOT_APPLICABLE
    assert record.published_parameters == []


def test_coupling_outputs_are_published_but_not_exported() -> None:
    store = calibration_store()
    store.seed(CalibrationTarget("proj-1", "chip-1", "1-2", "coupling"), {})
    updater = VerifiedUpdater()

    record = _save(
        _model({"g": 0.03}, "coupling"),
        _Backend(lambda: updater),
        store,
        task_type="coupling",
        qid="1-2",
    )

    assert record.status == S.NOT_APPLICABLE
    assert record.target_type == "coupling"
    assert record.published_parameters == ["g"]
    assert updater.writes == []


def _execution_model() -> ExecutionModel:
    return ExecutionModel(
        project_id="proj-1",
        username="alice",
        name="run",
        execution_id="exec-1",
        chip_id="chip-1",
        calib_data_path="/tmp/calib",
        tags=[],
        note={},
        status=ExecutionStatusModel.RUNNING,
        start_at=None,
        end_at=None,
        elapsed_time=None,
        message="",
        system_info=SystemInfoModel(),
    )


@pytest.mark.parametrize("already_recorded", [True, False], ids=["measured-qid", "mux-member"])
@pytest.mark.parametrize("error", [KeyboardInterrupt(), SystemExit()])
def test_interruption_before_the_export_ends_leaves_a_pending_record(
    already_recorded: bool, error: BaseException
) -> None:
    history = InMemoryTaskResultHistoryRepository()
    recorder = TaskHistoryRecorder(
        task_result_history_repo=cast("Any", history), chip_history_repo=cast("Any", object())
    )
    model = _model({"a": 5.0})
    if already_recorded:
        history.save(
            model.model_copy(update={"output_parameters": {}, "output_parameter_names": []}),
            _execution_model(),
        )
    updater = VerifiedUpdater()
    updater.error = error
    store = calibration_store()

    with pytest.raises(type(error)):
        _save(
            model,
            _Backend(lambda: updater),
            store,
            export_checkpoint=lambda task, _record, expected: recorder.checkpoint_native_export(
                task, _execution_model(), expected
            ),
        )

    stored = store.read_parameters(TARGET)
    assert stored is not None
    assert stored["a"]["value"] == 5.0
    [entry] = history.list_pending_native_exports(project_id="proj-1")
    assert entry.native_export is not None
    assert entry.native_export.status == S.PENDING
    assert entry.native_export.published_parameters == ["a"]
    # A run that never ended must not report outputs.
    assert entry.output_parameters == {}


def test_checkpoints_show_pending_before_the_exporter_is_created() -> None:
    seen: list[tuple[str, NativeExportStatus]] = []
    model = _model({"a": 5.0})

    def create() -> ParamsUpdater:
        seen.append(("create", S.UNKNOWN))
        return VerifiedUpdater()

    def checkpoint(task: BaseTaskResultModel, _record: object, _expected: object) -> bool:
        assert task.native_export is not None
        seen.append(("checkpoint", task.native_export.status))
        return True

    _save(model, _Backend(create), export_checkpoint=checkpoint)

    assert seen == [
        ("checkpoint", S.PENDING),
        ("create", S.UNKNOWN),
        # The claim is renewed for the write.
        ("checkpoint", S.PENDING),
        ("checkpoint", S.COMPLETED),
    ]


def test_results_recorded_before_native_exports_stay_readable() -> None:
    data = _model({"a": 5.0}).model_dump()
    del data["native_export"]

    assert QubitTaskModel.model_validate(data).native_export is None
