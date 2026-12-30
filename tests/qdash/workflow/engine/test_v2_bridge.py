"""The V2 persistence bridge: mandatory persistence through the calibration state store and
task history, best-effort failure records and quarantine notes, restart recovery, and
sessions, with in-memory repositories (and the real Qubex emulator when installed)."""

from __future__ import annotations

import logging
import math
import re
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar

import numpy as np
import pytest
from typing_extensions import override

from qdash.datamodel.task import (
    BaseTaskResultModel,
    CouplingTaskModel,
    QubitTaskModel,
    TaskStatusModel,
)
from qdash.plugin_sdk import (
    BaseBackend,
    CalibrationNoteCapability,
    FigureArtifact,
    InputParameterSpec,
    OutputParameterSpec,
    ParameterExportCapability,
    PostProcessResult,
    RunResult,
)
from qdash.plugin_sdk.wiring import wiring_rows_to_ir
from qdash.repository import FilesystemCalibDataSaver
from qdash.repository.calibration_state import (
    CalibrationTarget,
    CalibrationWriteOptions,
    InMemoryCalibrationStateStore,
)
from qdash.repository.calibration_state._atomic import _settled
from qdash.repository.filesystem import FIGURE_SAVE_FAILED, RAW_DATA_SAVE_FAILED
from qdash.repository.inmemory.chip_history import InMemoryChipHistoryRepository
from qdash.repository.inmemory.execution import InMemoryExecutionRepository
from qdash.repository.inmemory.task_result_history import InMemoryTaskResultHistoryRepository
from qdash.repository.provenance import ProvenanceRelationType
from qdash.workflow.engine.execution.record import ExecutionRecord
from qdash.workflow.engine.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.engine.task.results.provenance_recorder import ProvenanceRecorder
from qdash.workflow.engine.task.results.result_saver import BACKEND_PARAMS_EXPORT_FAILED
from qdash.workflow.engine.v2_bridge import (
    CALIBRATION_NOTE_FAILED,
    CALIBRATION_SETTLE_FAILED,
    CALIBRATION_SUPERSEDED,
    QUARANTINE_NOTE_KEY,
    V2_STORE_NOT_UPDATED,
    HistoryTaskResultProvider,
    QDashRunObserver,
    V2ExecutionSession,
    _relevant_reads,
    run_v2_execution,
    seed_store_from_chip,
)
from qdash.workflow.v2 import (
    CalibrationPlan,
    Device,
    Engine,
    HardwareProfile,
    PlanBuilder,
    TaskCall,
    TaskRun,
    plan_from_calls,
    task_spec_from_base_task,
)

from ..v2.test_publication_and_commit_sink import CW, ChecksProvenance, Publishing
from ..v2.test_runner import (
    FREQ,
    QID_TO_MUX,
    REGISTRY,
    ROWS,
    CheckFreq,
    FakeBackend,
    FakeModes,
    FakeTask,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

    from qdash.datamodel.execution import ExecutionModel
    from qdash.plugin_sdk import ParamsUpdater, TaskDescriptorProtocol
    from qdash.repository.calibration_state import CalibrationWriteResult
    from qdash.workflow.v2 import RunSummary
    from qdash.workflow.v2.model import ParamKey

PROJECT, CHIP, USER = "proj", "chip", "alice"
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class History(InMemoryTaskResultHistoryRepository):
    """Keeps every saved task model whole; ``fail`` refuses chosen saves."""

    def __init__(self, fail: Callable[[BaseTaskResultModel], bool] | None = None) -> None:
        super().__init__()
        self.tasks: list[QubitTaskModel | CouplingTaskModel] = []
        self.fail = fail

    @override
    def save(self, task: BaseTaskResultModel, execution_model: ExecutionModel) -> None:
        if self.fail is not None and self.fail(task):
            raise ConnectionError("history database is down")
        super().save(task, execution_model)
        assert isinstance(task, QubitTaskModel | CouplingTaskModel)
        self.tasks.append(task.model_copy(deep=True))

    def set_source_task_id(
        self, *, project_id: str | None, task_id: str, source_task_id: str
    ) -> None:
        """Not needed by V2 runs."""

    def find_by_task_id(self, *, project_id: str, task_id: str) -> Any:
        found = [t for t in self.tasks if t.task_id == task_id and t.project_id == project_id]
        return found[-1] if found else None

    def by_name(self, name: str) -> list[QubitTaskModel | CouplingTaskModel]:
        return [t for t in self.tasks if t.name == name]


def entity(parameter_name: str, qid: str) -> str:
    return f"{parameter_name}@{qid}"


@dataclass
class Provenance:
    """In-memory PROV-DM repositories that record what the recorder creates."""

    activities: list[dict[str, Any]] = field(default_factory=list)
    versions: list[dict[str, Any]] = field(default_factory=list)
    relations: list[dict[str, Any]] = field(default_factory=list)

    def create_activity(self, **kwargs: Any) -> Any:
        self.activities.append(kwargs)

    def create_version(self, **kwargs: Any) -> Any:
        self.versions.append(kwargs)
        return SimpleNamespace(entity_id=entity(kwargs["parameter_name"], kwargs["qid"]))

    def get_current(
        self, project_id: str, parameter_name: str, qid: str, chip_id: str | None = None
    ) -> Any:
        found = [
            v for v in self.versions if (v["parameter_name"], v["qid"]) == (parameter_name, qid)
        ]
        return SimpleNamespace(entity_id=entity(parameter_name, qid)) if found else None

    def get_by_entity_id(self, entity_id: str) -> Any:
        return None

    def create_relation(self, **kwargs: Any) -> Any:
        self.relations.append(kwargs)

    def recorder(self) -> ProvenanceRecorder:
        return ProvenanceRecorder(
            parameter_version_repo=self, provenance_relation_repo=self, activity_repo=self
        )


def recorder(history: History, provenance: Provenance | None = None) -> TaskHistoryRecorder:
    return TaskHistoryRecorder(
        task_result_history_repo=history,
        chip_history_repo=InMemoryChipHistoryRepository(),
        provenance_recorder=provenance.recorder() if provenance is not None else None,
    )


class WithArtifacts(CheckFreq):
    """CheckFreq that also returns a figure and raw data."""

    name = "WithArtifacts"

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(
            outputs={FREQ: run_result.raw_result},
            figures=[FigureArtifact.from_plotly_json({"data": [], "layout": {}})],
            raw_data=[np.array([1.0, 2.0])],
            quality_metrics={"r2": 0.99},
        )


TASKS = {
    **REGISTRY,
    "WithArtifacts": WithArtifacts,
    "Publishing": Publishing,
    "ChecksProvenance": ChecksProvenance,
}


class BrokenSaver(FilesystemCalibDataSaver):
    @override
    def save_figures(
        self,
        figures: Sequence[Any],
        task_name: str,
        task_type: str,
        qid: str,
        output_dir: str | None = None,
        warnings: list[Any] | None = None,
    ) -> tuple[list[str], list[str]]:
        raise OSError("disk full")

    @override
    def save_raw_data(
        self,
        raw_data: Sequence[Any],
        task_name: str,
        task_type: str,
        qid: str,
        output_dir: str | None = None,
        saved: list[str] | None = None,
    ) -> list[str]:
        raise OSError("disk full")


class CountingStore(InMemoryCalibrationStateStore):
    """Counts writes; ``refuse`` makes the write to one target fail."""

    def __init__(self, refuse: str | None = None) -> None:
        super().__init__()
        self.refuse = refuse
        self.writes: list[tuple[str, tuple[str, ...]]] = []

    @override
    def apply_parameters(
        self,
        target: CalibrationTarget,
        parameters: Mapping[str, Any],
        options: CalibrationWriteOptions,
    ) -> CalibrationWriteResult:
        if target.qid == self.refuse and options.expected_parameters is None:
            raise ValueError(f"store refused {target.qid}")
        self.writes.append((target.qid, tuple(parameters)))
        return super().apply_parameters(target, parameters, options)


def calibration(
    store: InMemoryCalibrationStateStore | None = None,
    *,
    coupling: dict[str, Any] | None = None,
    **qubits: Any,
) -> InMemoryCalibrationStateStore:
    """Qubits 0-3 (each ``q<n>=frequency`` or ``q<n>={...}``) and coupling ``0-1``."""
    store = store if store is not None else InMemoryCalibrationStateStore()
    for qid in ("0", "1", "2", "3"):
        given = qubits.get(f"q{qid}")
        if isinstance(given, dict):
            data = given
        elif given is not None:
            # The fake tasks declare their frequency without a unit.
            data = {FREQ: {"value": given, "unit": ""}}
        else:
            data = {}
        store.seed(CalibrationTarget(PROJECT, CHIP, qid, "qubit"), data)
    if coupling is not None:
        store.seed(CalibrationTarget(PROJECT, CHIP, "0-1", "coupling"), coupling)
    return store


def stored(store: InMemoryCalibrationStateStore, qid: str, kind: Any = "qubit") -> dict[str, Any]:
    return store.read_parameters(CalibrationTarget(PROJECT, CHIP, qid, kind)) or {}


def execution(
    execution_id: str = "20261230-001",
    *,
    project_id: str | None = PROJECT,
    repository: InMemoryExecutionRepository | None = None,
) -> ExecutionRecord:
    record = ExecutionRecord.create(
        username=USER,
        execution_id=execution_id,
        calib_data_path="/tmp/unused",
        chip_id=CHIP,
        project_id=project_id,
        repository=repository or InMemoryExecutionRepository(),
    )
    record.save()
    return record


def plan_of(*steps: tuple[str, list[str], list[TaskCall]]) -> CalibrationPlan:
    builder = PlanBuilder("bridge")
    names = {call.name for _step, _targets, calls in steps for call in calls}
    for step, targets, calls in steps:
        if any("-" in t for t in targets):
            builder.add_2q(step, targets, calls)
        else:
            builder.add_1q(step, targets, calls)
    return builder.build({name: task_spec_from_base_task(TASKS[name]) for name in names})


def session(
    store: InMemoryCalibrationStateStore,
    history: History,
    *,
    backend: FakeBackend | None = None,
    provenance: Provenance | None = None,
    **kwargs: Any,
) -> V2ExecutionSession:
    return V2ExecutionSession(
        backend or FakeBackend(),
        state_store=store,
        history=recorder(history, provenance),
        username=USER,
        chip_id=CHIP,
        qid_to_mux=QID_TO_MUX,
        task_registry=TASKS,
        **kwargs,
    )


def run(
    plan: CalibrationPlan,
    store: InMemoryCalibrationStateStore,
    history: History,
    record: ExecutionRecord | None = None,
    **kwargs: Any,
) -> tuple[RunSummary, V2ExecutionSession]:
    running = session(store, history, **kwargs)
    return running.run(plan, execution_record=record or execution()), running


def test_a_persisted_run_shares_one_uuid_across_every_store(tmp_path: Path):
    store, history, provenance = calibration(q0=5.0, q1=4.5, coupling={}), History(), Provenance()
    record = execution()
    plan = plan_of(
        ("freq", ["0", "1"], [TaskCall("WithArtifacts")]),
        ("cr", ["0-1"], [TaskCall("CheckCR")]),
    )
    summary, running = run(
        plan,
        store,
        history,
        record,
        provenance=provenance,
        data_saver=FilesystemCalibDataSaver(str(tmp_path)),
    )
    assert summary.status_counts == {"committed": 3}
    assert summary.observer_errors == ()
    first = next(t for t in history.by_name("WithArtifacts") if t.qid == "0")
    assert first.status == TaskStatusModel.COMPLETED
    assert UUID.match(first.task_id)
    assert first.figure_path or first.json_figure_path
    assert first.raw_data_path and first.quality_metrics == {"r2": 0.99}
    assert first.input_parameters[FREQ]["value"] == 5.0
    assert first.start_at is not None and first.elapsed_time is not None
    in_v2 = running.runner.store.current(("0", FREQ))
    assert in_v2 is not None and in_v2.task_id == first.task_id
    assert stored(store, "0")[FREQ]["task_id"] == first.task_id
    assert stored(store, "0")[FREQ]["execution_id"] == record.execution_id
    assert {a["task_id"] for a in provenance.activities} == {t.task_id for t in history.tasks}
    assert {(v["parameter_name"], v["qid"], v["task_id"]) for v in provenance.versions} >= {
        (FREQ, "0", first.task_id)
    }
    (cr,) = history.by_name("CheckCR")
    assert stored(store, "0-1", "coupling")["cr_amplitude"]["value"] == 0.5
    assert stored(store, "0")["control_shift"]["value"] == 0.5
    assert stored(store, "0")["control_shift"]["task_id"] == cr.task_id
    assert ("control_shift", "0", cr.task_id) in {
        (v["parameter_name"], v["qid"], v["task_id"]) for v in provenance.versions
    }
    calib = record.calib_data
    assert calib.qubit["1"][FREQ].value == 4.5
    assert calib.qubit["0"]["control_shift"].value == 0.5
    assert calib.coupling["0-1"]["cr_amplitude"].value == 0.5


def test_outputs_carry_v1_database_update_metadata():
    store, history = calibration(q0=5.0, coupling={}), History()
    summary, _ = run(
        plan_of(
            ("freq", ["0"], [TaskCall("CheckFreq", run={"detuning": 0.5})]),
            ("cr", ["0-1"], [TaskCall("CheckCR")]),
        ),
        store,
        history,
    )
    assert summary.status_counts == {"committed": 2}
    (freq,) = history.by_name("CheckFreq")
    assert freq.output_parameters[FREQ]["database_updated"] is True
    assert freq.output_parameters[FREQ]["previous_database_value"] == 5.0
    assert freq.output_parameters[FREQ]["database_updates"] == [
        {"parameter_name": FREQ, "previous_value": 5.0, "updated_value": 5.5, "updated": True}
    ]
    (cr,) = history.by_name("CheckCR")
    shift = cr.output_parameters["control_shift"]
    assert shift["database_updated"] is True and shift["previous_database_value"] is None
    assert shift["database_updates"] == [
        {"parameter_name": "control_shift", "previous_value": None, "updated_value": 0.5,
         "updated": True}
    ]  # fmt: skip


def test_publish_targets_write_every_published_name():
    store, history = (
        calibration(q0={FREQ: {"value": 5.0, "unit": ""}, CW: {"value": 4.0}}),
        History(),
    )
    summary, _ = run(plan_of(("pub", ["0"], [TaskCall("Publishing")])), store, history)
    assert summary.status_counts == {"committed": 1}
    assert stored(store, "0")[FREQ]["value"] == stored(store, "0")[CW]["value"] == 5.0
    assert stored(store, "0")[CW]["parameter_name"] == CW
    (task,) = history.tasks
    assert list(task.output_parameters) == [FREQ]
    assert task.output_parameters[FREQ]["database_updates"] == [
        {"parameter_name": FREQ, "previous_value": 5.0, "updated_value": 5.0, "updated": True},
        {"parameter_name": CW, "previous_value": 4.0, "updated_value": 5.0, "updated": True},
    ]


def test_a_probe_writes_no_calibration_but_keeps_history_and_provenance(tmp_path: Path):
    store, history, provenance = CountingStore(), History(), Provenance()
    calibration(store, q0=5.0)
    record = execution()
    call = TaskCall("WithArtifacts", update_params=False, run={"detuning": 0.25})
    summary, running = run(
        plan_of(("probe", ["0"], [call])),
        store,
        history,
        record,
        provenance=provenance,
        data_saver=FilesystemCalibDataSaver(str(tmp_path)),
    )
    assert summary.status_counts == {"committed": 1}
    assert store.writes == []
    assert stored(store, "0")[FREQ] == {"value": 5.0, "unit": ""}
    (task,) = history.tasks
    output = task.output_parameters[FREQ]
    assert output["value"] == 5.25 and output["database_updated"] is False
    assert output["database_updates"][0]["updated"] is False
    assert task.input_parameters[FREQ]["value"] == 5.0
    assert task.run_parameters["detuning"]["value"] == 0.25
    assert task.figure_path or task.json_figure_path
    assert [a["task_id"] for a in provenance.activities] == [task.task_id]
    assert provenance.versions == []
    assert running.runner.task_result(task.task_id) is not None
    assert record.calib_data.qubit == {}


@pytest.mark.parametrize("on_failure", ["stop", "continue"])
def test_a_history_failure_rolls_back_and_blocks_dependents(on_failure):
    store = calibration(q0=5.0)
    history = History(fail=lambda t: t.status == TaskStatusModel.COMPLETED)
    record = execution()
    calls = [
        TaskCall("CheckFreq", run={"detuning": 1.0}, on_failure=on_failure),
        TaskCall("CheckFreq", call_id="again"),
    ]
    summary, running = run(plan_of(("freq", ["0"], calls)), store, history, record)
    engine = running.runner.engine
    assert engine is not None
    assert engine.status("freq:CheckFreq@0") == "failed"
    assert engine.status("freq:again@0") == "blocked"
    assert summary.final_values[("0", FREQ)] == 5.0
    assert stored(store, "0")[FREQ]["value"] == 5.0
    assert record.calib_data.qubit == {}
    failed = {t.invocation.call_id: t for t in history.tasks if t.invocation is not None}
    assert failed["CheckFreq"].status == TaskStatusModel.FAILED
    assert "history database is down" in (failed["CheckFreq"].message or "")
    assert "rolled back 0/qubit_frequency" in (failed["CheckFreq"].message or "")
    assert "blocked by freq:CheckFreq@0" in (failed["again"].message or "")


def test_a_missing_target_refuses_every_write_before_any():
    store = CountingStore()
    calibration(store, q0=5.0, q1=5.0)
    history, record = History(), execution()
    summary, _ = run(plan_of(("cr", ["0-1"], [TaskCall("CheckCR")])), store, history, record)
    assert summary.status_counts == {"failed": 1}
    assert "calibration target '0-1' does not exist" in summary.errors["cr:CheckCR@0-1"]
    assert store.writes == []
    assert "control_shift" not in stored(store, "0")
    assert record.calib_data.qubit == {}
    (task,) = history.tasks
    assert task.status == TaskStatusModel.FAILED and UUID.match(task.task_id)


@pytest.mark.parametrize("previous", [{"value": 0.1, "unit": ""}, None])
def test_a_partly_written_result_is_rolled_back(previous):
    store = CountingStore(refuse="0-1")
    shift = {"control_shift": previous} if previous is not None else {}
    calibration(store, q0={FREQ: {"value": 5.0, "unit": ""}, **shift}, q1=5.0, coupling={})
    history, record = History(), execution()
    summary, running = run(plan_of(("cr", ["0-1"], [TaskCall("CheckCR")])), store, history, record)
    assert summary.status_counts == {"failed": 1}
    assert store.writes[0] == ("0", ("control_shift",))
    after = stored(store, "0").get("control_shift")
    if previous is None:
        assert after is None
    else:
        assert after is not None and after["value"] == previous["value"]
    assert "cr_amplitude" not in stored(store, "0-1", "coupling")
    assert record.calib_data.qubit == {} and record.calib_data.coupling == {}
    assert running.runner.store.value(("0", "control_shift")) == (
        previous["value"] if previous is not None else None
    )
    assert "store refused 0-1" in summary.errors["cr:CheckCR@0-1"]


def test_artifact_save_failures_become_warnings_and_lose_nothing(tmp_path: Path):
    store, history, record = calibration(q0=5.0), History(), execution()
    call = TaskCall("WithArtifacts", run={"detuning": 0.5})
    summary, _ = run(
        plan_of(("freq", ["0"], [call])),
        store,
        history,
        record,
        data_saver=BrokenSaver(str(tmp_path)),
    )
    assert summary.status_counts == {"committed": 1}
    (task,) = history.tasks
    assert {w.code for w in task.warnings} == {FIGURE_SAVE_FAILED, RAW_DATA_SAVE_FAILED}
    assert stored(store, "0")[FREQ]["value"] == 5.5
    assert record.calib_data.qubit["0"][FREQ].value == 5.5


def test_failed_blocked_and_ambiguous_ops_are_recorded():
    store, history, record = calibration(q0=5.0, q2=5.0), History(), execution()
    plan = plan_of(
        ("reject", ["0"], [TaskCall("Rejecting"), TaskCall("CheckFreq")]),
        ("crash", ["2"], [TaskCall("Crashing")]),
    )
    summary, _ = run(plan, store, history, record)
    statuses = {(t.name, t.qid): (t.status, t.message or "") for t in history.tasks}
    assert statuses[("Rejecting", "0")][0] == TaskStatusModel.FAILED
    assert "fit failed" in statuses[("Rejecting", "0")][1]
    assert "blocked" in statuses[("CheckFreq", "0")][1]
    assert statuses[("Crashing", "2")][1].startswith("[ambiguous hardware state]")
    events = record.note.extra[QUARANTINE_NOTE_KEY]
    assert "module:read_out:R22B" in events[0]["resources"]
    saved = record.repository.find_by_id(record.execution_id)
    assert saved is not None and saved.note[QUARANTINE_NOTE_KEY] == events
    assert summary.observer_errors == ()


SEED_NOW = datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)


def test_restart_recovery_restores_provenance_units_and_remaining_ttl(caplog):
    store = InMemoryCalibrationStateStore()
    fresh = (SEED_NOW - timedelta(seconds=10)).isoformat()
    # A legacy naive time is read in the wall clock's time zone.
    old = (SEED_NOW - timedelta(seconds=100)).replace(tzinfo=None)
    store.seed(
        CalibrationTarget(PROJECT, CHIP, "0", "qubit"),
        {
            FREQ: {"value": 5.0, "unit": "GHz", "task_id": "db-1", "calibrated_at": fresh},
            "t1": {"value": 30.0, "unit": "us", "task_id": "db-2", "calibrated_at": old},
            "undated": {"value": 1.0},
            "zero": {"value": 0.0, "calibrated_at": fresh},
            7: {"value": 1.0},
            "bad_unit": {"value": 2.0, "unit": np.array(["GHz"]), "calibrated_at": fresh},
            "bad_task": {"value": 2.0, "task_id": 3, "calibrated_at": fresh},
            "nan": {"value": math.nan, "calibrated_at": fresh},
            "flag": {"value": True, "calibrated_at": fresh},
            "missing": {"value": None},
        },  # ty: ignore[invalid-argument-type]
    )
    units: dict[ParamKey, str] = {}
    with caplog.at_level(logging.WARNING):
        seeded = seed_store_from_chip(
            store, project_id=PROJECT, chip_id=CHIP, qids=["0"], at=1000.0, units=units,
            ttl_s=60.0, wall_now=lambda: SEED_NOW,
        )  # fmt: skip
    assert set(seeded.values()) == {("0", n) for n in (FREQ, "t1", "undated", "zero")}
    freq = seeded.current(("0", FREQ))
    assert freq is not None and freq.task_id == "db-1" and freq.expires_at == 1050.0
    assert seeded.has_task_id("db-1") and seeded.has_task_id("db-2")
    assert seeded.is_valid(("0", FREQ), 1000.0)
    assert not seeded.is_valid(("0", "t1"), 1000.0)
    assert not seeded.is_valid(("0", "undated"), 1000.0)
    assert seeded.value(("0", "zero")) == 0.0
    assert units == {("0", FREQ): "GHz", ("0", "t1"): "us", ("0", "undated"): "", ("0", "zero"): ""}
    for name in ("7", "bad_unit", "bad_task", "nan", "flag"):
        assert name in caplog.text


def test_a_restarted_session_resolves_earlier_provenance_lazily():
    earlier = History()
    earlier.tasks.append(
        QubitTaskModel(
            project_id=PROJECT,
            task_id="db-1",
            name="CheckFreq",
            qid="0",
            input_parameters={FREQ: {"value": 4.9, "unit": ""}},
            run_parameters={"detuning": {"value": 0.1}},
        )
    )
    store = calibration(q0={FREQ: {"value": 5.0, "unit": "", "task_id": "db-1"}})
    provider = HistoryTaskResultProvider(earlier, PROJECT)
    ChecksProvenance.seen.clear()
    history = History()
    summary, running = run(
        plan_of(("check", ["0"], [TaskCall("ChecksProvenance")])),
        store,
        history,
        task_result_provider=provider,
    )
    assert summary.status_counts == {"committed": 1}
    (seen,) = ChecksProvenance.seen
    assert seen["input_parameters"][FREQ]["value"] == 4.9
    assert seen["run_parameters"]["detuning"]["value"] == 0.1
    assert running.runner.task_result("db-1") == seen
    assert provider.get_task_result_parameters("unknown") is None


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def test_a_session_keeps_quarantine_clock_and_store_across_executions():
    store, history, clock = calibration(q1=4.0, q2=5.0, q3=5.0), History(), Clock()
    running = session(store, history, clock=clock)
    runner = running.runner
    clock.t += 10.0
    crash = plan_of(("crash", ["2"], [TaskCall("Crashing")]))
    first = running.run(crash, execution_record=execution())
    assert first.quarantined_resources
    assert runner.store.history(("2", FREQ))[0].valid_from == 10.0
    clock.t += 5.0
    waiting = plan_of(("freq", ["3"], [TaskCall("CheckFreq")]))
    second = running.run(waiting, execution_record=execution("20261230-002"))
    # Waiting on the quarantine: never measured, never failed.
    assert second.status_counts == {"ready": 1} and second.batches_executed == 0
    assert runner.store.history(("3", FREQ))[0].valid_from == 15.0
    for resource in second.quarantined_resources:
        runner.release_quarantine(resource)
    third = running.run(waiting, execution_record=execution("20261230-003"))
    assert third.status_counts == {"committed": 1}
    seeds = [r for r in runner.store.history(("3", FREQ)) if r.source_op_id == "seed"]
    assert len(seeds) == 1
    assert runner.commit_sink is None and runner.observers == ()


@pytest.mark.parametrize(
    ("task", "site", "reason"),
    [
        ("Unknown", "0", "not registered"),
        ("CheckFreq", "mux:0", "is a mux"),
        ("CheckFreq", "0-1", "is a coupling"),
        ("CheckCR", "0", "is a qubit"),
    ],
)
def test_invalid_plans_are_refused_before_any_hardware(task, site, reason):
    backend, history = FakeBackend(), History()
    running = session(calibration(q0=5.0), history, backend=backend)
    op = TaskRun(op_id="bad", step_id="s", call_id=task, task_name=task, sites=(site,))
    plan = CalibrationPlan("bad", (op,), {"bad": frozenset()}, "digest")
    with pytest.raises(ValueError, match=reason):
        running.run(plan, execution_record=execution())
    assert backend.events == [] and history.tasks == []


def test_two_record_handles_never_overwrite_each_others_quarantine():
    record = execution()
    other = ExecutionRecord.from_existing(record.execution_id, record.repository)
    assert other is not None
    for handle, reason in ((record, "first"), (other, "second")):
        observer = QDashRunObserver(execution_record=handle, history=recorder(History()))
        observer.on_quarantine(("module:read_out:R21B",), reason, 1.0)
    saved = record.repository.find_by_id(record.execution_id)
    assert saved is not None
    assert [e["reason"] for e in saved.note[QUARANTINE_NOTE_KEY]] == ["first", "second"]
    assert [e["reason"] for e in other.note.extra[QUARANTINE_NOTE_KEY]] == ["first", "second"]


def test_a_second_run_observer_or_a_foreign_chip_is_refused():
    history = History()
    running = session(calibration(q0=5.0), history)
    plan = plan_of(("freq", ["0"], [TaskCall("CheckFreq")]))
    duplicate = QDashRunObserver(execution_record=execution(), history=recorder(history))
    with pytest.raises(ValueError, match="QDashRunObserver"):
        running.run(plan, execution_record=execution(), observers=[duplicate])
    foreign = ExecutionRecord.create(
        username=USER,
        execution_id="20261230-009",
        calib_data_path="/tmp/unused",
        chip_id="other",
        project_id=PROJECT,
        repository=InMemoryExecutionRepository(),
    )
    with pytest.raises(ValueError, match="on chip 'other'"):
        running.run(plan, execution_record=foreign)
    assert history.tasks == []


def test_an_explicit_device_replaces_the_backend_wiring():
    device = Device.from_wiring_ir(wiring_rows_to_ir(ROWS), QID_TO_MUX)
    history = History()
    summary = run_v2_execution(
        plan_of(("freq", ["0"], [TaskCall("CheckFreq")])),
        FakeBackend(),
        execution(),
        state_store=calibration(q0=5.0),
        history=recorder(history),
        username=USER,
        device=device,
        task_registry=TASKS,
    )
    assert summary.status_counts == {"committed": 1}
    assert len(history.tasks) == 1


@pytest.mark.parametrize("project_id", [PROJECT, None])
def test_the_store_is_seeded_only_for_executions_in_a_project(project_id):
    history = History()
    summary, _ = run(
        plan_of(("probe", ["0"], [TaskCall("CheckFreq", update_params=False)])),
        calibration(q0=6.0),
        history,
        execution(project_id=project_id),
    )
    assert summary.status_counts == {"committed": 1}
    (task,) = history.tasks
    assert task.output_parameters[FREQ]["value"] == (6.0 if project_id else 5.0)


@dataclass
class RecordingUpdater:
    fail: bool = False
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def update(self, qid: str, output_parameters: dict[str, Any]) -> set[str]:
        if self.fail:
            raise OSError("params file is read-only")
        self.calls.append((qid, output_parameters))
        return {f"{qid}.yaml"}


@dataclass(frozen=True)
class FakeExport(ParameterExportCapability):
    updater: RecordingUpdater

    @override
    def create_params_updater(self, chip_id: str | None = None) -> ParamsUpdater | None:
        return self.updater


@dataclass(frozen=True)
class FakeNotes(CalibrationNoteCapability):
    calls: list[dict[str, Any]]

    @override
    def update_note(
        self,
        username: str,
        chip_id: str,
        calib_dir: str,
        execution_id: str,
        task_manager_id: str,
        project_id: str | None = None,
        qid: str | None = None,
        task: TaskDescriptorProtocol | None = None,
    ) -> None:
        detuning = task.run_parameters["detuning"].value if isinstance(task, CheckFreq) else None
        frequency = task.input_float(FREQ) if isinstance(task, CheckFreq) else None
        self.calls.append(
            {
                "qid": qid,
                "calib_dir": calib_dir,
                "task": type(task).__name__,
                "detuning": detuning,
                "frequency": frequency,
            }
        )


def exporting_backend(updater: RecordingUpdater, notes: list[dict[str, Any]]) -> FakeBackend:
    class Exporting(FakeBackend):
        capabilities: ClassVar[tuple[Any, ...]] = (
            FakeModes(),
            FakeExport(updater),
            FakeNotes(notes),
        )

    return Exporting()


@pytest.mark.parametrize("fail", [False, True])
def test_backend_notes_and_params_are_updated_when_enabled(fail):
    updater, notes, history = RecordingUpdater(fail=fail), [], History()
    store = calibration(q0=5.0)
    summary, _ = run(
        plan_of(("freq", ["0"], [TaskCall("CheckFreq", run={"detuning": 1.0})])),
        store,
        history,
        backend=exporting_backend(updater, notes),
        calibration_note_dir="/tmp/notes",
        export_backend_params=True,
    )
    assert summary.status_counts == {"committed": 1}
    assert notes == [
        {"qid": "0", "calib_dir": "/tmp/notes", "task": "CheckFreq", "detuning": 1.0,
         "frequency": 5.0}
    ]  # fmt: skip
    task = history.tasks[-1]
    if fail:
        # Recorded first, then updated with the warning under the same task ID.
        assert [t.task_id for t in history.tasks] == [task.task_id] * 2
        assert [w.code for w in task.warnings] == [BACKEND_PARAMS_EXPORT_FAILED]
        assert stored(store, "0")[FREQ]["value"] == 6.0
        return
    (only,) = history.tasks
    ((qid, parameters),) = updater.calls
    assert qid == "0" and parameters[FREQ]["task_id"] == only.task_id
    assert only.warnings == []


def test_backend_notes_and_params_stay_untouched_by_default():
    updater, notes, history = RecordingUpdater(), [], History()
    run(
        plan_of(("freq", ["0"], [TaskCall("CheckFreq")])),
        calibration(q0=5.0),
        history,
        backend=exporting_backend(updater, notes),
    )
    assert updater.calls == [] and notes == []


CHAIN = (
    "QubexEmulatorBringUp",
    "CheckChevron",
    "CheckRabi",
    "CreateHPIPulse",
    "CreatePIPulse",
    "CheckT1",
    "CheckT2Echo",
    "CheckRamsey",
)


def test_the_real_qubex_emulator_chain_is_persisted(tmp_path: Path, monkeypatch):
    pytest.importorskip("qdash_qubex")
    pytest.importorskip("qdash_qubex_emulator")
    import plotly.io

    from qdash.workflow.calibtasks import backend_tasks
    from qdash_qubex_emulator.backend import QubexEmulatorBackend

    monkeypatch.setattr(plotly.io.renderers, "default", "")
    qids = ["0", "1"]
    backend = QubexEmulatorBackend(
        {
            "task_type": "qubit",
            "qids": qids,
            "chip_id": "16Q",
            "project_id": PROJECT,
            "note_path": str(tmp_path / "calib_note.json"),
            "classifier_dir": str(tmp_path / "classifier"),
        }
    )
    backend.connect()
    store = InMemoryCalibrationStateStore()
    for qid in qids:
        store.seed(CalibrationTarget(PROJECT, "16Q", qid, "qubit"), {})
    history = History()
    record = ExecutionRecord.create(
        username=USER,
        execution_id="20261230-016",
        calib_data_path=str(tmp_path),
        chip_id="16Q",
        project_id=PROJECT,
        repository=InMemoryExecutionRepository(),
        backend=backend.name,
    )
    record.save()
    registry = dict(backend_tasks(backend.name))
    plan = plan_from_calls(qids, [TaskCall(name) for name in CHAIN], registry)
    summary = run_v2_execution(
        plan,
        backend,
        record,
        state_store=store,
        history=recorder(history),
        username=USER,
        qid_to_mux={"0": 0, "1": 0},
        data_saver=FilesystemCalibDataSaver(str(tmp_path / "calib")),
    )
    assert summary.status_counts == {"committed": 16}, summary.errors
    assert summary.observer_errors == ()
    assert len(history.tasks) == 16
    assert all(t.status == TaskStatusModel.COMPLETED for t in history.tasks)
    assert any(t.figure_path or t.json_figure_path for t in history.tasks)
    for qid in qids:
        data = store.read_parameters(CalibrationTarget(PROJECT, "16Q", qid, "qubit")) or {}
        for name in ("qubit_frequency", "rabi_frequency", "hpi_amplitude", "t1", "t2_echo"):
            assert math.isfinite(data[name]["value"]), (qid, name)
            assert UUID.match(data[name]["task_id"])
        assert record.calib_data.qubit[qid]["t1"].value == data["t1"]["value"]


def test_b1_a_rollback_restores_each_record_exactly():
    original = {
        FREQ: {"value": 5.0, "unit": ""},
        CW: None,
        "kept": {"value": 1.0, "note": "untouched"},
    }
    store = calibration(q0=deepcopy(original))
    history = History(fail=lambda t: t.status == TaskStatusModel.COMPLETED)
    summary, _ = run(plan_of(("pub", ["0"], [TaskCall("Publishing")])), store, history)
    assert summary.status_counts == {"failed": 1}
    # No task_id, execution_id, or calibrated_at of the refused write survives; None stays.
    assert stored(store, "0") == original


def test_b2_a_session_belongs_to_one_project():
    store = calibration(q0=5.0)
    store.seed(CalibrationTarget("other", CHIP, "0", "qubit"), {FREQ: {"value": 9.0, "unit": ""}})
    backend, history = FakeBackend(), History()
    running = session(store, history, backend=backend)
    plan = plan_of(("freq", ["0"], [TaskCall("CheckFreq")]))
    running.run(plan, execution_record=execution())
    assert running.project_id == PROJECT
    before, events = running.runner.store.values(), list(backend.events)
    for project_id in ("other", None):
        with pytest.raises(ValueError, match="the session in 'proj'"):
            running.run(plan, execution_record=execution("x", project_id=project_id))
    assert backend.events == events and running.runner.store.values() == before
    assert len(history.tasks) == 1
    bound = session(calibration(q0=5.0), History(), backend=FakeBackend(), project_id="other")
    with pytest.raises(ValueError, match="the session in 'other'"):
        bound.run(plan, execution_record=execution())


def test_b3_an_interrupted_history_save_still_rolls_back():
    store = calibration(q0=5.0)

    def interrupt(task: BaseTaskResultModel) -> bool:
        if task.status == TaskStatusModel.COMPLETED:
            raise KeyboardInterrupt
        return False

    history, record = History(fail=interrupt), execution()
    running = session(store, history)
    plan = plan_of(("freq", ["0"], [TaskCall("CheckFreq", run={"detuning": 1.0})]))
    with pytest.raises(KeyboardInterrupt):
        running.run(plan, execution_record=record)
    assert stored(store, "0")[FREQ] == {"value": 5.0, "unit": ""}
    assert running.runner.store.value(("0", FREQ)) == 5.0
    assert record.calib_data.qubit == {}
    assert running.runner.commit_sink is None


def test_b4_backend_hooks_wait_for_the_history_record():
    updater, notes = RecordingUpdater(), []
    store = calibration(q0=5.0)
    history = History(fail=lambda t: t.status == TaskStatusModel.COMPLETED)
    summary, _ = run(
        plan_of(("freq", ["0"], [TaskCall("CheckFreq", run={"detuning": 1.0})])),
        store,
        history,
        backend=exporting_backend(updater, notes),
        calibration_note_dir="/tmp/notes",
        export_backend_params=True,
    )
    assert summary.status_counts == {"failed": 1}
    assert updater.calls == [] and notes == []
    assert stored(store, "0")[FREQ] == {"value": 5.0, "unit": ""}


def test_i1_a_concurrent_write_survives_the_rollback_and_voids_the_session_value():
    store = calibration(q0=5.0)
    target = CalibrationTarget(PROJECT, CHIP, "0", "qubit")

    def concurrent_write(task: BaseTaskResultModel) -> bool:
        if task.status != TaskStatusModel.COMPLETED:
            return False
        options = CalibrationWriteOptions(username="bob", source="workflow")
        store.apply_parameters(target, {FREQ: {"value": 9.0, "unit": ""}}, options)
        return True

    history = History(fail=concurrent_write)
    summary, running = run(
        plan_of(("freq", ["0"], [TaskCall("CheckFreq", run={"detuning": 1.0})])), store, history
    )
    assert summary.status_counts == {"failed": 1}
    assert stored(store, "0")[FREQ]["value"] == 9.0
    error = summary.errors["freq:CheckFreq@0"]
    assert "kept 0/qubit_frequency" in error and "rolled back" not in error
    record = running.runner.store.current(("0", FREQ))
    assert record is not None and record.invalidated_by == "superseded during rollback"


def test_i2_a_failed_calib_data_merge_never_fails_a_persisted_result(
    monkeypatch: pytest.MonkeyPatch,
):
    store, history, record = calibration(q0=5.0), History(), execution()

    def broken(calib_data: Any) -> ExecutionRecord:
        raise RuntimeError("merge failed")

    monkeypatch.setattr(record, "merge_calib_data", broken)
    summary, _ = run(plan_of(("freq", ["0"], [TaskCall("CheckFreq")])), store, history, record)
    assert summary.status_counts == {"committed": 1}
    assert [t.status for t in history.tasks] == [TaskStatusModel.COMPLETED]


def test_i2_a_result_persisted_but_not_stored_keeps_its_one_record():
    store, record = calibration(q0=5.0), execution()
    holder: dict[str, V2ExecutionSession] = {}

    def meddle(task: BaseTaskResultModel) -> bool:
        if task.status == TaskStatusModel.COMPLETED and not task.warnings:
            holder["session"].runner.store.commit(("3", "x"), 1.0, at=0.0, source_op_id="other")
        return False

    history = History(fail=meddle)
    running = session(store, history)
    holder["session"] = running
    plan = plan_of(("freq", ["0"], [TaskCall("CheckFreq", run={"detuning": 1.0})]))
    summary = running.run(plan, execution_record=record)
    assert summary.status_counts == {"ambiguous": 1}
    assert "persisted but not stored" in summary.errors["freq:CheckFreq@0"]
    assert {t.task_id for t in history.tasks} == {history.tasks[0].task_id}
    assert all(t.status == TaskStatusModel.COMPLETED for t in history.tasks)
    assert [w.code for w in history.tasks[-1].warnings] == [V2_STORE_NOT_UPDATED]
    assert not any("[ambiguous hardware state]" in (t.message or "") for t in history.tasks)
    assert stored(store, "0")[FREQ]["value"] == 6.0
    in_v2 = running.runner.store.current(("0", FREQ))
    assert in_v2 is not None and in_v2.value == 5.0 and in_v2.invalidated_by is not None


def test_i3_an_unscoped_execution_cannot_publish():
    backend, history = FakeBackend(), History()
    running = session(calibration(q0=5.0), history, backend=backend)
    publishing = plan_of(("freq", ["0"], [TaskCall("CheckFreq")]))
    with pytest.raises(ValueError, match="has no project"):
        running.run(publishing, execution_record=execution(project_id=None))
    assert backend.events == [] and history.tasks == []
    probe = plan_of(("freq", ["0"], [TaskCall("CheckFreq", update_params=False)]))
    summary = running.run(probe, execution_record=execution(project_id=None))
    assert summary.status_counts == {"committed": 1}


def test_i4_a_coupling_task_links_the_qubit_parameters_it_used():
    store, history, provenance = calibration(q0=5.0, q1=4.5, coupling={}), History(), Provenance()
    record = execution()
    summary, _ = run(
        plan_of(
            ("freq", ["0", "1"], [TaskCall("CheckFreq")]),
            ("cr", ["0-1"], [TaskCall("CheckCR")]),
        ),
        store,
        history,
        record,
        provenance=provenance,
    )
    assert summary.status_counts == {"committed": 3}
    (cr,) = history.by_name("CheckCR")
    assert cr.input_parameters["control_frequency"]["parameter_name"] == FREQ
    assert cr.input_parameters["control_frequency"]["qid_role"] == "control"
    activity = f"{record.execution_id}:{cr.task_id}"
    used = {
        r["target_id"]
        for r in provenance.relations
        if r["relation_type"] == ProvenanceRelationType.USED and r["source_id"] == activity
    }
    assert used == {entity(FREQ, "0"), entity(FREQ, "1")}


class LookupFails(FakeBackend):
    @override
    def get_capability(self, capability_type: Any) -> Any:
        if capability_type is CalibrationNoteCapability:
            raise RuntimeError("manifest unreadable")
        return super().get_capability(capability_type)


def test_i5_a_failing_note_lookup_is_a_warning():
    history = History()
    summary, _ = run(
        plan_of(("freq", ["0"], [TaskCall("CheckFreq")])),
        calibration(q0=5.0),
        history,
        backend=LookupFails(),
        calibration_note_dir="/tmp/notes",
    )
    assert summary.status_counts == {"committed": 1}
    assert [w.code for w in history.tasks[-1].warnings] == [CALIBRATION_NOTE_FAILED]


def test_i5_a_rejected_measurement_updates_the_note_but_a_blocked_op_does_not():
    updater, notes, history = RecordingUpdater(), [], History()
    run(
        plan_of(("reject", ["0"], [TaskCall("Rejecting"), TaskCall("CheckFreq")])),
        calibration(q0=5.0),
        history,
        backend=exporting_backend(updater, notes),
        calibration_note_dir="/tmp/notes",
    )
    assert [(n["qid"], n["task"]) for n in notes] == [("0", "Rejecting")]
    assert {t.name: t.status for t in history.tasks} == {
        "Rejecting": TaskStatusModel.FAILED,
        "CheckFreq": TaskStatusModel.FAILED,
    }


def unsettled(store: InMemoryCalibrationStateStore, qid: str) -> dict[str, Any]:
    found = store.record(CalibrationTarget(PROJECT, CHIP, qid, "qubit"))
    assert found is not None
    return found.data_unsettled


SEEDED = {"value": 5.0, "unit": "", "description": "seeded"}


@pytest.mark.parametrize("a_fails", [True, False])
def test_b1_overlapping_sessions_unwind_to_the_last_confirmed_value(a_fails: bool) -> None:
    store = calibration(q0={FREQ: dict(SEEDED)})
    b_session = session(store, History(fail=lambda t: t.status == TaskStatusModel.COMPLETED))
    b_plan = plan_of(("freq", ["0"], [TaskCall("CheckFreq", run={"detuning": 3.0})]))
    b_runs: list[RunSummary] = []

    def b_writes_and_fails_meanwhile(task: BaseTaskResultModel) -> bool:
        if task.status != TaskStatusModel.COMPLETED:
            return False
        b_runs.append(b_session.run(b_plan, execution_record=execution("b")))
        return a_fails

    a_history = History(fail=b_writes_and_fails_meanwhile)
    a_plan = plan_of(("freq", ["0"], [TaskCall("CheckFreq", run={"detuning": 1.0})]))
    summary, _ = run(a_plan, store, a_history, execution("a"))
    assert b_runs[0].status_counts == {"failed": 1}
    if a_fails:
        assert summary.status_counts == {"failed": 1}
        assert stored(store, "0")[FREQ] == SEEDED
    else:
        assert summary.status_counts == {"committed": 1}
        (a_task,) = a_history.tasks
        assert stored(store, "0")[FREQ]["value"] == 6.0
        assert stored(store, "0")[FREQ]["task_id"] == a_task.task_id
    assert unsettled(store, "0") == {}


def test_a_confirmed_write_leaves_no_pending_entry():
    store = calibration(q0=5.0)
    summary, _ = run(plan_of(("freq", ["0"], [TaskCall("CheckFreq")])), store, History())
    assert summary.status_counts == {"committed": 1}
    assert unsettled(store, "0") == {}


def test_i1_a_kept_external_value_is_read_back_before_the_next_run():
    store = calibration()
    target = CalibrationTarget(PROJECT, CHIP, "0", "qubit")
    first_save = [True]

    def external_write(task: BaseTaskResultModel) -> bool:
        if task.status != TaskStatusModel.COMPLETED or not first_save[0]:
            return False
        first_save[0] = False
        options = CalibrationWriteOptions(username="bob", source="workflow")
        store.apply_parameters(target, {FREQ: {"value": 9.0, "unit": ""}}, options)
        return True

    history = History(fail=external_write)
    running = session(store, history)
    plan = plan_of(("freq", ["0"], [TaskCall("CheckFreq", run={"detuning": 1.0})]))
    first = running.run(plan, execution_record=execution())
    assert first.status_counts == {"failed": 1}
    assert ("0", FREQ) in running.unresolved_keys
    second = running.run(plan, execution_record=execution("again"))
    assert second.status_counts == {"committed": 1}
    assert stored(store, "0")[FREQ]["value"] == 10.0
    assert history.tasks[-1].input_parameters[FREQ]["value"] == 9.0
    assert running.unresolved_keys == frozenset()


def test_i1_a_persisted_but_unstored_value_is_read_back_before_the_next_run():
    store = calibration()
    holder: dict[str, V2ExecutionSession] = {}
    first_save = [True]

    def meddle(task: BaseTaskResultModel) -> bool:
        if task.status == TaskStatusModel.COMPLETED and first_save[0]:
            first_save[0] = False
            holder["session"].runner.store.commit(("3", "x"), 1.0, at=0.0, source_op_id="other")
        return False

    history = History(fail=meddle)
    running = session(store, history)
    holder["session"] = running
    call = TaskCall("CheckFreq", input={FREQ: 11.0}, run={"detuning": 1.75})
    first = running.run(plan_of(("freq", ["0"], [call])), execution_record=execution())
    assert first.status_counts == {"ambiguous": 1}
    assert stored(store, "0")[FREQ]["value"] == 12.75
    plain = plan_of(("freq", ["0"], [TaskCall("CheckFreq", run={"detuning": 1.0})]))
    second = running.run(plain, execution_record=execution("again"))
    assert second.status_counts == {"committed": 1}
    assert stored(store, "0")[FREQ]["value"] == 13.75


def test_i1_an_unreadable_target_refuses_the_next_run():
    store = calibration(q0=5.0)
    target = CalibrationTarget(PROJECT, CHIP, "0", "qubit")

    def external_write(task: BaseTaskResultModel) -> bool:
        if task.status != TaskStatusModel.COMPLETED:
            return False
        options = CalibrationWriteOptions(username="bob", source="workflow")
        store.apply_parameters(target, {FREQ: {"value": 9.0, "unit": ""}}, options)
        return True

    history = History(fail=external_write)
    backend = FakeBackend()
    running = session(store, history, backend=backend)
    plan = plan_of(("freq", ["0"], [TaskCall("CheckFreq")]))
    running.run(plan, execution_record=execution())
    store.remove(CalibrationTarget(PROJECT, CHIP, "0", "qubit"))
    events = list(backend.events)
    with pytest.raises(ValueError, match="cannot read back 0"):
        running.run(plan, execution_record=execution("again"))
    assert backend.events == events


@pytest.mark.parametrize("first", ["restored", "superseded", "all_failed"])
def test_i1_partial_rollback_failures_keep_every_outcome(first, monkeypatch: pytest.MonkeyPatch):
    store = calibration(q0={FREQ: dict(SEEDED), CW: {"value": 4.0, "unit": ""}})
    target = CalibrationTarget(PROJECT, CHIP, "0", "qubit")
    real = store._roll_back_one

    def second_fails(token: Any, name: str) -> Any:
        if name == CW:
            raise OSError("disk gone")
        return real(token, name)

    def whole_rollback_fails(pending: Any) -> Any:
        raise OSError("store unreachable")

    if first == "all_failed":
        monkeypatch.setattr(store, "roll_back_write", whole_rollback_fails)
    else:
        monkeypatch.setattr(store, "_roll_back_one", second_fails)

    def fail(task: BaseTaskResultModel) -> bool:
        if task.status != TaskStatusModel.COMPLETED:
            return False
        if first == "superseded":
            options = CalibrationWriteOptions(username="bob", source="workflow")
            store.apply_parameters(target, {FREQ: {"value": 9.0, "unit": ""}}, options)
        return True

    summary, running = run(plan_of(("pub", ["0"], [TaskCall("Publishing")])), store, History(fail))
    error = summary.errors["pub:Publishing@0"]
    v2 = running.runner.store
    # Every written key is read back before the next run, restored ones included.
    assert running.unresolved_keys == {("0", FREQ), ("0", CW)}
    cw = v2.current(("0", CW))
    assert cw is not None and cw.invalidated_by == "rollback failed"
    freq = v2.current(("0", FREQ))
    assert freq is not None
    if first == "restored":
        assert "rolled back 0/qubit_frequency" in error
        assert "rollback failed for 0/qubit_frequency_cw" in error
        assert stored(store, "0")[FREQ] == SEEDED and freq.invalidated_by is None
    elif first == "superseded":
        assert "kept 0/qubit_frequency" in error and "rolled back" not in error
        assert stored(store, "0")[FREQ]["value"] == 9.0
        assert freq.invalidated_by == "superseded during rollback"
    else:
        assert "store unreachable" in error and freq.invalidated_by == "rollback failed"


def test_i2_a_store_conflict_keeps_the_earlier_note_warning():
    store, record = calibration(q0=5.0), execution()
    holder: dict[str, V2ExecutionSession] = {}

    def meddle(task: BaseTaskResultModel) -> bool:
        if task.status == TaskStatusModel.COMPLETED and not task.warnings:
            holder["session"].runner.store.commit(("3", "x"), 1.0, at=0.0, source_op_id="other")
        return False

    history = History(fail=meddle)
    running = session(store, history, backend=LookupFails(), calibration_note_dir="/tmp/notes")
    holder["session"] = running
    summary = running.run(
        plan_of(("freq", ["0"], [TaskCall("CheckFreq")])), execution_record=record
    )
    assert summary.status_counts == {"ambiguous": 1}
    assert [w.code for w in history.tasks[-1].warnings] == [
        CALIBRATION_NOTE_FAILED,
        V2_STORE_NOT_UPDATED,
    ]
    assert {t.task_id for t in history.tasks} == {history.tasks[0].task_id}


@pytest.mark.parametrize(
    ("task", "update_params"),
    [("CheckFreq", True), ("CheckFreq", False), ("Rejecting", True)],
)
def test_i5_the_note_sees_the_inputs_and_settings_measured_with(task, update_params):
    updater, notes = RecordingUpdater(), []
    call = TaskCall(task, input={FREQ: 11.0}, run={"detuning": 1.75}, update_params=update_params)
    run(
        plan_of(("freq", ["0"], [call])),
        calibration(q0=5.0),
        History(),
        backend=exporting_backend(updater, notes),
        calibration_note_dir="/tmp/notes",
    )
    assert [(n["task"], n["frequency"], n["detuning"]) for n in notes] == [(task, 11.0, 1.75)]


def test_r3_b1_a_failed_rollback_is_retried_before_the_next_run(
    monkeypatch: pytest.MonkeyPatch,
):
    store = calibration(q0=7.0)
    calls = [0]

    def first_fails(task: BaseTaskResultModel) -> bool:
        if task.status != TaskStatusModel.COMPLETED:
            return False
        calls[0] += 1
        return calls[0] == 1

    def disk_gone(token: Any, name: str) -> Any:
        raise OSError("disk gone")

    monkeypatch.setattr(store, "_roll_back_one", disk_gone)
    backend, history = FakeBackend(), History(fail=first_fails)
    running = session(store, history, backend=backend)
    call = TaskCall("CheckFreq", input={FREQ: 11.0}, run={"detuning": 1.75})
    first = running.run(plan_of(("freq", ["0"], [call])), execution_record=execution())
    assert first.status_counts == {"failed": 1}
    assert stored(store, "0")[FREQ]["value"] == 12.75  # Still pending, never settled.
    plain = plan_of(("freq", ["0"], [TaskCall("CheckFreq", run={"detuning": 1.0})]))
    events = list(backend.events)
    with pytest.raises(ValueError, match="still not rolled back"):
        running.run(plain, execution_record=execution("again"))
    assert backend.events == events
    monkeypatch.undo()
    third = running.run(plain, execution_record=execution("third"))
    assert third.status_counts == {"committed": 1}
    assert history.tasks[-1].input_parameters[FREQ]["value"] == 7.0
    assert stored(store, "0")[FREQ]["value"] == 8.0


def test_r3_b1_a_session_starting_meanwhile_never_sees_a_pending_value():
    store = calibration(q0={FREQ: dict(SEEDED)})
    b_history = History()
    b_session = session(store, b_history)
    b_plan = plan_of(("freq", ["0"], [TaskCall("CheckFreq", run={"detuning": 3.0})]))

    def b_runs_meanwhile_then_a_fails(task: BaseTaskResultModel) -> bool:
        if task.status != TaskStatusModel.COMPLETED:
            return False
        b_session.run(b_plan, execution_record=execution("b"))
        return True

    summary, _ = run(
        plan_of(("freq", ["0"], [TaskCall("CheckFreq", run={"detuning": 1.0})])),
        store,
        History(fail=b_runs_meanwhile_then_a_fails),
        execution("a"),
    )
    (b_task,) = b_history.tasks
    assert b_task.input_parameters[FREQ]["value"] == 5.0
    assert summary.status_counts == {"failed": 1}
    assert "kept 0/qubit_frequency" in summary.errors["freq:CheckFreq@0"]
    assert stored(store, "0")[FREQ]["value"] == 8.0
    assert stored(store, "0")[FREQ]["task_id"] == b_task.task_id


def test_r3_b2_a_restored_value_keeps_its_expiry():
    store, clock, calls = calibration(q0=5.0), Clock(), [0]

    def second_fails(task: BaseTaskResultModel) -> bool:
        if task.status != TaskStatusModel.COMPLETED:
            return False
        calls[0] += 1
        return calls[0] == 2

    running = session(store, History(fail=second_fails), clock=clock)
    publish = TaskCall("CheckFreq", run={"detuning": 1.0}, ttl_s=60.0)
    first = running.run(plan_of(("freq", ["0"], [publish])), execution_record=execution())
    assert first.status_counts == {"committed": 1}
    record = running.runner.store.current(("0", FREQ))
    assert record is not None and record.expires_at == 60.0
    second = running.run(
        plan_of(("freq", ["0"], [TaskCall("CheckFreq", call_id="again")])),
        execution_record=execution("failing"),
    )
    assert second.status_counts == {"failed": 1}
    assert running.unresolved_keys == {("0", FREQ)}
    clock.t += 100.0
    probe = TaskCall("CheckFreq", call_id="probe", update_params=False)
    third = running.run(plan_of(("freq", ["0"], [probe])), execution_record=execution("late"))
    # Still the expired record: never revived, so the probe cannot use it.
    assert running.runner.store.current(("0", FREQ)) == record
    assert third.status_counts == {"ready": 1}
    assert running.unresolved_keys == frozenset()


@dataclass(frozen=True)
class InterruptingNotes(CalibrationNoteCapability):
    @override
    def update_note(
        self,
        username: str,
        chip_id: str,
        calib_dir: str,
        execution_id: str,
        task_manager_id: str,
        project_id: str | None = None,
        qid: str | None = None,
        task: TaskDescriptorProtocol | None = None,
    ) -> None:
        raise KeyboardInterrupt


class Interrupting(FakeBackend):
    capabilities: ClassVar[tuple[Any, ...]] = (FakeModes(), InterruptingNotes())


def test_r3_b3_an_interrupt_after_persistence_keeps_one_completed_record():
    store, history = calibration(q0=5.0), History()
    running = session(store, history, backend=Interrupting(), calibration_note_dir="/tmp/notes")
    plan = plan_of(("freq", ["0"], [TaskCall("CheckFreq", run={"detuning": 1.0})]))
    with pytest.raises(KeyboardInterrupt):
        running.run(plan, execution_record=execution())
    assert stored(store, "0")[FREQ]["value"] == 6.0
    assert unsettled(store, "0") == {}
    in_v2 = running.runner.store.current(("0", FREQ))
    assert in_v2 is not None and in_v2.value == 5.0 and in_v2.invalidated_by is not None
    assert ("0", FREQ) in running.unresolved_keys
    assert {t.task_id for t in history.tasks} == {history.tasks[0].task_id}
    assert {t.status for t in history.tasks} == {TaskStatusModel.COMPLETED}
    assert [w.code for w in history.tasks[-1].warnings] == [V2_STORE_NOT_UPDATED]


def test_r4_b1_a_delayed_rollback_keeps_the_original_expiry(monkeypatch: pytest.MonkeyPatch):
    store, clock, calls = calibration(q0=5.0), Clock(), [0]

    def second_fails(task: BaseTaskResultModel) -> bool:
        if task.status != TaskStatusModel.COMPLETED:
            return False
        calls[0] += 1
        return calls[0] == 2

    running = session(store, History(fail=second_fails), clock=clock)
    publish = TaskCall("CheckFreq", run={"detuning": 1.0}, ttl_s=60.0)
    running.run(plan_of(("freq", ["0"], [publish])), execution_record=execution())
    original = running.runner.store.current(("0", FREQ))
    assert original is not None and (original.valid_from, original.expires_at) == (0.0, 60.0)

    def disk_gone(token: Any, name: str) -> Any:
        raise OSError("disk gone")

    monkeypatch.setattr(store, "_roll_back_one", disk_gone)
    again = plan_of(("freq", ["0"], [TaskCall("CheckFreq", call_id="again")]))
    assert running.run(again, execution_record=execution("x")).status_counts == {"failed": 1}
    invalid = running.runner.store.current(("0", FREQ))
    assert invalid is not None and invalid.invalidated_by == "rollback failed"
    monkeypatch.undo()
    clock.t += 100.0
    probe = TaskCall("CheckFreq", call_id="probe", update_params=False)
    late = running.run(plan_of(("freq", ["0"], [probe])), execution_record=execution("late"))
    current = running.runner.store.current(("0", FREQ))
    assert current is not None and current.invalidated_by is None
    assert (current.value, current.valid_from, current.expires_at) == (6.0, 0.0, 60.0)
    assert current.task_id == original.task_id
    assert current.dependency_versions == original.dependency_versions
    assert late.status_counts == {"ready": 1}


def test_r4_b2_a_value_confirmed_meanwhile_is_read_back_after_a_rollback():
    store = calibration(q0={FREQ: dict(SEEDED)})
    target = CalibrationTarget(PROJECT, CHIP, "0", "qubit")
    deferred = CalibrationWriteOptions(username="a", source="workflow", defer_settlement=True)
    a_write = store.apply_parameters(
        target, {FREQ: {"value": 6.0, "unit": "", "task_id": "a"}}, deferred
    )
    assert a_write.pending is not None
    a_pending = a_write.pending
    b_inputs: list[Any] = []

    def a_completes_then_b_fails(task: BaseTaskResultModel) -> bool:
        if task.status != TaskStatusModel.COMPLETED:
            return False
        b_inputs.append(task.input_parameters[FREQ]["value"])
        if len(b_inputs) == 1:
            store.settle_write(a_pending)
            return True
        return False

    history = History(fail=a_completes_then_b_fails)
    running = session(store, history)
    first = running.run(
        plan_of(("freq", ["0"], [TaskCall("CheckFreq", run={"detuning": 3.0})])),
        execution_record=execution("b"),
    )
    assert first.status_counts == {"failed": 1}
    assert stored(store, "0")[FREQ]["value"] == 6.0  # A's confirmed write, restored.
    second = running.run(
        plan_of(("freq", ["0"], [TaskCall("CheckFreq", call_id="again", run={"detuning": 1.0})])),
        execution_record=execution("b2"),
    )
    assert second.status_counts == {"committed": 1}
    assert b_inputs == [5.0, 6.0]  # B seeded the confirmed 5.0, then read A's 6.0 back.
    assert stored(store, "0")[FREQ]["value"] == 7.0


def test_r4_b3_an_unconfirmed_write_is_settled_before_the_next_run(
    monkeypatch: pytest.MonkeyPatch,
):
    store, backend, history = calibration(q0=6.0), FakeBackend(), History()
    real = store._resolve

    def settling_fails(key: Any, name: str, change: Any, decide: Any) -> Any:
        if decide is _settled:
            raise OSError("disk gone")
        return real(key, name, change, decide)

    monkeypatch.setattr(store, "_resolve", settling_fails)
    running = session(store, history, backend=backend)
    plan = plan_of(("freq", ["0"], [TaskCall("CheckFreq", run={"detuning": 1.0})]))
    first = running.run(plan, execution_record=execution())
    assert first.status_counts == {"failed": 1}
    assert "not confirmed" in first.errors["freq:CheckFreq@0"]
    (task_id,) = {t.task_id for t in history.tasks}
    assert {t.status for t in history.tasks} == {TaskStatusModel.COMPLETED}
    assert [w.code for w in history.tasks[-1].warnings] == [
        CALIBRATION_SETTLE_FAILED,
        V2_STORE_NOT_UPDATED,
    ]
    assert ("0", FREQ) in running.unresolved_keys
    in_v2 = running.runner.store.current(("0", FREQ))
    assert in_v2 is not None and in_v2.value == 6.0 and in_v2.invalidated_by is not None
    events = list(backend.events)
    with pytest.raises(ValueError, match="still not settled"):
        running.run(plan, execution_record=execution("again"))
    assert backend.events == events
    monkeypatch.undo()
    third = running.run(plan, execution_record=execution("third"))
    assert third.status_counts == {"committed": 1}
    assert history.tasks[-1].task_id != task_id
    assert history.tasks[-1].input_parameters[FREQ]["value"] == 7.0
    assert stored(store, "0")[FREQ]["value"] == 8.0


class UsesCR(FakeTask):
    """A coupling measurement that consumes the stored CR amplitude."""

    name = "UsesCR"
    task_type = "coupling"
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
        "cr_amplitude": InputParameterSpec.database_or_default(default=0.0)
    }
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {"cr_check": OutputParameterSpec()}

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        assert isinstance(backend, FakeBackend)
        backend.events.append(("run", self.name, qid))
        return RunResult(raw_result=self.input_float("cr_amplitude"))

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs={"cr_check": run_result.raw_result})


TASKS["UsesCR"] = UsesCR


def runs(backend: FakeBackend) -> list[Any]:
    return [event for event in backend.events if event[0] == "run"]


def test_r5_b1_a_value_invalidated_by_its_input_stays_invalid():
    store, backend, saves = calibration(q0=5.0, q1=4.0, coupling={}), FakeBackend(), [0]

    def third_publication_fails(task: BaseTaskResultModel) -> bool:
        if task.status != TaskStatusModel.COMPLETED:
            return False
        saves[0] += 1
        return saves[0] == 3

    running = session(store, History(fail=third_publication_fails), backend=backend)
    cr = plan_of(("cr", ["0-1"], [TaskCall("CheckCR")]))
    assert running.run(cr, execution_record=execution()).status_counts == {"committed": 1}
    amplitude = running.runner.store.current(("0-1", "cr_amplitude"))
    assert amplitude is not None and amplitude.value == 1.0
    freq = plan_of(("freq", ["0"], [TaskCall("CheckFreq", run={"detuning": 1.0})]))
    running.run(freq, execution_record=execution("f"))
    stale = running.runner.store.current(("0-1", "cr_amplitude"))
    assert stale is not None and stale.invalidated_by == "freq:CheckFreq@0"
    again = running.run(
        plan_of(("cr", ["0-1"], [TaskCall("CheckCR", call_id="again")])),
        execution_record=execution("again"),
    )
    assert again.status_counts == {"failed": 1}
    assert stored(store, "0-1", "coupling")["cr_amplitude"]["value"] == 1.0
    before = len(runs(backend))
    probe = plan_of(("use", ["0-1"], [TaskCall("UsesCR", update_params=False)]))
    late = running.run(probe, execution_record=execution("late"))
    still = running.runner.store.current(("0-1", "cr_amplitude"))
    assert still is not None and still.invalidated_by == "freq:CheckFreq@0"
    assert late.status_counts == {"ready": 1} and len(runs(backend)) == before


def test_r5_b2_a_delayed_settlement_keeps_the_measured_expiry(monkeypatch: pytest.MonkeyPatch):
    store, clock, backend = calibration(q0=6.0), Clock(), FakeBackend()
    real = store._resolve

    def settling_fails(key: Any, name: str, change: Any, decide: Any) -> Any:
        if decide is _settled:
            raise OSError("disk gone")
        return real(key, name, change, decide)

    monkeypatch.setattr(store, "_resolve", settling_fails)
    history = History()
    running = session(store, history, backend=backend, clock=clock)
    measure = TaskCall("CheckFreq", run={"detuning": 1.0}, ttl_s=2.0)
    first = running.run(plan_of(("freq", ["0"], [measure])), execution_record=execution())
    assert first.status_counts == {"failed": 1}
    monkeypatch.undo()
    clock.t += 10.0
    before = len(runs(backend))
    probe = TaskCall("CheckFreq", call_id="probe", update_params=False)
    late = running.run(plan_of(("freq", ["0"], [probe])), execution_record=execution("late"))
    recovered = running.runner.store.current(("0", FREQ))
    assert recovered is not None and recovered.value == 7.0
    assert (recovered.valid_from, recovered.expires_at) == (0.0, 2.0)
    assert recovered.task_id == history.tasks[0].task_id
    assert late.status_counts == {"ready": 1} and len(runs(backend)) == before


def test_r5_b3_a_write_confirmed_over_is_never_used_again():
    store = calibration(q0={FREQ: dict(SEEDED)})
    b_history = History()
    b_session = session(store, b_history)
    b_plan = plan_of(("freq", ["0"], [TaskCall("CheckFreq", run={"detuning": 3.0})]))
    started = [False]

    def b_publishes_meanwhile(task: BaseTaskResultModel) -> bool:
        if task.status == TaskStatusModel.COMPLETED and not started[0]:
            started[0] = True
            assert b_session.run(b_plan, execution_record=execution("b")).status_counts == {
                "committed": 1
            }
        return False

    a_history = History(fail=b_publishes_meanwhile)
    a_session = session(store, a_history)
    first = a_session.run(
        plan_of(("freq", ["0"], [TaskCall("CheckFreq", run={"detuning": 1.0})])),
        execution_record=execution("a"),
    )
    assert first.status_counts == {"failed": 1}
    assert "superseded" in first.errors["freq:CheckFreq@0"]
    (b_task,) = b_history.tasks
    assert stored(store, "0")[FREQ]["value"] == 8.0
    assert stored(store, "0")[FREQ]["task_id"] == b_task.task_id
    assert [w.code for w in a_history.tasks[-1].warnings] == [
        CALIBRATION_SUPERSEDED,
        V2_STORE_NOT_UPDATED,
    ]
    assert {t.status for t in a_history.tasks} == {TaskStatusModel.COMPLETED}
    assert ("0", FREQ) in a_session.unresolved_keys
    second = a_session.run(
        plan_of(("freq", ["0"], [TaskCall("CheckFreq", call_id="again", run={"detuning": 1.0})])),
        execution_record=execution("a2"),
    )
    assert second.status_counts == {"committed": 1}
    assert a_history.tasks[-1].input_parameters[FREQ]["value"] == 8.0
    assert stored(store, "0")[FREQ]["value"] == 9.0


def test_r6_b1_dependencies_are_the_versions_the_measurement_was_bound_to():
    store, backend = calibration(q0=5.0, q1=4.0, coupling={}), FakeBackend()
    holder: dict[str, V2ExecutionSession] = {}
    moved = [False]

    def input_moves_meanwhile(task: BaseTaskResultModel) -> bool:
        if task.status == TaskStatusModel.COMPLETED and not moved[0]:
            moved[0] = True
            holder["s"].runner.store.commit(("0", FREQ), 6.0, at=0.0, source_op_id="other")
        return False

    running = session(store, History(fail=input_moves_meanwhile), backend=backend)
    holder["s"] = running
    first = running.run(
        plan_of(("cr", ["0-1"], [TaskCall("CheckCR")])), execution_record=execution()
    )
    assert first.status_counts == {"ambiguous": 1}
    assert stored(store, "0-1", "coupling")["cr_amplitude"]["value"] == 1.0
    before = len(runs(backend))
    probe = plan_of(("use", ["0-1"], [TaskCall("UsesCR", update_params=False)]))
    late = running.run(probe, execution_record=execution("late"))
    recovered = running.runner.store.current(("0-1", "cr_amplitude"))
    assert recovered is not None and recovered.value == 1.0
    assert recovered.dependency_versions[("0", FREQ)] == 1
    assert recovered.invalidated_by is not None
    assert late.status_counts == {"ready": 1} and len(runs(backend)) == before


def test_r6_b2_a_failed_read_back_keeps_the_measured_window(monkeypatch: pytest.MonkeyPatch):
    store, clock, backend = calibration(q0=6.0), Clock(), FakeBackend()
    real_resolve = store._resolve

    def settling_fails(key: Any, name: str, change: Any, decide: Any) -> Any:
        if decide is _settled:
            raise OSError("disk gone")
        return real_resolve(key, name, change, decide)

    monkeypatch.setattr(store, "_resolve", settling_fails)
    history = History()
    running = session(store, history, backend=backend, clock=clock)
    measure = TaskCall("CheckFreq", run={"detuning": 1.0}, ttl_s=2.0)
    assert running.run(
        plan_of(("freq", ["0"], [measure])), execution_record=execution()
    ).status_counts == {"failed": 1}
    monkeypatch.undo()
    clock.t += 10.0
    real_read = store.read_settled_parameters
    malformed = [True]

    def first_read_malformed(target: Any, names: Any = None) -> Any:
        data = real_read(target, names)
        if malformed[0] and data is not None and FREQ in data:
            malformed[0] = False
            data[FREQ] = {**data[FREQ], "unit": 12}
        return data

    monkeypatch.setattr(store, "read_settled_parameters", first_read_malformed)
    probe = plan_of(("freq", ["0"], [TaskCall("CheckFreq", call_id="probe", update_params=False)]))
    before = len(runs(backend))
    with pytest.raises(ValueError, match="cannot read back 0"):
        running.run(probe, execution_record=execution("bad"))
    assert len(runs(backend)) == before
    late = running.run(probe, execution_record=execution("late"))
    recovered = running.runner.store.current(("0", FREQ))
    assert recovered is not None and recovered.value == 7.0
    assert (recovered.valid_from, recovered.expires_at) == (0.0, 2.0)
    assert recovered.task_id == history.tasks[0].task_id
    assert late.status_counts == {"ready": 1} and len(runs(backend)) == before


def test_r7_b1_an_absent_input_is_a_dependency_too():
    # Control frequency absent (the task uses its default 5.0), target 4.0.
    store, backend = calibration(q1=4.0, coupling={}), FakeBackend()
    holder: dict[str, V2ExecutionSession] = {}
    moved = [False]

    def input_appears_meanwhile(task: BaseTaskResultModel) -> bool:
        if task.status == TaskStatusModel.COMPLETED and not moved[0]:
            moved[0] = True
            holder["s"].runner.store.commit(("0", FREQ), 6.0, at=0.0, source_op_id="other")
        return False

    running = session(store, History(fail=input_appears_meanwhile), backend=backend)
    holder["s"] = running
    first = running.run(
        plan_of(("cr", ["0-1"], [TaskCall("CheckCR")])), execution_record=execution()
    )
    assert first.status_counts == {"ambiguous": 1}
    assert stored(store, "0-1", "coupling")["cr_amplitude"]["value"] == 1.0
    before = len(runs(backend))
    probe = plan_of(("use", ["0-1"], [TaskCall("UsesCR", update_params=False)]))
    late = running.run(probe, execution_record=execution("late"))
    recovered = running.runner.store.current(("0-1", "cr_amplitude"))
    assert recovered is not None and recovered.value == 1.0
    assert recovered.dependency_versions[("0", FREQ)] == 0
    assert recovered.invalidated_by is not None
    assert late.status_counts == {"ready": 1} and len(runs(backend)) == before


@pytest.mark.parametrize("present", [set(), {"a"}, {"b"}, {"a", "b"}, {"c"}])
def test_r7_b1_dependencies_follow_the_engines_alias_precedence(present: set[str]):
    groups = ((("0", "a"), ("0", "b"), ("0", "c")),)
    op = TaskRun(
        op_id="o",
        step_id="s",
        call_id="T",
        task_name="T",
        sites=("0",),
        reads=frozenset({("0", "a"), ("0", "b"), ("0", "c"), ("0", "plain")}),
        alternatives=groups,
    )
    engine = Engine(
        Device.from_wiring_ir(wiring_rows_to_ir(ROWS), QID_TO_MUX), HardwareProfile("p")
    )

    def holds(key: ParamKey) -> bool:
        return key[1] in present

    assert _relevant_reads(op, holds) == engine.relevant_reads(op, holds)
