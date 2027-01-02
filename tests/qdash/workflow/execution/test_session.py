"""The V2 thin driver: the V2 engine schedules, V1's task runner executes and persists.

Everything is in memory: the calibration state store, task history, provenance, and the
execution record. The real Qubex emulator runs when its plugins are installed.
"""

from __future__ import annotations

import math
import threading
import time
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from typing_extensions import override

from qdash.datamodel.task import NativeExportStatus, QubitTaskModel, TaskStatusModel
from qdash.plugin_sdk import (
    BaseBackend,
    BatchCapability,
    BeforeTaskRunHook,
    CalibrationNoteCapability,
    FigureArtifact,
    InputParameterSpec,
    OutputParameterSpec,
    ParameterExportCapability,
    ParameterModel,
    PostProcessResult,
    RunParameterSpec,
    RunResult,
)
from qdash.plugin_sdk.wiring import wiring_rows_to_ir
from qdash.repository.calibration_state import (
    CalibrationTarget,
    CalibrationWriteOptions,
    InMemoryCalibrationStateStore,
    RevisionedCalibrationStateStore,
)
from qdash.repository.inmemory.chip_history import InMemoryChipHistoryRepository
from qdash.repository.inmemory.execution import InMemoryExecutionRepository
from qdash.repository.inmemory.task_result_history import (
    InMemoryTaskResultHistoryRepository,
    TaskResultHistoryEntry,
)
from qdash.workflow.core import (
    BatchPolicy,
    CalibrationPlan,
    Device,
    HardwareProfile,
    PlanBuilder,
    TaskCall,
    TaskRun,
)
from qdash.workflow.core.resources import Claim, ResourceSpec
from qdash.workflow.execution import session as session_module
from qdash.workflow.execution.record.record import ExecutionRecord
from qdash.workflow.execution.session import (
    QUARANTINE_NOTE_KEY,
    ExecutionSession,
    HistoryTaskResultProvider,
    SessionFingerprint,
    validate_plan,
)
from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.execution.task.results.native_export_reconciler import NativeExportReconciler
from qdash.workflow.execution.task.results.provenance_recorder import ProvenanceRecorder
from qdash.workflow.execution.task.results.result_saver import ResultSaver
from qdash.workflow.planning import task_spec_from_base_task

from ..core.fakes import (
    FAKE_BATCHES,
    FREQ,
    QID_TO_MUX,
    REGISTRY,
    ROWS,
    AmplitudeRunner,
    CheckAmplitude,
    CheckFreq,
    FakeBackend,
    FakeModes,
    FakeTask,
    store_unreadable,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

    from qdash.datamodel.execution import ExecutionModel
    from qdash.datamodel.task import BaseTaskResultModel
    from qdash.plugin_sdk import ParamsUpdater, TaskDescriptorProtocol
    from qdash.repository.calibration_state import CalibrationWriteResult
    from qdash.repository.calibration_state._atomic import Attribution
    from qdash.repository.daily_history import SnapshotSource
    from qdash.workflow.core.operation import ParamKey

PROJECT, CHIP, USER = "proj", "chip", "alice"


class History(InMemoryTaskResultHistoryRepository):
    """V1's in-memory task history, with the lookups the driver and tests use; it also keeps
    run parameters, which MongoDB stores and the in-memory entry does not."""

    def __init__(self) -> None:
        super().__init__()
        self.run_parameters: dict[str, dict[str, Any]] = {}

    @override
    def save(self, task: BaseTaskResultModel, execution_model: ExecutionModel) -> None:
        super().save(task, execution_model)
        self.run_parameters[task.task_id] = dict(task.run_parameters)

    def set_source_task_id(
        self, *, project_id: str | None, task_id: str, source_task_id: str
    ) -> None:
        """Not used by V2 runs."""

    def final(self, name: str, qid: str) -> TaskResultHistoryEntry:
        return next(e for e in reversed(self.get_all()) if e.name == name and e.qid == qid)

    def find_by_task_id(self, *, project_id: str, task_id: str) -> Any:
        found = [e for e in self.get_all() if e.task_id == task_id and e.project_id == project_id]
        if not found:
            return None
        return SimpleNamespace(
            input_parameters=found[-1].input_parameters,
            run_parameters=self.run_parameters.get(task_id, {}),
        )


@dataclass
class Provenance:
    """In-memory PROV-DM repositories recording what V1's ``ProvenanceRecorder`` creates."""

    activities: list[dict[str, Any]] = field(default_factory=list)
    versions: list[dict[str, Any]] = field(default_factory=list)

    def create_activity(self, **kwargs: Any) -> Any:
        self.activities.append(kwargs)

    def create_version(self, **kwargs: Any) -> Any:
        self.versions.append(kwargs)
        return SimpleNamespace(entity_id=f"{kwargs['parameter_name']}@{kwargs['qid']}")

    def get_current(self, *args: Any, **kwargs: Any) -> Any:
        return None

    def get_by_entity_id(self, entity_id: str) -> Any:
        return None

    def create_relation(self, **kwargs: Any) -> Any:
        return None


@dataclass
class Updater:
    fail: bool = False
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def update(self, qid: str, output_parameters: dict[str, Any]) -> set[str]:
        if self.fail:
            raise OSError("params file is read-only")
        self.calls.append((qid, output_parameters))
        return {f"{qid}.yaml"}


@dataclass(frozen=True)
class Export(ParameterExportCapability):
    updater: Updater

    @override
    def create_params_updater(self, chip_id: str | None = None) -> ParamsUpdater | None:
        return self.updater


@dataclass(frozen=True)
class Notes(CalibrationNoteCapability):
    calls: list[str]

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
        self.calls.append(f"{type(task).__name__}@{qid}")


class Recording(FakeBackend):
    """A fake backend that records its session's disconnects and reconnects."""

    @override
    def disconnect(self) -> None:
        self.events.append(("disconnect",))


def with_capabilities(*extra: Any) -> FakeBackend:
    """The recording fake with ``extra`` capabilities; a ``BatchCapability`` among them
    replaces the fake's own."""
    batches = () if any(isinstance(c, BatchCapability) for c in extra) else (FAKE_BATCHES,)

    class Capable(Recording):
        capabilities: ClassVar[tuple[Any, ...]] = (FakeModes(), *batches, *extra)

    return Capable()


class WithArtifacts(CheckFreq):
    name = "WithArtifacts"

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(
            outputs={FREQ: run_result.raw_result},
            figures=[FigureArtifact.from_plotly_json({"data": [], "layout": {}})],
        )


class Timed(CheckFreq):
    """CheckFreq that takes ``DELAYS[(qid, step)]`` seconds and logs when it ran."""

    name = "Timed"
    DELAYS: ClassVar[dict[tuple[str, int], float]] = {}
    run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
        **CheckFreq.run_spec,
        "step": RunParameterSpec(value_type="int", default=1),
    }

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        assert isinstance(backend, FakeBackend)
        step = int(self.run_float("step"))
        backend.events.append(("start", step, qid, time.monotonic()))
        time.sleep(self.DELAYS.get((qid, step), 0.0))
        backend.events.append(("end", step, qid, time.monotonic()))
        return super().run(backend, qid)


class DeviceLost(RuntimeError):
    """The box stopped answering mid-sequence: the device state is unknown."""

    abort_batch_retry = True


class LosesTheDevice(CheckFreq):
    """A measurement after which the device state is unknown."""

    name = "LosesTheDevice"

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        raise DeviceLost("box timed out mid-sequence")


class Interrupted(CheckFreq):
    """The operator stops the run while this task measures."""

    name = "Interrupted"

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        raise KeyboardInterrupt


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class TakesLong(CheckFreq):
    """A measurement that takes ``CLOCK``'s time forward by ``SECONDS``."""

    name = "TakesLong"
    CLOCK: ClassVar[Clock] = Clock()
    SECONDS: ClassVar[float] = 0.0

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        type(self).CLOCK.t += type(self).SECONDS
        return super().run(backend, qid)


class RejectsOne(CheckAmplitude):
    """A fused measurement whose analysis rejects qubit 1."""

    name = "RejectsOne"

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        if qid == "1":
            return self.reject("fit failed")
        return super().postprocess(backend, qid, run_result)


TASKS = {
    **REGISTRY,
    "WithArtifacts": WithArtifacts,
    "Timed": Timed,
    "LosesTheDevice": LosesTheDevice,
    "Interrupted": Interrupted,
    "TakesLong": TakesLong,
    "RejectsOne": RejectsOne,
}


def calibration(
    coupling: bool = False, *, into: InMemoryCalibrationStateStore | None = None, **qubits: float
) -> InMemoryCalibrationStateStore:
    store = into if into is not None else InMemoryCalibrationStateStore()
    for qid in ("0", "1", "2", "3"):
        value = qubits.get(f"q{qid}")
        data = {FREQ: {"value": value, "unit": ""}} if value is not None else {}
        store.seed(CalibrationTarget(PROJECT, CHIP, qid, "qubit"), data)
    if coupling:
        store.seed(CalibrationTarget(PROJECT, CHIP, "0-1", "coupling"), {})
    return store


def stored(store: InMemoryCalibrationStateStore, qid: str, kind: Any = "qubit") -> dict[str, Any]:
    return store.read_parameters(CalibrationTarget(PROJECT, CHIP, qid, kind)) or {}


def revision(store: InMemoryCalibrationStateStore, qid: str, name: str, chip: str = CHIP) -> int:
    """The database revision of ``name`` on qubit ``qid``."""
    read = store.read_parameters_with_revisions(CalibrationTarget(PROJECT, chip, qid, "qubit"))
    assert read is not None
    return read[1][name]


def execution(execution_id: str = "20261230-001", project_id: str | None = PROJECT) -> Any:
    record = ExecutionRecord.create(
        username=USER,
        execution_id=execution_id,
        calib_data_path="/tmp/unused",
        chip_id=CHIP,
        project_id=project_id,
        repository=InMemoryExecutionRepository(),
    )
    record.save()
    return record


def plan_of(*steps: tuple[str, list[str], list[TaskCall]]) -> CalibrationPlan:
    builder = PlanBuilder("v2")
    names = {call.name for _step, _targets, calls in steps for call in calls}
    for step, targets, calls in steps:
        if any("-" in t for t in targets):
            builder.add_2q(step, targets, calls)
        else:
            builder.add_1q(step, targets, calls)
    # The modes FakeBackend's session-mode capability gives, as plan_from_calls applies them.
    modes = {name: FakeModes().task_mode(name) or "qubit" for name in names}
    return builder.build(
        {name: task_spec_from_base_task(TASKS[name], mode=modes[name]) for name in names}
    )


def session(
    store: RevisionedCalibrationStateStore,
    tmp_path: Path,
    *,
    history: History | None = None,
    backend: FakeBackend | None = None,
    provenance: Provenance | None = None,
    **kwargs: Any,
) -> tuple[ExecutionSession, History]:
    history = history if history is not None else History()
    recorder = TaskHistoryRecorder(
        history,
        InMemoryChipHistoryRepository(),
        ProvenanceRecorder(provenance, provenance, provenance) if provenance is not None else None,
    )
    kwargs.setdefault("qid_to_mux", QID_TO_MUX)
    running = ExecutionSession(
        backend or Recording(),
        state_store=store,
        history=recorder,
        username=USER,
        chip_id=CHIP,
        calib_dir=str(tmp_path),
        task_registry=TASKS,
        **kwargs,
    )
    return running, history


def runs(backend: FakeBackend) -> list[Any]:
    return [e for e in backend.events if e[0] in ("run", "batch", "start")]


def test_a_plan_runs_and_persists_through_the_v1_stack(tmp_path: Path):
    store, provenance, updater, notes = calibration(q0=5.0, q1=4.0), Provenance(), Updater(), []
    backend = with_capabilities(Export(updater), Notes(notes))
    running, history = session(store, tmp_path, backend=backend, provenance=provenance)
    plan = plan_of(("freq", ["0", "1"], [TaskCall("WithArtifacts", run={"detuning": 1.0})]))
    summary = running.run(plan, execution_record=execution())
    assert summary.status_counts == {"succeeded": 2}
    final = history.final("WithArtifacts", "0")
    assert final.status == TaskStatusModel.COMPLETED
    assert final.figure_path or final.json_figure_path
    assert final.output_parameters[FREQ]["database_updated"] is True
    assert stored(store, "0")[FREQ]["value"] == 6.0
    assert stored(store, "0")[FREQ]["task_id"] == final.task_id
    held = running.store.current(("0", FREQ))
    assert held is not None and held.value == 6.0
    assert running.last_revisions[("0", FREQ)] == (True, revision(store, "0", FREQ))
    assert running.last_task_ids["0"] == final.task_id
    assert (FREQ, "0", final.task_id) in {
        (v["parameter_name"], v["qid"], v["task_id"]) for v in provenance.versions
    }
    assert final.native_export is not None
    assert final.native_export.status == NativeExportStatus.COMPLETED
    assert sorted(qid for qid, _ in updater.calls) == ["0", "1"]
    assert sorted(notes) == ["WithArtifacts@0", "WithArtifacts@1"]


def test_a_failed_export_is_recovered_by_the_reconciler_without_measuring(tmp_path: Path):
    store, failing = calibration(q0=5.0), Updater(fail=True)
    backend = with_capabilities(Export(failing))
    running, history = session(store, tmp_path, backend=backend)
    plan = plan_of(("freq", ["0"], [TaskCall("CheckFreq", run={"detuning": 1.0})]))
    assert running.run(plan, execution_record=execution()).status_counts == {"succeeded": 1}
    record = history.final("CheckFreq", "0").native_export
    assert record is not None and record.status == NativeExportStatus.FAILED
    measured = len(runs(backend))
    working = Updater()
    outcomes = NativeExportReconciler(
        store, task_result_repo=history, updater_resolver=lambda _project, _record: working
    ).reconcile_pending_exports(project_id=PROJECT, chip_id=CHIP, allow_unverified_retry=True)
    assert [(o.previous_status, o.record.status) for o in outcomes] == [
        (NativeExportStatus.FAILED, NativeExportStatus.COMPLETED)
    ]
    assert outcomes[0].exported_parameters == (FREQ,)
    ((qid, parameters),) = working.calls
    assert qid == "0" and parameters[FREQ]["value"] == 6.0
    assert len(runs(backend)) == measured


def test_a_rejected_result_is_never_published(tmp_path: Path):
    store, updater, notes = calibration(q0=5.0), Updater(), []
    backend = with_capabilities(Export(updater), Notes(notes))
    running, history = session(store, tmp_path, backend=backend)
    plan = plan_of(("reject", ["0"], [TaskCall("Rejecting"), TaskCall("CheckFreq")]))
    summary = running.run(plan, execution_record=execution())
    assert summary.status_counts == {"failed": 1, "skipped": 1}
    assert "fit failed" in summary.errors["reject:Rejecting@0"]
    assert stored(store, "0")[FREQ] == {"value": 5.0, "unit": ""}
    final = history.final("Rejecting", "0")
    assert final.status == TaskStatusModel.FAILED and final.native_export is None
    assert updater.calls == []
    # V1 records every attempt in the backend's calibration note, rejected ones included.
    assert notes == ["Rejecting@0"]
    held = running.store.current(("0", FREQ))
    assert held is not None and held.value == 5.0


def test_v1_readers_see_committed_values_only(tmp_path: Path):
    store = calibration(q0=5.0, q2=5.0)
    seen: list[Any] = []

    class Peeks(CheckFreq):
        name = "Peeks"

        @override
        def run(self, backend: BaseBackend, qid: str) -> RunResult:
            seen.append(stored(store, "0")[FREQ]["value"])
            return super().run(backend, qid)

    TASKS["Peeks"] = Peeks
    running, _ = session(store, tmp_path)
    plan = plan_of(
        ("first", ["0"], [TaskCall("CheckFreq", run={"detuning": 1.0})]),
        ("reject", ["2"], [TaskCall("Rejecting")]),
        ("peek", ["0"], [TaskCall("Peeks", call_id="peek")]),
    )
    running.run(plan, execution_record=execution())
    assert seen == [6.0]
    assert stored(store, "2")[FREQ]["value"] == 5.0


def test_an_external_update_between_runs_is_read_and_invalidates_nothing(tmp_path: Path):
    store = calibration(q0=5.0)
    running, history = session(store, tmp_path)
    plan = plan_of(
        ("freq", ["0"], [TaskCall("CheckFreq")]),
        ("amp", ["0"], [TaskCall("CheckAmplitude")]),
    )
    assert running.run(plan, execution_record=execution()).status_counts == {"succeeded": 2}
    amplitude = running.store.current(("0", "amplitude"))
    assert amplitude is not None and amplitude.invalidated_by is None
    options = CalibrationWriteOptions(username="bob", source="workflow")
    target = CalibrationTarget(PROJECT, CHIP, "0", "qubit")
    store.apply_parameters(target, {FREQ: {"value": 9.0, "unit": ""}}, options)
    probe = plan_of(("probe", ["0"], [TaskCall("CheckFreq", call_id="p", update_params=False)]))
    assert running.run(probe, execution_record=execution("2")).status_counts == {"succeeded": 1}
    freq = running.store.current(("0", FREQ))
    assert freq is not None and freq.value == 9.0
    kept = running.store.current(("0", "amplitude"))
    assert kept is not None and kept.invalidated_by is None
    assert running.store.ancestry(("0", "amplitude"))["0", FREQ] == freq.version - 1
    assert history.final("CheckFreq", "0").input_parameters[FREQ].value == 9.0


def test_a_deleted_parameter_becomes_missing(tmp_path: Path):
    store = calibration(q0=5.0)
    running, _ = session(store, tmp_path)
    running.run(plan_of(("f", ["0"], [TaskCall("CheckFreq")])), execution_record=execution())
    options = CalibrationWriteOptions(username="bob", source="workflow")
    store.delete_parameter(CalibrationTarget(PROJECT, CHIP, "0", "qubit"), FREQ, options)
    running.sync(PROJECT, ["0"])
    gone = running.store.current(("0", FREQ))
    assert gone is not None and gone.value is None


def disjoint_device() -> Device:
    return Device.from_wiring_ir(wiring_rows_to_ir(ROWS), QID_TO_MUX)


def test_independent_qubits_run_concurrently_without_a_step_barrier(tmp_path: Path):
    Timed.DELAYS.clear()
    Timed.DELAYS[("2", 1)] = 0.4
    store, backend = calibration(q0=5.0, q2=5.0), Recording()
    running, _ = session(store, tmp_path, backend=backend, max_workers=2, session_reuse="safe")
    plan = plan_of(
        ("one", ["0", "2"], [TaskCall("Timed", call_id="one", run={"step": 1})]),
        ("two", ["0", "2"], [TaskCall("Timed", call_id="two", run={"step": 2})]),
    )
    summary = running.run(plan, execution_record=execution())
    assert summary.status_counts == {"succeeded": 4}
    assert summary.peak_concurrency == 2
    at = {(e[0], e[1], e[2]): e[3] for e in backend.events if e[0] in ("start", "end")}
    # The fast qubit starts its second task while the slow one is still on its first.
    assert at[("start", 2, "0")] < at[("end", 1, "2")]
    assert stored(store, "2")[FREQ]["value"] == 5.0


class PyMongoError(Exception):
    """Named as PyMongo's base error, which V1 classifies as a persistence failure."""


class AutoReconnect(PyMongoError):
    pass


class DropsTargetOne(InMemoryCalibrationStateStore):
    """Loses the database connection when the second target of a batch is written."""

    @override
    def apply_parameters(
        self, target: CalibrationTarget, parameters: Mapping[str, Any], options: Any
    ) -> CalibrationWriteResult:
        if target.qid == "1" and "amplitude" in parameters:
            raise AutoReconnect("connection reset")
        return super().apply_parameters(target, parameters, options)


def test_a_target_persisted_before_a_batch_persistence_failure_stands(tmp_path: Path):
    store = calibration(into=DropsTargetOne(), q0=5.0, q1=6.0)
    running, history = session(
        store, tmp_path, profile=HardwareProfile("fake", max_batch_size=8),
        policy=BatchPolicy(), device=disjoint_device(),
    )  # fmt: skip
    plan = plan_of(("amp", ["0", "1"], [TaskCall("CheckAmplitude")]))
    summary = running.run(plan, execution_record=execution())
    assert summary.batches_executed == 1
    assert summary.status_counts == {"succeeded": 1, "failed": 1}
    assert summary.failed_ops == ("amp:CheckAmplitude@1",)
    assert "connection reset" in summary.errors["amp:CheckAmplitude@1"]
    # Target 0 was measured and persisted before target 1 failed: V2 holds its write.
    key = ("0", "amplitude")
    record = running.store.current(key)
    assert record is not None and record.value == 0.5 and record.invalidated_by is None
    assert running.last_revisions[key] == (True, revision(store, "0", "amplitude"))
    assert running.last_task_ids["0"] == history.final("CheckAmplitude", "0").task_id
    assert running.store.current(("1", "amplitude")) is None


def test_a_task_publishing_elsewhere_than_planned_never_runs(tmp_path: Path):
    class Drifted(CheckFreq):
        name = "Drifted"
        output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {FREQ: OutputParameterSpec()}

    TASKS["Drifted"] = Drifted
    store, backend = calibration(q0=5.0), Recording()
    running, _ = session(store, tmp_path, backend=backend)
    plan = plan_of(("f", ["0"], [TaskCall("Drifted", run={"detuning": 1.0})]))
    # The task publishes one more name than when it was planned.
    Drifted.output_spec = {FREQ: OutputParameterSpec(publish_targets=(FREQ, "extra"))}
    summary = running.run(plan, execution_record=execution())
    assert summary.status_counts == {"failed": 1} and summary.batches_executed == 0
    error = summary.errors["f:Drifted@0"]
    assert "publishes elsewhere than planned" in error and "('0', 'extra')" in error
    # Refused before any hardware or database work.
    assert runs(backend) == []
    assert "extra" not in stored(store, "0") and stored(store, "0")[FREQ]["value"] == 5.0


def test_a_write_its_op_did_not_verify_is_never_read_as_valid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    original = ResultSaver._new_export_record

    def fails_for_frequency(saver: ResultSaver, task: Any, *args: Any) -> Any:
        if task.get_name() == "CheckFreq":
            raise RuntimeError("export record could not be built")
        return original(saver, task, *args)

    monkeypatch.setattr(ResultSaver, "_new_export_record", fails_for_frequency)
    store, backend = calibration(q0=5.0), Recording()
    running, _ = session(store, tmp_path, backend=backend)
    plan = plan_of(
        ("f", ["0"], [TaskCall("CheckFreq", run={"detuning": 1.0}, ttl_s=100.0)]),
        ("a", ["0"], [TaskCall("CheckAmplitude")]),
    )
    plan = replace(plan, ops=tuple(replace(op, on_failure="continue") for op in plan.ops))
    summary = running.run(plan, execution_record=execution())
    # The write reached the database, but the op failed after it: it is held, invalid.
    assert summary.status_counts == {"failed": 1, "ready": 1}
    assert stored(store, "0")[FREQ]["value"] == 6.0
    held = running.store.current(("0", FREQ))
    assert held is not None and held.value == 6.0
    assert held.invalidated_by == "f:CheckFreq@0: written but not verified"
    assert running.last_revisions[("0", FREQ)] == (True, revision(store, "0", FREQ))
    # Neither the reader that continues after it, nor a later run, measures with it.
    again = running.run(
        plan_of(("a", ["0"], [TaskCall("CheckAmplitude", call_id="again")])),
        execution_record=execution("2"),
    )
    assert again.status_counts == {"ready": 1}
    assert not [e for e in runs(backend) if "CheckAmplitude" in e]
    # A new revision in the database is read as any other.
    store.apply_parameters(
        CalibrationTarget(PROJECT, CHIP, "0", "qubit"),
        {FREQ: {"value": 6.5, "unit": ""}},
        CalibrationWriteOptions(username="bob", source="workflow"),
    )
    running.sync(PROJECT, ["0"])
    fresh = running.store.current(("0", FREQ))
    assert fresh is not None and fresh.invalidated_by is None and fresh.value == 6.5


class LosesTargetOneHistory(History):
    """The history store fails when target 1's completed run is recorded."""

    @override
    def save(self, task: BaseTaskResultModel, execution_model: ExecutionModel) -> None:
        completed = task.status == TaskStatusModel.COMPLETED
        if isinstance(task, QubitTaskModel) and task.qid == "1" and completed:
            raise OSError("history disk full")
        super().save(task, execution_model)


@pytest.mark.parametrize("workers", [1, 2])
def test_a_target_whose_history_was_not_recorded_fails_and_spoils_the_session(
    tmp_path: Path, workers: int
):
    store = calibration(q0=5.0, q1=6.0)
    running, history = session(
        store, tmp_path, history=LosesTargetOneHistory(), session_reuse="safe",
        profile=HardwareProfile("fake", max_batch_size=8), policy=BatchPolicy(),
        device=disjoint_device(), max_workers=workers,
    )  # fmt: skip
    plan = plan_of(("amp", ["0", "1"], [TaskCall("CheckAmplitude")]))
    record = execution()
    summary = running.run(plan, execution_record=record)
    # The execution record keeps target 0's value, never target 1's unrecorded one.
    assert record.calib_data.qubit["0"]["amplitude"].value == 0.5
    assert "amplitude" not in record.calib_data.qubit.get("1", {})
    assert summary.batches_executed == 1
    assert summary.status_counts == {"succeeded": 1, "failed": 1}
    assert "history was not recorded" in summary.errors["amp:CheckAmplitude@1"]
    assert "history disk full" in summary.errors["amp:CheckAmplitude@1"]
    assert running.freshness.spoiled
    # Target 0 completed before: its write stands.
    done = running.store.current(("0", "amplitude"))
    assert done is not None and done.invalidated_by is None
    assert running.last_revisions["0", "amplitude"] == (True, revision(store, "0", "amplitude"))
    assert running.last_task_ids["0"] == history.final("CheckAmplitude", "0").task_id
    # Target 1's write reached the database, unrecorded: held, invalid.
    held = running.store.current(("1", "amplitude"))
    assert held is not None and held.invalidated_by is not None
    assert running.last_revisions[("1", "amplitude")] == (
        True,
        revision(store, "1", "amplitude"),
    )


class LosesTheAck(InMemoryCalibrationStateStore):
    """Applies the first frequency write to qubit 0, then loses the acknowledgment."""

    def __init__(self) -> None:
        super().__init__()
        self.lost = False

    @override
    def apply_parameters(
        self, target: CalibrationTarget, parameters: Mapping[str, Any], options: Any
    ) -> CalibrationWriteResult:
        written = super().apply_parameters(target, parameters, options)
        if target.qid == "0" and FREQ in parameters and not self.lost:
            self.lost = True
            raise AutoReconnect("acknowledgment lost")
        return written


def test_a_write_whose_acknowledgment_was_lost_is_held_invalid(tmp_path: Path):
    clock, backend = Clock(), Recording()
    store = calibration(into=LosesTheAck(), q0=5.0)
    running, _ = session(store, tmp_path, backend=backend, clock=clock)
    plan = plan_of(
        ("f", ["0"], [TaskCall("CheckFreq", run={"detuning": 1.0}, ttl_s=100.0)]),
        ("a", ["0"], [TaskCall("CheckAmplitude")]),
    )
    plan = replace(plan, ops=tuple(replace(op, on_failure="continue") for op in plan.ops))
    summary = running.run(plan, execution_record=execution())
    assert summary.status_counts == {"failed": 1, "ready": 1}
    # The write landed though V1 never learned it: held at that revision, invalid.
    assert stored(store, "0")[FREQ]["value"] == 6.0
    held = running.store.current(("0", FREQ))
    assert held is not None and held.value == 6.0
    assert held.invalidated_by == "f:CheckFreq@0: written but not verified"
    assert running.last_revisions[("0", FREQ)] == (True, revision(store, "0", FREQ))
    # Long past the TTL, a later run still never measures with it.
    clock.t += 1000.0
    again = running.run(
        plan_of(("a", ["0"], [TaskCall("CheckAmplitude", call_id="again")])),
        execution_record=execution("2"),
    )
    assert again.status_counts == {"ready": 1}
    assert not [e for e in runs(backend) if "CheckAmplitude" in e]
    store.apply_parameters(
        CalibrationTarget(PROJECT, CHIP, "0", "qubit"),
        {FREQ: {"value": 6.5, "unit": ""}},
        CalibrationWriteOptions(username="bob", source="workflow"),
    )
    running.sync(PROJECT, ["0"])
    fresh = running.store.current(("0", FREQ))
    assert fresh is not None and fresh.invalidated_by is None and fresh.value == 6.5


def test_a_calibration_never_refines_a_write_that_was_not_verified(tmp_path: Path) -> None:
    backend, store = Recording(), calibration(into=LosesTheAck(), q0=5.0)
    running, _ = session(store, tmp_path, backend=backend)
    refine = {"detuning": 1.0}
    plan = plan_of(
        ("f", ["0"], [TaskCall("CheckFreq", run=refine, on_failure="continue")]),
        ("g", ["0"], [TaskCall("CheckFreq", run=refine)]),
    )
    summary = running.run(plan, execution_record=execution())
    again = running.run(
        plan_of(("h", ["0"], [TaskCall("CheckFreq", run=refine)])),
        execution_record=execution("2"),
    )

    # Neither the next op of the run nor the next run refines the 6.0 nobody verified.
    reason = "input parameter invalidated: qubit_frequency@0 (by f:CheckFreq@0: written but not verified)"
    assert summary.status_counts == {"failed": 1, "ready": 1}
    assert summary.errors["g:CheckFreq@0"] == reason
    assert again.status_counts == {"ready": 1} and again.errors["h:CheckFreq@0"] == reason
    assert len(runs(backend)) == 1 and stored(store, "0")[FREQ]["value"] == 6.0
    held = running.store.current(("0", FREQ))
    assert held is not None and held.invalidated_by is not None


def test_a_stored_value_that_cannot_be_read_never_starts_a_calibration(tmp_path: Path) -> None:
    backend, store = Recording(), calibration(q0=5.0)
    target = CalibrationTarget(PROJECT, CHIP, "0", "qubit")
    store.apply_parameters(
        target,
        {FREQ: {"value": 5.5, "unit": ""}},
        CalibrationWriteOptions(username="bob", source="workflow"),
    )
    running, _ = session(store, tmp_path, backend=backend)
    running.sync(PROJECT, ["0"])
    store_unreadable(store, target, FREQ)

    summary = running.run(
        plan_of(("f", ["0"], [TaskCall("CheckFreq")])), execution_record=execution()
    )

    assert summary.status_counts == {"ready": 1} and runs(backend) == []
    held = running.store.current(("0", FREQ))
    assert held is not None and held.value == 5.5
    assert held.invalidated_by == "unreadable database value"


@pytest.mark.parametrize("task", ["CheckAmplitude", "CheckFreq"], ids=["batch", "self-refining"])
def test_an_unreadable_value_first_seen_by_a_fresh_session_is_never_measured_with(
    tmp_path: Path, task: str
) -> None:
    backend, store = Recording(), calibration(q1=5.0)
    target = CalibrationTarget(PROJECT, CHIP, "0", "qubit")
    store_unreadable(store, target, FREQ)
    running, _ = session(
        store, tmp_path, backend=backend, profile=HardwareProfile("fake", max_batch_size=8),
        policy=BatchPolicy(), device=disjoint_device(),
    )  # fmt: skip

    summary = running.run(
        plan_of(("s", ["0", "1"], [TaskCall(task)])), execution_record=execution()
    )

    # Qubit 1 is measured without the qubit it would have shared a batch with.
    assert summary.status_counts == {"ready": 1, "succeeded": 1}
    assert summary.errors[f"s:{task}@0"] == (
        "input parameter invalidated: qubit_frequency@0 (by unreadable database value)"
    )
    assert summary.batches_executed == 1 and len(runs(backend)) == 1
    assert stored(store, "0") == {FREQ: {"value": True, "unit": ""}}

    store.apply_parameters(
        target,
        {FREQ: {"value": 5.0, "unit": ""}},
        CalibrationWriteOptions(username="bob", source="workflow"),
    )
    again = running.run(
        plan_of(("t", ["0", "1"], [TaskCall(task)])), execution_record=execution("2")
    )
    assert again.status_counts == {"succeeded": 2}, again.errors
    if task == "CheckAmplitude":
        assert again.batches_executed == 1


class SwapsOutputs(CheckAmplitude):
    """Publishes output ``a`` as ``left`` and ``b`` as ``right``, measuring many targets."""

    name = "SwapsOutputs"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        "a": OutputParameterSpec(publish_targets=("left",)),
        "b": OutputParameterSpec(publish_targets=("right",)),
    }

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs={"a": 1.0, "b": 2.0})


SWAPPED = {
    "a": OutputParameterSpec(publish_targets=("right",)),
    "b": OutputParameterSpec(publish_targets=("left",)),
}


def swapped_on(site: str) -> tuple[tuple[str, tuple[ParamKey, ...]], ...]:
    return (("a", ((site, "right"),)), ("b", ((site, "left"),)))


@pytest.mark.parametrize("where", ["task", "second-op"])
def test_outputs_swapping_destinations_are_refused_before_any_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
):
    TASKS["SwapsOutputs"] = SwapsOutputs
    store, backend = calibration(q0=5.0, q1=6.0), Recording()
    running, _ = session(
        store, tmp_path, backend=backend, profile=HardwareProfile("fake", max_batch_size=8),
        policy=BatchPolicy(), device=disjoint_device(),
    )  # fmt: skip
    plan = plan_of(("two", ["0", "1"], [TaskCall("SwapsOutputs")]))
    if where == "task":
        # The same parameters, each now written from the other output.
        monkeypatch.setattr(SwapsOutputs, "output_spec", SWAPPED)
    else:
        # Only the second op of the fused batch was planned otherwise.
        first, second = plan.ops
        plan = replace(plan, ops=(first, replace(second, output_writes=swapped_on("1"))))
    summary = running.run(plan, execution_record=execution())
    assert summary.status_counts == {"failed": 2} and summary.batches_executed == 0
    culprit = "two:SwapsOutputs@0" if where == "task" else "two:SwapsOutputs@1"
    assert all(
        f"{culprit}: SwapsOutputs publishes its outputs" in e for e in summary.errors.values()
    )
    assert not [e for e in runs(backend) if "SwapsOutputs" in e]
    for qid in ("0", "1"):
        assert not {"left", "right"} & set(stored(store, qid))


class LandsLater(InMemoryCalibrationStateStore):
    """Holds back the first frequency write to qubit 0 and loses its acknowledgment; the
    write lands only when :meth:`land` is called."""

    def __init__(self) -> None:
        super().__init__()
        self.held: tuple[CalibrationTarget, dict[str, Any], Any] | None = None
        self.delayed = False

    @override
    def apply_parameters(
        self, target: CalibrationTarget, parameters: Mapping[str, Any], options: Any
    ) -> CalibrationWriteResult:
        if target.qid == "0" and FREQ in parameters and not self.delayed:
            self.delayed = True
            self.held = (target, dict(parameters), options)
            raise AutoReconnect("acknowledgment lost")
        return super().apply_parameters(target, parameters, options)

    def land(self) -> None:
        assert self.held is not None
        super().apply_parameters(*self.held)


def test_a_write_landing_after_its_read_back_is_held_invalid(tmp_path: Path):
    store, backend = LandsLater(), Recording()
    calibration(into=store, q0=5.0)
    running, history = session(store, tmp_path, backend=backend)
    plan = plan_of(("f", ["0"], [TaskCall("CheckFreq", run={"detuning": 1.0})]))
    assert running.run(plan, execution_record=execution()).status_counts == {"failed": 1}
    # The read-back found the database unchanged: nothing had landed yet.
    still = running.store.current(("0", FREQ))
    assert still is not None and still.value == 5.0 and still.invalidated_by is None
    failed_task = history.final("CheckFreq", "0").task_id
    store.land()
    assert stored(store, "0")[FREQ]["value"] == 6.0
    assert stored(store, "0")[FREQ]["task_id"] == failed_task
    later = running.run(
        plan_of(("a", ["0"], [TaskCall("CheckAmplitude")])), execution_record=execution("2")
    )
    # The late value carries the failed task's ID: held invalid, never measured with.
    assert later.status_counts == {"ready": 1}
    assert not [e for e in runs(backend) if "CheckAmplitude" in e]
    held = running.store.current(("0", FREQ))
    assert held is not None and held.value == 6.0
    assert held.invalidated_by == "f:CheckFreq@0: written but not verified"
    assert not running.unverified_writes.get(("0", FREQ)).tasks
    # A newer value from anyone else is read as valid.
    store.apply_parameters(
        CalibrationTarget(PROJECT, CHIP, "0", "qubit"),
        {FREQ: {"value": 6.5, "unit": ""}},
        CalibrationWriteOptions(username="bob", source="workflow"),
    )
    running.sync(PROJECT, ["0"])
    fresh = running.store.current(("0", FREQ))
    assert fresh is not None and fresh.invalidated_by is None and fresh.value == 6.5


class SwappingRunner(AmplitudeRunner):
    """Swaps ``SwapsOutputs``' destinations while it measures."""

    @override
    def run(self, backend: Any, qids: list[str]) -> RunResult:
        SwapsOutputs.output_spec = SWAPPED
        return super().run(backend, qids)


@pytest.mark.parametrize("when", ["recreate", "measurement"])
def test_outputs_swapped_after_the_batch_started_are_never_persisted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, when: str
):
    TASKS["SwapsOutputs"] = SwapsOutputs
    monkeypatch.setattr(SwapsOutputs, "output_spec", dict(SwapsOutputs.output_spec))

    def recreate_swapping(_backend: Any, _fingerprint: SessionFingerprint) -> None:
        if when == "recreate":
            SwapsOutputs.output_spec = SWAPPED

    if when == "measurement":
        monkeypatch.setattr(SwapsOutputs, "batch_runner", property(lambda _: SwappingRunner()))
    store, backend = calibration(q0=5.0, q1=6.0, q2=5.0), Recording()
    running, _ = session(
        store, tmp_path, backend=backend, profile=HardwareProfile("fake", max_batch_size=8),
        policy=BatchPolicy(), device=disjoint_device(), recreate=recreate_swapping,
    )  # fmt: skip
    plan = plan_of(
        ("f", ["2"], [TaskCall("CheckFreq")]),
        ("two", ["0", "1"], [TaskCall("SwapsOutputs")]),
    )
    summary = running.run(plan, execution_record=execution())
    assert summary.status_counts == {"succeeded": 1, "failed": 2}
    reason = "not measured" if when == "recreate" else "not written"
    assert all(reason in summary.errors[f"two:SwapsOutputs@{q}"] for q in ("0", "1"))
    for qid in ("0", "1"):
        assert not {"left", "right"} & set(stored(store, qid))


class EmitsExtra(CheckFreq):
    """Also reports an output it does not declare."""

    name = "EmitsExtra"

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs={FREQ: run_result.raw_result, "extra": 9.0})


@pytest.mark.parametrize("workers", [1, 2])
def test_an_undeclared_output_of_a_failed_op_leaves_the_record_as_it_was(
    tmp_path: Path, workers: int
):
    TASKS["EmitsExtra"] = EmitsExtra
    store = calibration(q0=5.0)
    running, _ = session(store, tmp_path, max_workers=workers, device=disjoint_device())
    record = execution()
    record.calib_data.qubit["0"] = {"extra": ParameterModel(value=0.8)}
    plan = plan_of(("e", ["0"], [TaskCall("EmitsExtra", run={"detuning": 1.0})]))
    summary = running.run(plan, execution_record=record)
    assert summary.status_counts == {"failed": 1}, summary.errors
    assert record.calib_data.qubit["0"]["extra"].value == 0.8
    assert FREQ not in record.calib_data.qubit["0"]


class ReplacedMeanwhile(InMemoryCalibrationStateStore):
    """Loses the first frequency write to qubit 0, which another session replaces with a
    value of its own; ``fail_reads`` makes that many following bulk reads fail."""

    def __init__(self, fail_reads: int) -> None:
        super().__init__()
        self.fail_reads = fail_reads
        self.lost = False

    @override
    def apply_parameters(
        self, target: CalibrationTarget, parameters: Mapping[str, Any], options: Any
    ) -> CalibrationWriteResult:
        if target.qid == "0" and FREQ in parameters and not self.lost:
            self.lost = True
            replacement = {FREQ: {"value": 7.0, "unit": "", "task_id": "task-B"}}
            super().apply_parameters(target, replacement, options)
            raise AutoReconnect("acknowledgment lost")
        return super().apply_parameters(target, parameters, options)

    @override
    def read_many_parameters_with_revisions(self, **kwargs: Any) -> Any:
        if self.lost and self.fail_reads:
            self.fail_reads -= 1
            raise AutoReconnect("read failed")
        return super().read_many_parameters_with_revisions(**kwargs)


@pytest.mark.parametrize("fail_reads", [0, 1], ids=["read-back", "read-back-fails"])
def test_another_task_writing_over_a_lost_write_is_read_as_valid(tmp_path: Path, fail_reads: int):
    store = ReplacedMeanwhile(fail_reads)
    calibration(into=store, q0=5.0)
    running, _ = session(store, tmp_path)
    plan = plan_of(("f", ["0"], [TaskCall("CheckFreq", run={"detuning": 1.0})]))
    assert running.run(plan, execution_record=execution()).status_counts == {"failed": 1}
    later = running.run(
        plan_of(("a", ["0"], [TaskCall("CheckAmplitude")])), execution_record=execution("2")
    )
    # Its own value never landed; the other task's value is valid and measured with.
    assert later.status_counts == {"succeeded": 1}
    assert running.scheduler is not None
    assert running.scheduler.bound_inputs("a:CheckAmplitude@0") == {("0", FREQ): 7.0}
    assert all(
        running.unverified_writes.get(key).untagged is None for key in running.unverified_writes
    )
    # Still waiting for the lost write itself, should it land later.
    assert len(running.unverified_writes.get(("0", FREQ)).tasks) == 1


def test_writes_that_did_not_succeed_are_remembered_boundedly(tmp_path: Path):
    running, _ = session(calibration(q0=5.0), tmp_path)
    key, bound = ("0", FREQ), session_module.MAX_UNVERIFIED_TASKS_PER_KEY
    for i in range(bound + 6):
        running.suspect({key: f"task-{i}"}, by=f"op{i}")
    remembered = running.unverified_writes.get(key).tasks
    assert len(remembered) == bound
    # The oldest go first.
    assert list(remembered) == [f"task-{i}" for i in range(6, bound + 6)]
    assert running.unverified_writes.get(key).untagged is None


def test_a_fused_batch_runs_through_v1_execute_batch(tmp_path: Path):
    store, backend = calibration(q0=5.0, q1=6.0), Recording()
    running, history = session(
        store,
        tmp_path,
        backend=backend,
        profile=HardwareProfile("fake", max_batch_size=8),
        policy=BatchPolicy(),
        device=disjoint_device(),
    )
    plan = plan_of(("amp", ["0", "1"], [TaskCall("CheckAmplitude")]))
    summary = running.run(plan, execution_record=execution())
    assert summary.status_counts == {"succeeded": 2} and summary.batches_executed == 1
    assert ("batch", "CheckAmplitude", ("0", "1")) in backend.events
    assert stored(store, "1")["amplitude"]["value"] == 0.6
    assert history.final("CheckAmplitude", "1").status == TaskStatusModel.COMPLETED


def recreations(backend: FakeBackend) -> int:
    return sum(1 for e in backend.events if e == ("disconnect",))


def test_no_session_reuse_recreates_between_batches(tmp_path: Path):
    backend = Recording()
    running, _ = session(calibration(q0=5.0), tmp_path, backend=backend)
    calls = [TaskCall("CheckFreq", call_id=f"c{i}") for i in range(3)]
    summary = running.run(plan_of(("f", ["0"], calls)), execution_record=execution())
    assert summary.sessions_recreated == recreations(backend) == 2


def test_safe_session_reuse_keeps_a_fresh_session_and_recreates_when_stale(tmp_path: Path):
    store, backend = calibration(coupling=True, q0=5.0, q1=4.0, q2=5.0), Recording()
    running, _ = session(store, tmp_path, backend=backend, session_reuse="safe")
    same = plan_of(("f", ["0"], [TaskCall("CheckFreq", call_id=f"c{i}") for i in range(3)]))
    assert running.run(same, execution_record=execution()).sessions_recreated == 0
    assert running.run(same, execution_record=execution("2")).sessions_recreated == 0
    options = CalibrationWriteOptions(username="bob", source="workflow")
    target = CalibrationTarget(PROJECT, CHIP, "0", "qubit")
    store.apply_parameters(target, {"control_frequency": {"value": 5.1, "unit": ""}}, options)
    assert running.run(same, execution_record=execution("3")).sessions_recreated == 1
    wider = plan_of(("f", ["0", "2"], [TaskCall("CheckFreq")]))
    assert running.run(wider, execution_record=execution("4")).sessions_recreated == 1
    mode = plan_of(
        ("f", ["0", "1"], [TaskCall("CheckFreq")]),
        ("cr", ["0-1"], [TaskCall("CheckCR", update_params=False)]),
    )
    assert running.run(mode, execution_record=execution("5")).sessions_recreated == 2
    failing = plan_of(
        ("bad", ["0"], [TaskCall("Rejecting")]), ("next", ["1"], [TaskCall("CheckFreq")])
    )
    assert running.run(failing, execution_record=execution("6")).sessions_recreated == 2
    assert recreations(backend) == 6


def test_an_unknown_device_state_quarantines_and_spoils_the_session(tmp_path: Path):
    store, backend = calibration(q0=5.0, q1=5.0, q2=5.0), Recording()
    running, history = session(
        store, tmp_path, backend=backend, session_reuse="safe", device=disjoint_device()
    )
    record = execution()
    plan = plan_of(
        ("lost", ["2"], [TaskCall("LosesTheDevice")]),
        ("later", ["0"], [TaskCall("CheckFreq")]),
    )
    summary = running.run(plan, execution_record=record)
    assert summary.status_counts == {"ambiguous": 1, "succeeded": 1}
    assert "module:read_out:R22B" in summary.quarantined_resources
    assert summary.sessions_recreated == 1
    assert record.note.extra[QUARANTINE_NOTE_KEY][0]["resources"]
    assert history.final("LosesTheDevice", "2").status == TaskStatusModel.FAILED
    waiting = running.run(
        plan_of(("again", ["3"], [TaskCall("CheckFreq")])), execution_record=execution("2")
    )
    assert waiting.status_counts == {"ready": 1}


def test_memory_stays_bounded_over_a_long_session(tmp_path: Path):
    running, _ = session(calibration(q0=5.0), tmp_path, session_reuse="safe")
    plan = plan_of(("f", ["0"], [TaskCall("CheckFreq", call_id=f"c{i}") for i in range(30)]))
    assert running.run(plan, execution_record=execution()).status_counts == {"succeeded": 30}
    keys = running.store.keys()
    assert running.run(plan, execution_record=execution("2")).status_counts == {"succeeded": 30}
    # One record per key, however many times it was written.
    assert running.store.keys() == keys and running.store.version(("0", FREQ)) > 30
    assert running.scheduler is not None and running.scheduler.events.max_events == 10_000


def test_a_cluster_scoped_backend_without_notes_or_export_runs_serially(tmp_path: Path):
    wiring = {
        (q, role): frozenset({Claim("cluster:qm")}) for q in "01" for role in ("drive", "readout")
    }
    device = Device("qm", {"cluster:qm": ResourceSpec("cluster:qm")}, wiring)
    backend = Recording()
    running, history = session(
        calibration(q0=5.0, q1=5.0), tmp_path, backend=backend, device=device
    )
    summary = running.run(
        plan_of(("f", ["0", "1"], [TaskCall("CheckFreq")])), execution_record=execution()
    )
    assert summary.status_counts == {"succeeded": 2}
    assert summary.peak_concurrency == 1 and summary.batches_executed == 2
    record = history.final("CheckFreq", "1").native_export
    assert record is not None and record.status == NativeExportStatus.NOT_APPLICABLE


def test_scope_and_plan_checks_refuse_before_any_hardware(tmp_path: Path):
    backend = Recording()
    running, _ = session(calibration(q0=5.0), tmp_path, backend=backend)
    publishing = plan_of(("f", ["0"], [TaskCall("CheckFreq")]))
    with pytest.raises(ValueError, match="has no project"):
        running.run(publishing, execution_record=execution(project_id=None))
    bad = TaskRun(op_id="bad", step_id="s", call_id="X", task_name="X", sites=("0",))
    with pytest.raises(ValueError, match="not registered"):
        running.run(
            CalibrationPlan("p", (bad,), {"bad": frozenset()}, "d"), execution_record=execution()
        )
    running.run(publishing, execution_record=execution("2"))
    with pytest.raises(ValueError, match="the session in 'proj'"):
        running.run(publishing, execution_record=execution("3", project_id="other"))
    assert len(runs(backend)) == 1


def test_a_task_reads_recorded_provenance_through_the_history(tmp_path: Path):
    store, history = calibration(q0=5.0), History()
    provider = HistoryTaskResultProvider(history, PROJECT)
    running, _ = session(store, tmp_path, history=history, task_result_provider=provider)
    running.run(plan_of(("f", ["0"], [TaskCall("CheckFreq")])), execution_record=execution())
    task_id = stored(store, "0")[FREQ]["task_id"]
    found = provider.get_task_result_parameters(task_id)
    assert found is not None and found["input_parameters"][FREQ]["value"] == 5.0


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


def test_the_real_qubex_emulator_chain_runs_through_v1(tmp_path: Path, monkeypatch):
    pytest.importorskip("qdash_qubex")
    pytest.importorskip("qdash_qubex_emulator")
    import plotly.io

    from qdash.workflow.calibtasks import backend_tasks
    from qdash.workflow.planning import plan_from_calls
    from qdash_qubex_emulator.backend import QubexEmulatorBackend

    monkeypatch.setattr(plotly.io.renderers, "default", "")
    qids = ["0", "1"]
    params = tmp_path / "params"
    params.mkdir()
    backend = QubexEmulatorBackend(
        {
            "task_type": "qubit",
            "qids": qids,
            "chip_id": "16Q",
            "project_id": PROJECT,
            "params_dir": str(params),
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
    # Tasks look up the recorded conditions of the results they build on.
    provider = HistoryTaskResultProvider(history, PROJECT)
    running = ExecutionSession(
        backend,
        state_store=store,
        history=TaskHistoryRecorder(history, InMemoryChipHistoryRepository()),
        username=USER,
        chip_id="16Q",
        calib_dir=str(tmp_path / "calib"),
        qid_to_mux={"0": 0, "1": 0},
        task_registry=registry,
        task_result_provider=provider,
        session_reuse="safe",
    )
    plan = plan_from_calls(qids, [TaskCall(name) for name in CHAIN], registry)
    summary = running.run(plan, execution_record=record)
    assert summary.status_counts == {"succeeded": 16}, summary.errors
    finals = [history.final(name, qid) for name in CHAIN for qid in qids]
    assert all(t.status == TaskStatusModel.COMPLETED for t in finals)
    assert any(t.figure_path or t.json_figure_path for t in finals)
    for qid in qids:
        data = stored_in(store, qid)
        for name in ("qubit_frequency", "rabi_frequency", "hpi_amplitude", "t1", "t2_echo"):
            assert math.isfinite(data[name]["value"]), (qid, name)
            held = running.store.current((qid, name))
            assert held is not None and held.value == data[name]["value"]
            assert running.last_revisions[(qid, name)] == (True, revision(store, qid, name, "16Q"))


def stored_in(store: InMemoryCalibrationStateStore, qid: str) -> dict[str, Any]:
    return store.read_parameters(CalibrationTarget(PROJECT, "16Q", qid, "qubit")) or {}


@pytest.mark.parametrize("workers", [1, 2])
def test_b1_an_interrupted_measurement_is_quarantined_and_never_left_running(
    tmp_path: Path, workers: int
):
    store = calibration(q0=5.0, q2=5.0)
    running, history = session(
        store, tmp_path, device=disjoint_device(), max_workers=workers, session_reuse="safe"
    )
    plan = plan_of(("stop", ["2"], [TaskCall("Interrupted")]))
    with pytest.raises(KeyboardInterrupt):
        running.run(plan, execution_record=execution())
    assert history.final("Interrupted", "2").status == TaskStatusModel.FAILED
    assert "module:read_out:R22B" in running.quarantined
    assert running.freshness.spoiled
    assert (
        running.scheduler is not None
        and running.scheduler.status("stop:Interrupted@2") == "ambiguous"
    )
    assert stored(store, "2")[FREQ]["value"] == 5.0


def test_b2_only_batches_needing_the_same_session_run_together(tmp_path: Path):
    Timed.DELAYS.clear()
    Timed.DELAYS[("0", 1)] = 0.3
    store = calibration(coupling=False, q0=5.0, q2=5.0, q3=5.0)
    store.seed(CalibrationTarget(PROJECT, CHIP, "2-3", "coupling"), {})
    backend = Recording()
    running, _ = session(
        store, tmp_path, backend=backend, device=disjoint_device(), max_workers=2,
        session_reuse="safe",
    )  # fmt: skip
    plan = plan_of(
        ("slow", ["0"], [TaskCall("Timed", run={"step": 1})]),
        ("cr", ["2-3"], [TaskCall("CheckCR", update_params=False)]),
    )
    summary = running.run(plan, execution_record=execution())
    assert summary.status_counts == {"succeeded": 2}
    assert summary.peak_concurrency == 1 and summary.sessions_recreated == 1
    none, _ = session(
        calibration(q0=5.0, q2=5.0), tmp_path, device=disjoint_device(), max_workers=2
    )
    plain = plan_of(("f", ["0", "2"], [TaskCall("CheckFreq")]))
    assert none.run(plain, execution_record=execution()).peak_concurrency == 1


def test_b3_a_recreated_session_gets_the_configuration_it_must_apply(tmp_path: Path):
    requested: list[SessionFingerprint] = []
    store = calibration(coupling=True, q0=5.0, q1=4.0)
    running, _ = session(
        store, tmp_path, session_reuse="safe",
        recreate=lambda _backend, fingerprint: requested.append(fingerprint),
    )  # fmt: skip
    plan = plan_of(
        ("f", ["0"], [TaskCall("CheckFreq")]),
        ("cr", ["0-1"], [TaskCall("CheckCR", update_params=False)]),
    )
    running.run(plan, execution_record=execution())
    assert [f.mode for f in requested] == ["cr"]
    assert running.freshness.active == requested[0]

    def refuses(_backend: Any, _fingerprint: SessionFingerprint) -> None:
        raise OSError("box unreachable")

    failing, _ = session(calibration(q0=5.0), tmp_path, recreate=refuses)
    calls = [TaskCall("CheckFreq", call_id=f"c{i}") for i in range(2)]
    with pytest.raises(OSError, match="unreachable"):
        failing.run(plan_of(("f", ["0"], calls)), execution_record=execution())
    assert failing.freshness.active is not None and failing.freshness.active.mode == "qubit"
    # The disconnected session is never reused.
    assert failing.freshness.spoiled


def test_b4_an_input_that_expired_while_waiting_never_reaches_the_hardware(tmp_path: Path):
    clock, backend = TakesLong.CLOCK, Recording()
    store = calibration(q0=5.0, q2=5.0)
    # In plan order, so the expiring op is admitted with the long one but waits behind it.
    running, _ = session(
        store, tmp_path, backend=backend, device=disjoint_device(), max_workers=2,
        clock=clock, policy=BatchPolicy(),
    )  # fmt: skip
    expiring = plan_of(("f", ["2"], [TaskCall("CheckFreq", ttl_s=5.0)]))
    assert running.run(expiring, execution_record=execution()).status_counts == {"succeeded": 1}
    TakesLong.SECONDS = 10.0
    plan = plan_of(
        ("long", ["0"], [TaskCall("TakesLong")]),
        ("late", ["2"], [TaskCall("CheckFreq", call_id="late", update_params=False)]),
    )
    before = len(runs(backend))
    summary = running.run(plan, execution_record=execution("2"))
    TakesLong.SECONDS = 0.0
    assert summary.status_counts == {"succeeded": 1, "ready": 1}
    assert [e[1:] for e in runs(backend)[before:]] == [("TakesLong", "0")]
    # Admitted while valid, withdrawn once it had expired, never measured.
    assert running.scheduler is not None
    assert [e.op_ids for e in running.scheduler.events if e.kind == "cancel"] == [("late:late@2",)]


def test_b5_a_deleted_legacy_parameter_is_seen(tmp_path: Path):
    store = calibration(q0=5.0)
    running, _ = session(store, tmp_path)
    plan = plan_of(
        ("probe", ["0"], [TaskCall("CheckFreq", update_params=False)]),
        ("amp", ["0"], [TaskCall("CheckAmplitude")]),
    )
    running.run(plan, execution_record=execution())
    assert running.last_revisions[("0", FREQ)] == (True, 0)
    options = CalibrationWriteOptions(username="bob", source="workflow")
    store.delete_parameter(CalibrationTarget(PROJECT, CHIP, "0", "qubit"), FREQ, options)
    running.sync(PROJECT, ["0"])
    gone = running.store.current(("0", FREQ))
    assert gone is not None and gone.value is None and gone.invalidated_by is None
    amplitude = running.store.current(("0", "amplitude"))
    assert amplitude is not None and amplitude.invalidated_by is None


def test_b5_an_update_made_during_a_run_is_read_before_the_next_batch(tmp_path: Path):
    store = calibration(q0=5.0, q2=5.0)
    target = CalibrationTarget(PROJECT, CHIP, "2", "qubit")

    class UpdatesElsewhere(CheckFreq):
        name = "UpdatesElsewhere"

        @override
        def run(self, backend: BaseBackend, qid: str) -> RunResult:
            options = CalibrationWriteOptions(username="bob", source="workflow")
            store.apply_parameters(target, {FREQ: {"value": 9.0, "unit": ""}}, options)
            return super().run(backend, qid)

    TASKS["UpdatesElsewhere"] = UpdatesElsewhere
    running, _ = session(store, tmp_path)
    plan = plan_of(
        ("meanwhile", ["0"], [TaskCall("UpdatesElsewhere", update_params=False)]),
        ("probe", ["2"], [TaskCall("CheckFreq", update_params=False)]),
    )
    assert running.run(plan, execution_record=execution()).status_counts == {"succeeded": 2}
    freq = running.store.current(("2", FREQ))
    assert freq is not None and freq.value == 9.0


def test_b6_a_coupling_task_publishes_every_output_on_the_coupling(tmp_path: Path):
    """A coupling task's outputs are stored on the coupling, its control-role output too,
    as V1's ResultSaver stores them; the plan and the database agree."""
    backend = Recording()
    store = calibration(coupling=True, q0=5.0, q1=4.0)
    running, _ = session(store, tmp_path, backend=backend)
    plan = plan_of(("cr", ["0-1"], [TaskCall("CheckCR")]))
    [op] = plan.ops
    assert op.update_params and op.writes == {("0-1", "cr_amplitude"), ("0-1", "control_shift")}

    summary = running.run(plan, execution_record=execution())

    assert summary.status_counts == {"succeeded": 1}
    on_coupling = stored(store, "0-1", "coupling")
    assert on_coupling["cr_amplitude"]["value"] == 1.0
    assert on_coupling["control_shift"]["value"] == 0.5
    assert "control_shift" not in stored(store, "0")
    assert running.store.current(("0-1", "control_shift")) is not None


def test_b6_a_plan_publishing_to_another_target_is_still_refused():
    """A plan not built from the task's outputs may not publish off its target."""
    plan = plan_of(("cr", ["0-1"], [TaskCall("CheckCR")]))
    [op] = plan.ops
    moved = replace(
        op,
        writes=frozenset({("0", "control_shift")}),
        optional_writes=frozenset(),
        output_writes=(),
    )
    with pytest.raises(ValueError, match=r"would publish to \['0'\]"):
        validate_plan(replace(plan, ops=(moved,)), TASKS)


def test_i1_concurrent_batches_merge_only_their_own_results(tmp_path: Path):
    Timed.DELAYS.clear()
    Timed.DELAYS[("0", 1)] = 0.3
    store, record = calibration(q0=5.0, q2=5.0), execution()
    running, _ = session(
        store, tmp_path, device=disjoint_device(), max_workers=2, session_reuse="safe"
    )
    first = plan_of(("f", ["2"], [TaskCall("CheckFreq", run={"detuning": 1.0})]))
    running.run(first, execution_record=record)
    assert record.calib_data.qubit["2"][FREQ].value == 6.0
    both = plan_of(
        ("slow", ["0"], [TaskCall("Timed", run={"step": 1})]),
        ("fast", ["2"], [TaskCall("CheckFreq", call_id="fast", run={"detuning": 1.0})]),
    )
    assert running.run(both, execution_record=record).peak_concurrency == 2
    assert record.calib_data.qubit["2"][FREQ].value == 7.0


def test_i2_a_rejected_target_of_a_fused_batch_spoils_the_session(tmp_path: Path):
    store = calibration(q0=5.0, q1=6.0)
    running, _ = session(
        store, tmp_path, device=disjoint_device(), session_reuse="safe",
        profile=HardwareProfile("fake", max_batch_size=8), policy=BatchPolicy(),
    )  # fmt: skip
    plan = plan_of(
        ("amp", ["0", "1"], [TaskCall("RejectsOne")]),
        ("f", ["0"], [TaskCall("CheckFreq")]),
    )
    summary = running.run(plan, execution_record=execution())
    assert summary.status_counts == {"succeeded": 2, "failed": 1}
    assert summary.sessions_recreated == 1


def test_r2_b1_a_worker_still_measuring_when_the_run_stops_never_persists(tmp_path: Path):
    measuring = threading.Event()

    class SlowMeasurement(Timed):
        """Tells the operator it is measuring, then takes half a second."""

        name = "SlowMeasurement"

        @override
        def run(self, backend: BaseBackend, qid: str) -> RunResult:
            measuring.set()
            return super().run(backend, qid)

    class StopsWhileMeasuring(CheckFreq):
        """The operator stops the run once the other worker is measuring."""

        name = "StopsWhileMeasuring"

        @override
        def run(self, backend: BaseBackend, qid: str) -> RunResult:
            assert measuring.wait(timeout=5.0)
            raise KeyboardInterrupt

    TASKS["SlowMeasurement"] = SlowMeasurement
    TASKS["StopsWhileMeasuring"] = StopsWhileMeasuring
    Timed.DELAYS.clear()
    Timed.DELAYS[("0", 1)] = 0.5
    store = calibration(q0=5.0, q2=5.0)
    running, history = session(
        store, tmp_path, device=disjoint_device(), max_workers=2, session_reuse="safe"
    )
    plan = plan_of(
        ("slow", ["0"], [TaskCall("SlowMeasurement", run={"step": 1, "detuning": 1.0})]),
        ("stop", ["2"], [TaskCall("StopsWhileMeasuring")]),
    )
    with pytest.raises(KeyboardInterrupt):
        running.run(plan, execution_record=execution())
    # The abandoned worker finishes its measurement and is refused when it saves it.
    eventually(lambda: not running._unfinished)
    assert stored(store, "0")[FREQ]["value"] == 5.0
    assert history.final("SlowMeasurement", "0").status == TaskStatusModel.FAILED
    assert running.freshness.spoiled


def test_r2_b3_an_input_that_expires_while_a_worker_is_awaited_is_not_measured(tmp_path: Path):
    clock, backend = Clock(), Recording()

    class Delaying(ThreadPoolExecutor):
        """Every job waits ten seconds for a worker."""

        @override
        def submit(self, fn: Any, /, *args: Any, **kwargs: Any) -> Any:
            def later() -> Any:
                clock.t += 10.0
                return fn(*args, **kwargs)

            return super().submit(later)

    running, _ = session(
        calibration(q2=5.0), tmp_path, backend=backend, device=disjoint_device(),
        max_workers=2, executor=Delaying(2), clock=clock, session_reuse="safe",
    )  # fmt: skip
    publish = plan_of(("f", ["2"], [TaskCall("CheckFreq", ttl_s=5.0)]))
    assert running.run(publish, execution_record=execution()).status_counts == {"succeeded": 1}
    probe = plan_of(("late", ["2"], [TaskCall("CheckFreq", call_id="late", update_params=False)]))
    before = len(runs(backend))
    summary = running.run(probe, execution_record=execution("2"))
    assert summary.status_counts == {"ready": 1}
    assert len(runs(backend)) == before


def test_r2_b3_a_database_change_made_while_recreating_is_read_first(tmp_path: Path):
    store = calibration(q0=5.0)
    target = CalibrationTarget(PROJECT, CHIP, "0", "qubit")
    changed = [False]

    def recreate_changing(_backend: Any, _fingerprint: SessionFingerprint) -> None:
        if not changed[0]:
            changed[0] = True
            options = CalibrationWriteOptions(username="bob", source="workflow")
            store.apply_parameters(target, {FREQ: {"value": 9.0, "unit": ""}}, options)

    running, _ = session(store, tmp_path, recreate=recreate_changing)
    plan = plan_of(
        ("f", ["0"], [TaskCall("CheckFreq")]),
        ("probe", ["0"], [TaskCall("CheckFreq", call_id="p", update_params=False)]),
    )
    summary = running.run(plan, execution_record=execution())
    assert summary.status_counts == {"succeeded": 2}
    assert running.scheduler is not None
    assert [e.op_ids for e in running.scheduler.events if e.kind == "cancel"] == [("probe:p@0",)]
    freq = running.store.current(("0", FREQ))
    assert freq is not None and freq.value == 9.0


EDITOR = CalibrationWriteOptions(username="bob", source="workflow")


class UsesAmplitude(CheckFreq):
    """Reads the amplitude the frequency was turned into."""

    name = "UsesAmplitude"
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
        "amplitude": InputParameterSpec.database_or_default(default=0.0)
    }

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        assert isinstance(backend, FakeBackend)
        backend.events.append(("run", self.name, qid))
        return RunResult(raw_result=self.input_float("amplitude"))


@pytest.mark.parametrize("trusted", [True, False])
def test_r2_b4_only_an_untrusted_upstream_value_keeps_a_batch_from_running(
    tmp_path: Path, trusted: bool
):
    store, backend = calibration(q0=5.0, q2=5.0), Recording()
    target = CalibrationTarget(PROJECT, CHIP, "0", "qubit")

    class ChangesUpstream(CheckFreq):
        name = "ChangesUpstream"

        @override
        def run(self, backend: BaseBackend, qid: str) -> RunResult:
            if not trusted:
                running.suspect({("0", FREQ): None}, by="a lost write")
            options = CalibrationWriteOptions(username="bob", source="workflow")
            store.apply_parameters(target, {FREQ: {"value": 9.0, "unit": ""}}, options)
            return super().run(backend, qid)

    TASKS.update({"UsesAmplitude": UsesAmplitude, "ChangesUpstream": ChangesUpstream})
    running, _ = session(store, tmp_path, backend=backend, policy=BatchPolicy())
    setup = plan_of(
        ("f", ["0"], [TaskCall("CheckFreq")]), ("amp", ["0"], [TaskCall("CheckAmplitude")])
    )
    running.run(setup, execution_record=execution())
    plan = plan_of(
        ("meanwhile", ["2"], [TaskCall("ChangesUpstream", update_params=False)]),
        ("use", ["0"], [TaskCall("UsesAmplitude", update_params=False)]),
    )
    summary = running.run(plan, execution_record=execution("2"))
    ended = {"succeeded": 2} if trusted else {"succeeded": 1, "ready": 1}
    assert summary.status_counts == ended, summary.errors
    assert (("run", "UsesAmplitude", "0") in backend.events) is trusted
    amplitude = running.store.current(("0", "amplitude"))
    assert amplitude is not None
    assert amplitude.invalidated_by == (None if trusted else "a lost write")


@pytest.mark.parametrize("cause", ["operator", "lost write"])
def test_an_input_invalidated_while_it_is_measured_with_voids_the_result(
    tmp_path: Path, cause: str
) -> None:
    store, backend = calibration(q0=5.0), Recording()
    target = CalibrationTarget(PROJECT, CHIP, "0", "qubit")

    class LosesItsInput(CheckAmplitude):
        name = "LosesItsInput"
        batch_runner = None

        @override
        def run(self, backend: BaseBackend, qid: str) -> RunResult:
            measured = super().run(backend, qid)
            if cause == "operator":
                running.store.invalidate(("0", FREQ), by=cause)
            else:
                # Another batch reads the value a write never acknowledged left behind.
                running.suspect({("0", FREQ): None}, by=cause)
                options = CalibrationWriteOptions(username="bob", source="workflow")
                store.apply_parameters(target, {FREQ: {"value": 9.0, "unit": ""}}, options)
                running.sync(PROJECT, ["0"])
            return measured

    TASKS.update({"UsesAmplitude": UsesAmplitude, "LosesItsInput": LosesItsInput})
    running, _ = session(store, tmp_path, backend=backend, policy=BatchPolicy())
    summary = running.run(
        plan_of(
            ("amp", ["0"], [TaskCall("LosesItsInput")]),
            ("use", ["0"], [TaskCall("UsesAmplitude", update_params=False)]),
        ),
        execution_record=execution(),
    )

    # Measured and published once, never replayed, and read by nobody.
    assert summary.status_counts == {"failed": 1, "skipped": 1} and not summary.ok
    assert summary.errors["amp:LosesItsInput@0"] == (
        f"input parameter invalidated during measurement (by {cause})"
    )
    assert [event[1] for event in runs(backend)] == ["LosesItsInput"]
    assert running.store.ancestry(("0", "amplitude")) == {("0", FREQ): 1}

    # Removed from the database, which another session calibrates from; held invalid here.
    assert "amplitude" not in stored(store, "0")
    other, _ = session(store, tmp_path)
    for reader in (running, other):
        reader.sync(PROJECT, ["0"])
    assert other.store.current(("0", "amplitude")) is None
    amplitude = running.store.current(("0", "amplitude"))
    assert amplitude is not None
    assert (amplitude.value, amplitude.invalidated_by) == (0.5, cause)

    # A frequency stored anew and a normal calibration recover both.
    store.apply_parameters(target, {FREQ: {"value": 7.0, "unit": ""}}, EDITOR)
    again = running.run(
        plan_of(
            ("amp", ["0"], [TaskCall("CheckAmplitude")]),
            ("use", ["0"], [TaskCall("UsesAmplitude", update_params=False)]),
        ),
        execution_record=execution("2"),
    )
    assert again.status_counts == {"succeeded": 2}, again.errors
    other.sync(PROJECT, ["0"])
    for reader in (running, other):
        fresh = reader.store.current(("0", "amplitude"))
        assert fresh is not None and (fresh.value, fresh.invalidated_by) == (0.7, None)


class RemovalMeets(InMemoryCalibrationStateStore):
    """Something happens to the amplitude just before the session removes it."""

    def __init__(self, meanwhile: str) -> None:
        super().__init__()
        self.meanwhile = meanwhile

    @override
    def delete_parameter(
        self, target: CalibrationTarget, name: str, options: CalibrationWriteOptions
    ) -> CalibrationWriteResult:
        if self.meanwhile == "a newer value":
            self.apply_parameters(target, {name: {"value": 0.9, "unit": ""}}, EDITOR)
        elif self.meanwhile in {"the same value again", "a round trip"}:
            written = (self.read_parameters(target) or {})[name]
            if self.meanwhile == "a round trip":
                self.apply_parameters(target, {name: {"value": 0.9}}, EDITOR)
            self.apply_parameters(target, {name: written}, EDITOR)
            assert (self.read_parameters(target) or {})[name] == written
        elif self.meanwhile == "a bad response":
            raise ValueError("cannot decode response")
        elif self.meanwhile == "another removal":
            super().delete_parameter(target, name, EDITOR)
        elif self.meanwhile == "an outage":
            raise OSError("connection reset")
        return super().delete_parameter(target, name, options)

    @override
    def _record_history(self, *args: Any, **kwargs: Any) -> None:
        if self.meanwhile == "a full history" and "amplitude" not in args[2]:
            raise OSError("history disk full")
        super()._record_history(*args, **kwargs)


@pytest.mark.parametrize(
    "meanwhile",
    [
        "a newer value",
        "the same value again",
        "a round trip",
        "another removal",
        "an outage",
        "a bad response",
        "a full history",
    ],
)
def test_removing_a_void_result_never_touches_what_someone_else_stored(
    tmp_path: Path, meanwhile: str
) -> None:
    store = calibration(into=RemovalMeets(meanwhile), q0=5.0)
    key = ("0", "amplitude")

    class Revoked(CheckAmplitude):
        name = "Revoked"
        batch_runner = None

        @override
        def run(self, backend: BaseBackend, qid: str) -> RunResult:
            running.store.invalidate(("0", FREQ), by="operator")
            return super().run(backend, qid)

    TASKS["Revoked"] = Revoked
    running, _ = session(store, tmp_path)
    summary = running.run(
        plan_of(("amp", ["0"], [TaskCall("Revoked")])), execution_record=execution()
    )

    assert summary.status_counts == {"failed": 1}
    reported = "may still be stored in the database" in summary.errors["amp:Revoked@0"]
    assert reported is (meanwhile in {"an outage", "a bad response", "a full history"})
    left = {"a newer value": 0.9, "another removal": None, "a full history": None}.get(
        meanwhile, 0.5
    )
    assert stored(store, "0").get("amplitude", {}).get("value") == left

    running.sync(PROJECT, ["0"])
    held = running.store.current(key)
    assert held is not None
    if meanwhile in {"a newer value", "the same value again", "a round trip"}:
        assert (held.value, held.invalidated_by) == (left, None)
    else:
        assert (held.value, held.invalidated_by) == (0.5, "operator")


@pytest.mark.parametrize("provenance", ["off", "failing"])
def test_a_run_needs_no_provenance_to_order_or_invalidate(tmp_path: Path, provenance: str) -> None:
    class Unavailable(Provenance):
        @override
        def create_activity(self, **kwargs: Any) -> Any:
            super().create_activity(**kwargs)
            raise OSError("provenance is down")

    recorded = Unavailable() if provenance == "failing" else None
    running, _ = session(calibration(q0=5.0), tmp_path, provenance=recorded)
    steps = plan_of(
        ("amp", ["0"], [TaskCall("CheckAmplitude")]), ("f", ["0"], [TaskCall("CheckFreq")])
    )
    summary = running.run(steps, execution_record=execution())
    assert summary.ok and summary.status_counts == {"succeeded": 2}, summary.errors
    assert recorded is None or len(recorded.activities) == 2
    assert running.store.is_valid(("0", "amplitude"), running.now())

    assert running.store.invalidate(("0", FREQ), by="operator") == (
        ("0", FREQ),
        ("0", "amplitude"),
    )


@pytest.mark.parametrize("names", [(FREQ,), (FREQ, "amplitude")], ids=["itself", "and another"])
def test_a_refined_input_held_unverified_while_it_is_measured_with_voids_the_result(
    tmp_path: Path, names: tuple[str, ...]
) -> None:
    store, backend = calibration(q0=5.0), Recording()
    key, target = ("0", FREQ), CalibrationTarget(PROJECT, CHIP, "0", "qubit")

    class RefinesMeanwhile(CheckFreq):
        name = "RefinesMeanwhile"
        output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
            name: OutputParameterSpec() for name in names
        }

        @override
        def run(self, backend: BaseBackend, qid: str) -> RunResult:
            measured = super().run(backend, qid)
            options = CalibrationWriteOptions(username="bob", source="workflow")
            item = {"value": 9.0, "unit": ""}
            write = store.apply_parameters(target, {FREQ: item}, options)
            running.hold_unverified(key, item, write.revisions[FREQ], by="a lost write")
            return measured

        @override
        def postprocess(
            self, backend: BaseBackend, qid: str, run_result: RunResult
        ) -> PostProcessResult:
            return self.accept(outputs=dict.fromkeys(names, run_result.raw_result))

    TASKS.update({"UsesAmplitude": UsesAmplitude, "RefinesMeanwhile": RefinesMeanwhile})
    running, _ = session(store, tmp_path, backend=backend, policy=BatchPolicy())
    users = {FREQ: "CheckAmplitude", "amplitude": "UsesAmplitude"}
    summary = running.run(
        plan_of(
            ("refine", ["0"], [TaskCall("RefinesMeanwhile", run={"detuning": 1.0})]),
            *((f"use{n}", ["0"], [TaskCall(users[n], update_params=False)]) for n in names),
        ),
        execution_record=execution(),
    )

    assert summary.status_counts == {"failed": 1, "skipped": len(names)} and not summary.ok
    assert [event[1] for event in runs(backend)] == ["RefinesMeanwhile"]
    # Neither the value it stored nor the lost write it replaced is left for anyone.
    assert stored(store, "0") == {}
    other, _ = session(store, tmp_path)
    for reader in (running, other):
        reader.sync(PROJECT, ["0"])
    for name in names:
        record = running.store.current(("0", name))
        assert record is not None
        assert (record.value, record.invalidated_by) == (6.0, "a lost write")
        assert other.store.current(("0", name)) is None

    # A value stored anew is trusted again, by both.
    store.apply_parameters(target, {FREQ: {"value": 5.5, "unit": ""}}, EDITOR)
    for reader in (running, other):
        reader.sync(PROJECT, ["0"])
        fresh = reader.store.current(key)
        assert fresh is not None and (fresh.value, fresh.invalidated_by) == (5.5, None)


class FitsAmplitude(FakeTask):
    """Turns the amplitude into a fit."""

    name = "FitsAmplitude"
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
        "amplitude": InputParameterSpec.database_or_default(default=0.0)
    }
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {"fit": OutputParameterSpec()}

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return RunResult(raw_result=self.input_float("amplitude"))

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs={"fit": run_result.raw_result})


class UsesFit(CheckFreq):
    name = "UsesFit"
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
        "fit": InputParameterSpec.database_or_default(default=0.0)
    }

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        assert isinstance(backend, FakeBackend)
        backend.events.append(("run", self.name, qid))
        return RunResult(raw_result=self.input_float("fit"))


def test_an_untrusted_value_blocks_a_result_whose_link_to_it_was_replaced(tmp_path: Path) -> None:
    store, backend = calibration(q0=5.0), Recording()
    target = CalibrationTarget(PROJECT, CHIP, "0", "qubit")
    options = CalibrationWriteOptions(username="bob", source="workflow")
    TASKS.update({"FitsAmplitude": FitsAmplitude, "UsesFit": UsesFit})
    running, _ = session(store, tmp_path, backend=backend)
    setup = plan_of(
        ("amp", ["0"], [TaskCall("CheckAmplitude")]), ("fit", ["0"], [TaskCall("FitsAmplitude")])
    )
    assert running.run(setup, execution_record=execution()).status_counts == {"succeeded": 2}
    store.apply_parameters(target, {"amplitude": {"value": 0.7, "unit": ""}}, options)
    running.sync(PROJECT, ["0"])
    running.suspect({("0", FREQ): None}, by="a lost write")
    store.apply_parameters(target, {FREQ: {"value": 9.0, "unit": ""}}, options)

    summary = running.run(
        plan_of(("use", ["0"], [TaskCall("UsesFit", update_params=False)])),
        execution_record=execution("2"),
    )

    assert summary.status_counts == {"ready": 1}, summary.errors
    assert summary.errors["use:UsesFit@0"] == (
        "input parameter invalidated: fit@0 (by a lost write)"
    )
    assert ("run", "UsesFit", "0") not in backend.events
    amplitude = running.store.current(("0", "amplitude"))
    assert amplitude is not None and amplitude.value == 0.7 and amplitude.invalidated_by is None


def test_r2_i2_a_task_that_cannot_be_built_is_refused_before_any_hardware(tmp_path: Path):
    backend = Recording()
    running, _ = session(calibration(q0=5.0), tmp_path, backend=backend)
    plan = plan_of(("f", ["0"], [TaskCall("CheckFreq", run={"nope": 1})]))
    with pytest.raises(ValueError, match="cannot be built"):
        running.run(plan, execution_record=execution())
    assert runs(backend) == [] and running.quarantined == set()


def eventually(check: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 5.0
    while not check():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


class Queued(ThreadPoolExecutor):
    """Two workers; each job runs ``meanwhile`` first, as if it waited for a worker."""

    def __init__(self, meanwhile: Callable[[], None]) -> None:
        super().__init__(2)
        self.meanwhile = meanwhile

    @override
    def submit(self, fn: Any, /, *args: Any, **kwargs: Any) -> Any:
        def later() -> Any:
            self.meanwhile()
            return fn(*args, **kwargs)

        return super().submit(later)


class Pausing(InMemoryCalibrationStateStore):
    """Holds a write of qubit 0 until released, telling when it got there."""

    def __init__(self) -> None:
        super().__init__()
        self.entered, self.release = threading.Event(), threading.Event()

    @override
    def apply_parameters(
        self,
        target: CalibrationTarget,
        parameters: Mapping[str, Any],
        options: CalibrationWriteOptions,
    ) -> CalibrationWriteResult:
        if target.qid == "0":
            self.entered.set()
            self.release.wait(5.0)
        return super().apply_parameters(target, parameters, options)


def test_r3_b1_a_worker_writing_when_another_is_interrupted_finishes_consistently(
    tmp_path: Path,
):
    store = Pausing()
    for qid in ("0", "2"):
        store.seed(CalibrationTarget(PROJECT, CHIP, qid, "qubit"), {FREQ: {"value": 5.0}})

    class InterruptsWhileSaving(CheckFreq):
        name = "InterruptsWhileSaving"

        @override
        def run(self, backend: BaseBackend, qid: str) -> RunResult:
            store.entered.wait(5.0)
            raise KeyboardInterrupt

    TASKS["InterruptsWhileSaving"] = InterruptsWhileSaving
    backend = Recording()
    original = backend._calibration_data_provider
    running, history = session(
        store, tmp_path, backend=backend, device=disjoint_device(), max_workers=2,
        session_reuse="safe",
    )  # fmt: skip
    plan = plan_of(
        ("save", ["0"], [TaskCall("CheckFreq", run={"detuning": 1.0})]),
        ("stop", ["2"], [TaskCall("InterruptsWhileSaving")]),
    )
    with pytest.raises(KeyboardInterrupt):
        running.run(plan, execution_record=execution())
    probe = plan_of(("p", ["0"], [TaskCall("CheckFreq", call_id="p", update_params=False)]))
    with pytest.raises(RuntimeError, match="still finishing"):
        running.run(probe, execution_record=execution("2"))
    store.release.set()
    eventually(lambda: backend._calibration_data_provider is original)
    final = history.final("CheckFreq", "0")
    assert final.status == TaskStatusModel.COMPLETED
    assert stored(store, "0")[FREQ]["value"] == 6.0
    assert stored(store, "0")[FREQ]["task_id"] == final.task_id
    assert history.final("InterruptsWhileSaving", "2").status == TaskStatusModel.FAILED
    # Settled once it finished: succeeded in the interrupted run's engine, never left there.
    interrupted = running.scheduler
    assert interrupted is not None and interrupted.status("save:CheckFreq@0") == "succeeded"
    assert running.run(probe, execution_record=execution("3")).status_counts == {"succeeded": 1}
    freq = running.store.current(("0", FREQ))
    assert freq is not None and freq.value == 6.0
    assert running.last_revisions["0", FREQ] == (True, revision(store, "0", FREQ))


@pytest.mark.parametrize("workers", [1, 2])
def test_r3_b1_workers_are_stopped_before_an_interrupted_run_is_recorded(
    tmp_path: Path, workers: int, monkeypatch: pytest.MonkeyPatch
):
    stopped: list[bool] = []
    abandon = session_module._Driver._abandon

    def spy(driver: Any, jobs: Any, error: BaseException) -> None:
        stopped.append(driver.cancellation.event.is_set())
        abandon(driver, jobs, error)

    monkeypatch.setattr(session_module._Driver, "_abandon", spy)
    running, history = session(
        calibration(q2=5.0), tmp_path, device=disjoint_device(), max_workers=workers
    )
    with pytest.raises(KeyboardInterrupt):
        running.run(
            plan_of(("stop", ["2"], [TaskCall("Interrupted")])), execution_record=execution()
        )
    assert stopped == [True]
    assert history.final("Interrupted", "2").status == TaskStatusModel.FAILED


def test_r3_b2_a_session_waits_for_its_abandoned_workers_before_running(tmp_path: Path):
    measuring, release = threading.Event(), threading.Event()

    class Blocks(CheckFreq):
        name = "Blocks"

        @override
        def run(self, backend: BaseBackend, qid: str) -> RunResult:
            measuring.set()
            release.wait(5.0)
            return super().run(backend, qid)

    class InterruptsWhileBlocked(CheckFreq):
        """Stops the run once the other worker is measuring, so it is left running."""

        name = "InterruptsWhileBlocked"

        @override
        def run(self, backend: BaseBackend, qid: str) -> RunResult:
            measuring.wait(5.0)
            raise KeyboardInterrupt

    TASKS.update({"Blocks": Blocks, "InterruptsWhileBlocked": InterruptsWhileBlocked})
    store, backend = calibration(q0=5.0, q2=5.0), Recording()
    original = backend._calibration_data_provider
    running, _ = session(
        store, tmp_path, backend=backend, device=disjoint_device(), max_workers=2,
        session_reuse="safe",
    )  # fmt: skip
    plan = plan_of(
        ("block", ["0"], [TaskCall("Blocks", run={"detuning": 1.0})]),
        ("stop", ["2"], [TaskCall("InterruptsWhileBlocked")]),
    )
    with pytest.raises(KeyboardInterrupt):
        running.run(plan, execution_record=execution())
    bound = backend._calibration_data_provider
    probe = plan_of(("p", ["2"], [TaskCall("CheckFreq", call_id="p", update_params=False)]))
    with pytest.raises(RuntimeError, match="still finishing"):
        running.run(probe, execution_record=execution("2"))
    assert backend._calibration_data_provider is bound is not original
    release.set()
    eventually(lambda: backend._calibration_data_provider is original)
    assert stored(store, "0")[FREQ]["value"] == 5.0
    for resource in list(running.quarantined):
        running.release_quarantine(resource)
    assert running.run(probe, execution_record=execution("3")).status_counts == {"succeeded": 1}
    assert backend._calibration_data_provider is original


class ReadsAlias(CheckFreq):
    """Reads the frequency, or a legacy name for it when it is missing."""

    name = "ReadsAlias"
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
        FREQ: InputParameterSpec.database_or_default(
            default=5.0, parameter_aliases=("old_frequency",)
        )
    }


def test_r3_b3_an_expired_alias_shadowed_by_its_primary_never_withdraws(tmp_path: Path):
    TASKS["ReadsAlias"] = ReadsAlias
    clock, backend = Clock(), Recording()
    running, _ = session(calibration(q0=5.0), tmp_path, backend=backend, clock=clock)
    running.store.commit(("0", "old_frequency"), 4.0, at=clock.t - 10, ttl_s=1.0)
    plan = plan_of(("a", ["0"], [TaskCall("ReadsAlias", update_params=False)]))
    summary = running.run(plan, execution_record=execution())
    assert summary.status_counts == {"succeeded": 1} and summary.batches_executed == 1
    assert [e[1:] for e in runs(backend)] == [("ReadsAlias", "0")]
    assert running.scheduler is not None
    assert not [e for e in running.scheduler.events if e.kind == "cancel"]


def test_r3_b4_a_worker_too_late_to_finish_acquiring_never_measures(tmp_path: Path):
    clock, backend, late = Clock(), Recording(), [False]
    clock.t = 0.0

    def waits() -> None:
        if late[0]:
            clock.t += 1.5

    running, _ = session(
        calibration(q2=5.0), tmp_path, backend=backend, device=disjoint_device(),
        max_workers=2, executor=Queued(waits), clock=clock,
    )  # fmt: skip
    publish = plan_of(("f", ["2"], [TaskCall("CheckFreq", ttl_s=2.0)]))
    assert running.run(publish, execution_record=execution()).status_counts == {"succeeded": 1}
    late[0] = True
    before = len(runs(backend))
    probe = plan_of(("late", ["2"], [TaskCall("CheckFreq", call_id="late", update_params=False)]))
    summary = running.run(probe, execution_record=execution("2"))
    # Started at 1.5, its input expires at 2.0, one second of acquisition: withdrawn.
    assert summary.status_counts == {"ready": 1}
    assert summary.batches_executed == 0
    assert len(runs(backend)) == before


def test_r3_b4_a_database_change_while_queued_is_measured_with_the_new_value(tmp_path: Path):
    store, backend = calibration(q2=5.0), Recording()
    target = CalibrationTarget(PROJECT, CHIP, "2", "qubit")
    changed = [False]

    def changes() -> None:
        if not changed[0]:
            changed[0] = True
            options = CalibrationWriteOptions(username="bob", source="workflow")
            store.apply_parameters(target, {FREQ: {"value": 9.0, "unit": ""}}, options)

    running, _ = session(
        store, tmp_path, backend=backend, device=disjoint_device(), max_workers=2,
        executor=Queued(changes),
    )  # fmt: skip
    plan = plan_of(("f", ["2"], [TaskCall("CheckFreq", run={"detuning": 1.0})]))
    summary = running.run(plan, execution_record=execution())
    assert summary.status_counts == {"succeeded": 1} and summary.batches_executed == 1
    assert [e[1:] for e in runs(backend)] == [("CheckFreq", "2")]
    assert stored(store, "2")[FREQ]["value"] == 10.0
    assert running.scheduler is not None
    assert [e.op_ids for e in running.scheduler.events if e.kind == "cancel"] == [
        ("f:CheckFreq@2",)
    ]


def test_r3_b5_a_setting_changed_while_recreating_recreates_again(tmp_path: Path):
    store, backend = calibration(coupling=True, q0=5.0, q1=4.0), Recording()
    requested: list[SessionFingerprint] = []

    def recreate_changing(_backend: Any, fingerprint: SessionFingerprint) -> None:
        if not requested:
            options = CalibrationWriteOptions(username="bob", source="workflow")
            store.apply_parameters(
                CalibrationTarget(PROJECT, CHIP, "0", "qubit"),
                {"control_frequency": {"value": 7.0, "unit": "GHz"}},
                options,
            )
        requested.append(fingerprint)

    running, _ = session(
        store, tmp_path, backend=backend, session_reuse="safe", recreate=recreate_changing
    )
    # The CR measurement needs a session of its own, set up with the qubits' settings.
    plan = plan_of(
        ("f", ["0"], [TaskCall("CheckFreq", update_params=False)]),
        ("cr", ["0-1"], [TaskCall("CheckCR", update_params=False)]),
    )
    summary = running.run(plan, execution_record=execution())
    assert summary.status_counts == {"succeeded": 2}
    assert summary.sessions_recreated == 2 and summary.batches_executed == 2
    assert [f.revisions for f in requested] == [(), ((("0", "control_frequency"), (True, 1)),)]
    assert running.freshness.active == requested[1] and not running.freshness.spoiled
    assert [f.mode for f in requested] == ["cr", "cr"] and len(runs(backend)) == 2
    assert running.scheduler is not None
    assert [e.op_ids for e in running.scheduler.events if e.kind == "cancel"] == [
        ("cr:CheckCR@0-1",)
    ]


class FailsToRecord(InMemoryCalibrationStateStore):
    """Interrupted once while snapshotting a write into the calibration history."""

    def __init__(self) -> None:
        super().__init__()
        self.armed = False

    @override
    def _record_history(
        self,
        target: CalibrationTarget,
        project_id: str | None,
        data: dict[str, Any],
        attribution: Attribution,
        source: SnapshotSource,
    ) -> None:
        if self.armed:
            self.armed = False
            raise KeyboardInterrupt
        super()._record_history(target, project_id, data, attribution, source)


@pytest.mark.parametrize("workers", [1, 2])
def test_r4_b1_an_interrupt_while_persisting_ends_the_batch(tmp_path: Path, workers: int):
    store = FailsToRecord()
    calibration(into=store, q0=5.0)
    store.armed = True
    running, history = session(
        store, tmp_path, device=disjoint_device(), max_workers=workers, session_reuse="safe"
    )
    plan = plan_of(("f", ["0"], [TaskCall("CheckFreq", run={"detuning": 1.0})]))
    with pytest.raises(KeyboardInterrupt):
        running.run(plan, execution_record=execution())
    assert stored(store, "0")[FREQ]["value"] == 5.0
    assert history.final("CheckFreq", "0").status == TaskStatusModel.FAILED
    assert (
        running.scheduler is not None and running.scheduler.status("f:CheckFreq@0") == "ambiguous"
    )
    assert running.freshness.spoiled


class WorkerReads(InMemoryCalibrationStateStore):
    """Runs ``hook`` whenever a worker thread, not the driver, checks revisions, and
    ``read_hook`` whenever one reads parameters (as V1 resolving inputs does)."""

    def __init__(self) -> None:
        super().__init__()
        self.hook: Callable[[], None] = lambda: None
        self.read_hook: Callable[[], None] = lambda: None

    @override
    def read_parameters(
        self, target: CalibrationTarget, names: Sequence[str] | None = None
    ) -> dict[str, Any] | None:
        if threading.current_thread() is not threading.main_thread():
            self.read_hook()
        return super().read_parameters(target, names)

    @override
    def read_parameters_with_revisions(
        self, target: CalibrationTarget, names: Sequence[str] | None = None
    ) -> tuple[dict[str, Any], dict[str, int]] | None:
        if threading.current_thread() is not threading.main_thread():
            self.hook()
        return super().read_parameters_with_revisions(target, names)


def write_once(
    store: InMemoryCalibrationStateStore, qid: str, name: str, value: float
) -> Callable[[], None]:
    """A hook writing ``name`` of ``qid`` as someone else, the first time it runs."""
    written: list[bool] = []

    def write() -> None:
        if not written:
            written.append(True)
            options = CalibrationWriteOptions(username="bob", source="workflow")
            target = CalibrationTarget(PROJECT, CHIP, qid, "qubit")
            store.apply_parameters(target, {name: {"value": value, "unit": ""}}, options)

    return write


def cancels(running: ExecutionSession) -> list[tuple[str, ...]]:
    assert running.scheduler is not None
    return [e.op_ids for e in running.scheduler.events if e.kind == "cancel"]


def test_r4_b2_an_absent_input_written_while_queued_withdraws(tmp_path: Path):
    store, backend = calibration(), Recording()
    running, _ = session(
        store, tmp_path, backend=backend, device=disjoint_device(), max_workers=2,
        executor=Queued(write_once(store, "2", FREQ, 6.0)),
    )  # fmt: skip
    plan = plan_of(("a", ["2"], [TaskCall("CheckAmplitude")]))
    summary = running.run(plan, execution_record=execution())
    assert summary.status_counts == {"succeeded": 1} and summary.batches_executed == 1
    assert cancels(running) == [("a:CheckAmplitude@2",)] and len(runs(backend)) == 1
    amplitude = running.store.current(("2", "amplitude"))
    assert amplitude is not None
    assert running.store.ancestry(("2", "amplitude"))["2", FREQ] == running.store.version(
        ("2", FREQ)
    )
    assert running.scheduler is not None
    assert running.scheduler.bound_inputs("a:CheckAmplitude@2") == {("2", FREQ): 6.0}


def test_r4_b2_a_primary_written_over_its_alias_while_queued_withdraws(tmp_path: Path):
    TASKS["ReadsAlias"] = ReadsAlias
    store, backend = calibration(), Recording()
    store.seed(CalibrationTarget(PROJECT, CHIP, "2", "qubit"), {"old_frequency": {"value": 4.0}})
    running, history = session(
        store, tmp_path, backend=backend, device=disjoint_device(), max_workers=2,
        executor=Queued(write_once(store, "2", FREQ, 6.0)),
    )  # fmt: skip
    plan = plan_of(("a", ["2"], [TaskCall("ReadsAlias", update_params=False)]))
    summary = running.run(plan, execution_record=execution())
    assert summary.status_counts == {"succeeded": 1} and summary.batches_executed == 1
    assert cancels(running) == [("a:ReadsAlias@2",)] and len(runs(backend)) == 1
    assert history.final("ReadsAlias", "2").input_parameters[FREQ].value == 6.0


def test_r4_b3_a_hardware_setting_changed_while_queued_recreates(tmp_path: Path):
    store, backend = calibration(q0=5.0), Recording()
    requested: list[SessionFingerprint] = []
    running, _ = session(
        store, tmp_path, backend=backend, device=disjoint_device(), max_workers=2,
        executor=Queued(write_once(store, "0", "control_frequency", 7.0)),
        session_reuse="safe", recreate=lambda _backend, f: requested.append(f),
    )  # fmt: skip
    plan = plan_of(("a", ["0"], [TaskCall("CheckAmplitude")]))
    summary = running.run(plan, execution_record=execution())
    assert summary.status_counts == {"succeeded": 1} and summary.batches_executed == 1
    assert cancels(running) == [("a:CheckAmplitude@0",)] and len(runs(backend)) == 1
    assert [f.revisions for f in requested] == [((("0", "control_frequency"), (True, 1)),)]
    assert running.freshness.active == requested[0] and not running.freshness.spoiled


def test_a_setting_changed_before_its_target_is_dispatched_recreates_then(tmp_path: Path):
    store, backend = calibration(q0=5.0, q2=5.0), Recording()
    change = write_once(store, "2", "control_frequency", 7.0)

    class ChangesAnotherTarget(CheckFreq):
        """Someone retunes qubit 2 while qubit 0 is measured."""

        name = "ChangesAnotherTarget"

        @override
        def run(self, backend: BaseBackend, qid: str) -> RunResult:
            change()
            return super().run(backend, qid)

    TASKS["ChangesAnotherTarget"] = ChangesAnotherTarget
    requested: list[SessionFingerprint] = []
    running, _ = session(
        store, tmp_path, backend=backend, session_reuse="safe",
        recreate=lambda _backend, f: requested.append(f),
    )  # fmt: skip
    plan = plan_of(
        ("f", ["0"], [TaskCall("ChangesAnotherTarget", update_params=False)]),
        ("a", ["2"], [TaskCall("CheckAmplitude", update_params=False)]),
    )
    summary = running.run(plan, execution_record=execution())
    assert summary.status_counts == {"succeeded": 2} and summary.batches_executed == 2
    # Qubit 0's batch reads only its own settings, so it runs; qubit 2's reads the change
    # when it is dispatched and gets a session set up with it, before any hardware.
    assert cancels(running) == [] and len(runs(backend)) == 2
    assert summary.sessions_recreated == 1
    assert (("2", "control_frequency"), (True, 1)) in requested[0].revisions
    assert running.freshness.active == requested[0] and not running.freshness.spoiled


def test_r4_b3_another_targets_setting_changed_while_recreating_is_seen(tmp_path: Path):
    store, backend = calibration(q0=5.0, q2=5.0, q3=5.0), Recording()
    store.seed(CalibrationTarget(PROJECT, CHIP, "2-3", "coupling"), {})
    requested: list[SessionFingerprint] = []
    change = write_once(store, "0", "control_frequency", 7.0)

    def recreate_changing(_backend: Any, fingerprint: SessionFingerprint) -> None:
        change()
        requested.append(fingerprint)

    running, _ = session(
        store, tmp_path, backend=backend, device=disjoint_device(), session_reuse="safe",
        recreate=recreate_changing,
    )  # fmt: skip
    plan = plan_of(
        ("f", ["0"], [TaskCall("CheckFreq", update_params=False)]),
        ("cr", ["2-3"], [TaskCall("CheckCR", update_params=False)]),
    )
    summary = running.run(plan, execution_record=execution())
    assert summary.status_counts == {"succeeded": 2} and summary.sessions_recreated == 2
    assert [f.mode for f in requested] == ["cr", "cr"]
    assert (("0", "control_frequency"), (True, 1)) in requested[1].revisions
    assert cancels(running) == [("cr:CheckCR@2-3",)] and len(runs(backend)) == 2


def test_r4_b4_an_input_expiring_during_the_final_check_is_not_measured(tmp_path: Path):
    clock, backend, store = Clock(), Recording(), WorkerReads()
    calibration(into=store, q2=5.0)
    clock.t = 0.0
    running, _ = session(
        store, tmp_path, backend=backend, device=disjoint_device(), max_workers=2, clock=clock
    )
    publish = plan_of(("f", ["2"], [TaskCall("CheckFreq", ttl_s=2.0)]))
    assert running.run(publish, execution_record=execution()).status_counts == {"succeeded": 1}

    def slow() -> None:
        clock.t += 1.5

    store.hook = slow
    before = len(runs(backend))
    probe = plan_of(("late", ["2"], [TaskCall("CheckFreq", call_id="late", update_params=False)]))
    summary = running.run(probe, execution_record=execution("2"))
    assert summary.status_counts == {"ready": 1} and summary.batches_executed == 0
    assert len(runs(backend)) == before


def test_r4_b4_v1_measures_with_the_snapshot_the_final_check_validated(tmp_path: Path):
    store = calibration(q2=6.0)
    change = write_once(store, "2", FREQ, 9.0)

    class ChangesOnBuild(CheckFreq):
        """Built on a worker right after the final check, when someone writes the input."""

        name = "ChangesOnBuild"

        def __init__(self, params: dict[str, Any] | None = None) -> None:
            super().__init__(params)
            if threading.current_thread() is not threading.main_thread():
                change()

    TASKS["ChangesOnBuild"] = ChangesOnBuild
    running, history = session(store, tmp_path, device=disjoint_device(), max_workers=2)
    plan = plan_of(("f", ["2"], [TaskCall("ChangesOnBuild", run={"detuning": 1.0})]))
    assert running.run(plan, execution_record=execution()).status_counts == {"succeeded": 1}
    assert history.final("ChangesOnBuild", "2").input_parameters[FREQ].value == 6.0
    assert stored(store, "2")[FREQ]["value"] == 7.0
    # V2 bound the op to 6.0 and published what V1 measured from it; 9.0 was never read.
    assert running.scheduler is not None
    assert running.scheduler.bound_inputs("f:ChangesOnBuild@2") == {("2", FREQ): 6.0}
    assert running.store.value(("2", FREQ)) == 7.0


def test_r4_i1_a_failed_read_before_measuring_neither_counts_nor_spoils(tmp_path: Path):
    store, backend = WorkerReads(), Recording()
    calibration(into=store, q2=5.0)

    def unreachable() -> None:
        raise OSError("database unreachable")

    store.hook = unreachable
    running, _ = session(
        store, tmp_path, backend=backend, device=disjoint_device(), max_workers=2,
        session_reuse="safe",
    )  # fmt: skip
    plan = plan_of(("f", ["2"], [TaskCall("CheckFreq", update_params=False)]))
    summary = running.run(plan, execution_record=execution())
    assert summary.status_counts == {"failed": 1} and summary.batches_executed == 0
    assert not running.freshness.spoiled and runs(backend) == []


def test_r5_b1_a_worker_preparing_when_the_run_stops_never_measures(tmp_path: Path):
    entered, release = threading.Event(), threading.Event()

    class PausesBeforeMeasuring(CheckFreq):
        name = "PausesBeforeMeasuring"

        @override
        def prepare_run(self, backend: BaseBackend, qid: str) -> None:
            entered.set()
            release.wait(5.0)

    class InterruptsWhilePreparing(CheckFreq):
        name = "InterruptsWhilePreparing"

        @override
        def run(self, backend: BaseBackend, qid: str) -> RunResult:
            entered.wait(5.0)
            raise KeyboardInterrupt

    TASKS.update(
        {
            "PausesBeforeMeasuring": PausesBeforeMeasuring,
            "InterruptsWhilePreparing": InterruptsWhilePreparing,
        }
    )
    store, backend = calibration(q0=5.0, q2=5.0), Recording()
    original = backend._calibration_data_provider
    running, history = session(
        store, tmp_path, backend=backend, device=disjoint_device(), max_workers=2,
        session_reuse="safe",
    )  # fmt: skip
    plan = plan_of(
        ("prep", ["0"], [TaskCall("PausesBeforeMeasuring", run={"detuning": 1.0})]),
        ("stop", ["2"], [TaskCall("InterruptsWhilePreparing")]),
    )
    with pytest.raises(KeyboardInterrupt):
        running.run(plan, execution_record=execution())
    release.set()
    eventually(lambda: backend._calibration_data_provider is original)
    assert ("run", "PausesBeforeMeasuring", "0") not in backend.events
    assert history.final("PausesBeforeMeasuring", "0").status == TaskStatusModel.FAILED
    assert stored(store, "0")[FREQ]["value"] == 5.0


def fused(store: InMemoryCalibrationStateStore, tmp_path: Path, **kwargs: Any) -> Any:
    """A session on two workers that fuses CheckAmplitude on qubits 0 and 1."""
    return session(
        store, tmp_path, device=disjoint_device(), max_workers=2, session_reuse="safe",
        profile=HardwareProfile("fake", max_batch_size=8), policy=BatchPolicy(), **kwargs,
    )  # fmt: skip


@pytest.mark.parametrize("qids", [["0"], ["0", "1"]])
def test_r5_b2_inputs_expiring_while_v1_resolves_them_are_not_measured(
    tmp_path: Path, qids: list[str]
):
    clock, backend, store = Clock(), Recording(), WorkerReads()
    calibration(into=store, q0=5.0, q1=5.0)
    clock.t = 0.0
    running, _ = fused(store, tmp_path, backend=backend, clock=clock)
    publish = plan_of(("f", qids, [TaskCall("CheckFreq", ttl_s=2.0)]))
    summary = running.run(publish, execution_record=execution())
    assert summary.status_counts == {"succeeded": len(qids)}

    def slow() -> None:
        clock.t += 1.5

    store.read_hook = slow
    before = len(runs(backend))
    probe = plan_of(("late", qids, [TaskCall("CheckAmplitude", update_params=False)]))
    summary = running.run(probe, execution_record=execution("2"))
    assert summary.status_counts == {"ready": len(qids)} and summary.batches_executed == 0
    assert len(runs(backend)) == before and not running.freshness.spoiled


@pytest.mark.parametrize("qids", [["0"], ["0", "1"]])
def test_r5_i1_a_failed_input_read_in_v1_neither_counts_nor_spoils(tmp_path: Path, qids: list[str]):
    backend, store = Recording(), WorkerReads()
    calibration(into=store, q0=5.0, q1=5.0)

    def unreachable() -> None:
        raise OSError("database unreachable")

    store.read_hook = unreachable
    running, _ = fused(store, tmp_path, backend=backend)
    plan = plan_of(("a", qids, [TaskCall("CheckAmplitude", update_params=False)]))
    summary = running.run(plan, execution_record=execution())
    assert summary.status_counts == {"failed": len(qids)} and summary.batches_executed == 0
    assert runs(backend) == [] and not running.freshness.spoiled


class MutatesItsInputs(CheckFreq):
    """Changes the stored mapping it was given before resolving its inputs from it."""

    name = "MutatesItsInputs"

    @override
    def resolve_inputs(self, backend: BaseBackend, qid: str) -> None:
        backend.get_qubit_calibration_data(qid)[FREQ]["value"] = 80.0
        super().resolve_inputs(backend, qid)


def test_r5_i2_a_task_cannot_change_the_pinned_snapshot(tmp_path: Path):
    TASKS["MutatesItsInputs"] = MutatesItsInputs
    running, history = session(calibration(q0=5.0), tmp_path)
    plan = plan_of(("m", ["0"], [TaskCall("MutatesItsInputs", update_params=False)]))
    assert running.run(plan, execution_record=execution()).status_counts == {"succeeded": 1}
    assert history.final("MutatesItsInputs", "0").input_parameters[FREQ].value == 5.0


@dataclass(frozen=True)
class Checks(BeforeTaskRunHook):
    """The backend's check before each measurement, run by ``check``."""

    check: Callable[[str, str], None]

    @override
    def before_task_run(self, task_name: str, qid: str) -> None:
        self.check(task_name, qid)


def amplitude_runs(backend: FakeBackend) -> list[Any]:
    return [e for e in runs(backend) if "CheckAmplitude" in e]


QIDS = pytest.mark.parametrize("qids", [["0"], ["0", "1"]], ids=["single", "fused"])


@QIDS
def test_r6_b1_a_worker_held_in_the_backend_check_never_measures_after_a_stop(
    tmp_path: Path, qids: list[str]
):
    entered, release = threading.Event(), threading.Event()

    def holds(task_name: str, _qid: str) -> None:
        if task_name == "CheckAmplitude":
            entered.set()
            release.wait(5.0)

    class InterruptsWhileChecked(CheckFreq):
        name = "InterruptsWhileChecked"

        @override
        def run(self, backend: BaseBackend, qid: str) -> RunResult:
            entered.wait(5.0)
            raise KeyboardInterrupt

    TASKS["InterruptsWhileChecked"] = InterruptsWhileChecked
    store, backend = calibration(q0=5.0, q1=5.0, q2=5.0), with_capabilities(Checks(holds))
    original = backend._calibration_data_provider
    running, history = fused(store, tmp_path, backend=backend)
    plan = plan_of(
        ("a", qids, [TaskCall("CheckAmplitude")]),
        ("stop", ["2"], [TaskCall("InterruptsWhileChecked")]),
    )
    with pytest.raises(KeyboardInterrupt):
        running.run(plan, execution_record=execution())
    release.set()
    eventually(lambda: backend._calibration_data_provider is original)
    assert amplitude_runs(backend) == []
    assert all(history.final("CheckAmplitude", q).status == TaskStatusModel.FAILED for q in qids)
    assert all("amplitude" not in stored(store, q) for q in qids)


@QIDS
def test_r6_b1_the_last_check_is_atomic_with_a_stop(
    tmp_path: Path, qids: list[str], monkeypatch: pytest.MonkeyPatch
):
    class CountingLock:
        """The cancellation lock, counting how often workers take it."""

        def __init__(self) -> None:
            self.inner, self.by_workers = threading.Lock(), 0

        def __enter__(self) -> None:
            self.inner.acquire()
            if threading.current_thread() is not threading.main_thread():
                self.by_workers += 1

        def __exit__(self, *exc: object) -> None:
            self.inner.release()

    locks: list[CountingLock] = []

    class Counted(session_module.Cancellation):
        def __init__(self) -> None:
            super().__init__()
            locks.append(CountingLock())
            self.lock = locks[-1]

    monkeypatch.setattr(session_module, "Cancellation", Counted)
    running, _ = fused(calibration(q0=5.0, q1=5.0), tmp_path)
    plan = plan_of(("a", qids, [TaskCall("CheckAmplitude", update_params=False)]))
    assert running.run(plan, execution_record=execution()).batches_executed == 1
    # Measurement-only: the worker takes the lock only to check before and after the
    # backend's check, never to write.
    assert [lock.by_workers for lock in locks] == [2]


@QIDS
def test_r6_b2_inputs_expiring_during_the_backend_check_are_not_measured(
    tmp_path: Path, qids: list[str]
):
    clock, slow = Clock(), [False]
    clock.t = 0.0

    def check(_task_name: str, _qid: str) -> None:
        if slow[0]:
            clock.t += 1.5

    backend = with_capabilities(Checks(check))
    running, _ = fused(calibration(q0=5.0, q1=5.0), tmp_path, backend=backend, clock=clock)
    publish = plan_of(("f", qids, [TaskCall("CheckFreq", ttl_s=2.0)]))
    summary = running.run(publish, execution_record=execution())
    assert summary.status_counts == {"succeeded": len(qids)}
    slow[0] = True
    probe = plan_of(("late", qids, [TaskCall("CheckAmplitude", update_params=False)]))
    summary = running.run(probe, execution_record=execution("2"))
    assert summary.status_counts == {"ready": len(qids)} and summary.batches_executed == 0
    assert amplitude_runs(backend) == [] and not running.freshness.spoiled


@QIDS
def test_r6_i1_a_refusal_by_the_backend_check_neither_counts_nor_spoils(
    tmp_path: Path, qids: list[str]
):
    def refuses(_task_name: str, qid: str) -> None:
        raise ValueError(f"qubit {qid} is not ready")

    backend = with_capabilities(Checks(refuses))
    running, _ = fused(calibration(q0=5.0, q1=5.0), tmp_path, backend=backend)
    plan = plan_of(("a", qids, [TaskCall("CheckAmplitude", update_params=False)]))
    summary = running.run(plan, execution_record=execution())
    assert summary.status_counts == {"failed": len(qids)} and summary.batches_executed == 0
    assert amplitude_runs(backend) == [] and not running.freshness.spoiled


class ThreadPerJob(Executor):
    """Runs every job on a new thread, so no two batches share a worker."""

    @override
    def submit(self, fn: Any, /, *args: Any, **kwargs: Any) -> Any:
        future: Future[Any] = Future()

        def work() -> None:
            if not future.set_running_or_notify_cancel():
                return
            try:
                future.set_result(fn(*args, **kwargs))
            except BaseException as err:
                future.set_exception(err)

        threading.Thread(target=work, daemon=True).start()
        return future


RABI = {"rabi_amplitude": 0.123456789, "rabi_frequency": 0.0125}


class HandoffRabi(FakeTask):
    """A Rabi fit that writes the amplitude and frequency DRAG calibrates from."""

    name = "HandoffRabi"
    THREADS: ClassVar[list[str]] = []
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        name: OutputParameterSpec() for name in RABI
    }

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        assert isinstance(backend, FakeBackend)
        backend.events.append(("run", self.name, qid))
        self.THREADS.append(threading.current_thread().name)
        return RunResult(raw_result=dict(RABI))

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs=run_result.raw_result)


class HandoffDrag(FakeTask):
    """A DRAG calibration that needs the stored Rabi fit and records what it read."""

    name = "HandoffDrag"
    SEEN: ClassVar[list[tuple[str, dict[str, float | None]]]] = []
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
        name: InputParameterSpec.required_database() for name in RABI
    }
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {"drag_beta": OutputParameterSpec()}

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        assert isinstance(backend, FakeBackend)
        backend.events.append(("run", self.name, qid))
        seen = {name: self.input_float(name) for name in RABI}
        self.SEEN.append((threading.current_thread().name, seen))
        return RunResult(raw_result=(seen["rabi_amplitude"] or 0.0) * 2)

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs={"drag_beta": run_result.raw_result})


def test_drag_on_another_worker_reads_the_rabi_fit_rabi_persisted(tmp_path: Path):
    HandoffRabi.THREADS.clear()
    HandoffDrag.SEEN.clear()
    TASKS.update({"HandoffRabi": HandoffRabi, "HandoffDrag": HandoffDrag})
    store, requested = calibration(q0=5.0), []
    # The session is set up with each qubit's Rabi fit, so a new fit needs a new session.
    running, history = session(
        store, tmp_path, max_workers=2, executor=ThreadPerJob(), session_reuse="safe",
        hardware_sync_params=tuple(RABI),
        recreate=lambda _backend, fingerprint: requested.append(fingerprint),
    )  # fmt: skip
    plan = plan_of(
        ("rabi", ["0"], [TaskCall("HandoffRabi")]), ("drag", ["0"], [TaskCall("HandoffDrag")])
    )
    summary = running.run(plan, execution_record=execution())
    assert summary.status_counts == {"succeeded": 2} and summary.batches_executed == 2
    (rabi_thread,) = HandoffRabi.THREADS
    ((drag_thread, seen),) = HandoffDrag.SEEN
    assert rabi_thread != drag_thread
    persisted = {name: stored(store, "0")[name]["value"] for name in RABI}
    assert persisted == RABI and seen == persisted
    # The revision Rabi wrote spoiled the session it ran on: DRAG ran on a new one.
    assert summary.sessions_recreated == 1
    (fingerprint,) = requested
    assert fingerprint.revisions == tuple((("0", name), (True, 1)) for name in sorted(RABI))
    assert running.freshness.active == fingerprint
    rabi_task = history.final("HandoffRabi", "0").task_id
    drag = history.final("HandoffDrag", "0")
    assert {name: drag.input_parameters[name].value for name in RABI} == persisted
    assert {drag.input_parameters[name].task_id for name in RABI} == {rabi_task}
    beta = running.store.current(("0", "drag_beta"))
    amplitude = running.store.current(("0", "rabi_amplitude"))
    assert beta is not None and amplitude is not None
    written = (True, revision(store, "0", "rabi_amplitude"))
    assert running.last_revisions["0", "rabi_amplitude"] == written
    assert running.store.ancestry(("0", "drag_beta"))["0", "rabi_amplitude"] == amplitude.version


# --- Native batching with the default profile --------------------------------------

SIXTEEN = [str(q) for q in range(16)]


def sixteen_qubits_on_four_muxes(tmp_path: Path, **kwargs: Any) -> tuple[ExecutionSession, Any]:
    from ..core.helpers import line_device

    store = InMemoryCalibrationStateStore()
    for qid in SIXTEEN:
        store.seed(CalibrationTarget(PROJECT, CHIP, qid, "qubit"), {FREQ: {"value": 5.0}})
    # The backend measures up to four qubits in one call; a step batches only when asked.
    backend = with_capabilities(BatchCapability(max_one_qubit_batch=4))
    running, _ = session(
        store, tmp_path, backend=backend, device=line_device(16, mux_size=4),
        qid_to_mux={qid: int(qid) // 4 for qid in SIXTEEN}, **kwargs,
    )  # fmt: skip
    return running, backend


def amplitude_step(batch: bool | None) -> CalibrationPlan:
    from qdash.workflow.planning import StepPlanInput, plan_from_steps

    step = StepPlanInput("amp", tuple(SIXTEEN), (TaskCall("CheckAmplitude"),), batch=batch)
    return plan_from_steps([step], TASKS, backend=Recording())


def calls_made(backend: FakeBackend) -> list[tuple[str, ...]]:
    """The qubits of each hardware call, a fused one or a single one, in order."""
    return [
        tuple(event[2]) if event[0] == "batch" else (event[2],)
        for event in backend.events
        if event[0] == "batch" or (event[0] == "run" and event[1] == "CheckAmplitude")
    ]


def test_a_batch_step_shares_calls_as_large_as_the_backend_s_batch_capability(tmp_path: Path):
    running, backend = sixteen_qubits_on_four_muxes(tmp_path)

    summary = running.run(amplitude_step(True), execution_record=execution())

    assert running.profile.max_batch_size == 4
    assert summary.ok and summary.status_counts == {"succeeded": 16}
    calls = calls_made(backend)
    # Four calls of four qubits each (the runner shares a MUX), occupancy 4.0.
    assert {frozenset(call) for call in calls} == {
        frozenset(SIXTEEN[m * 4 : m * 4 + 4]) for m in range(4)
    } and len(calls) == 4
    assert summary.batches_executed == 4 and 16 / summary.batches_executed == 4.0


@pytest.mark.parametrize(
    ("batch", "profile"),
    [
        (None, None),  # Left to the task: no native batching unless asked for.
        (False, None),  # Kept apart.
        (True, HardwareProfile("explicit", max_batch_size=1)),  # An explicit cap wins.
    ],
    ids=["unrequested", "batch_false", "explicit_cap"],
)
def test_ops_run_alone_unless_native_batching_is_asked_for_and_allowed(
    tmp_path: Path, batch: bool | None, profile: HardwareProfile | None
) -> None:
    kwargs = {"profile": profile} if profile is not None else {}
    running, backend = sixteen_qubits_on_four_muxes(tmp_path, **kwargs)

    summary = running.run(amplitude_step(batch), execution_record=execution())

    assert summary.ok
    assert sorted(calls_made(backend)) == sorted((qid,) for qid in SIXTEEN)


def test_an_explicit_profile_s_cap_is_kept(tmp_path: Path):
    profile = HardwareProfile("explicit", max_batch_size=2)
    running, backend = sixteen_qubits_on_four_muxes(tmp_path, profile=profile)

    running.run(amplitude_step(True), execution_record=execution())

    # Held to the backend's bound, which is larger: the profile's own cap is kept.
    assert (running.profile.name, running.profile.max_batch_size) == ("explicit", 2)
    assert {len(call) for call in calls_made(backend)} == {2}


def slot_planned_step(batch: bool | None, task: str = "CheckAmplitude") -> CalibrationPlan:
    """A 16-qubit step the ``qubex-local-slot`` planner plans: qubits of one MUX slot
    share its ``slot-<n>`` hint."""
    from qdash.datamodel.calibration_spec import CalibrationSpec
    from qdash.workflow.planning.graph import (
        CalibrationSegment,
        PlanningContext,
        lower_calibration_spec,
    )

    step: dict[str, Any] = {
        "type": "OneQubit",
        "step_id": "amp",
        "target_planner": "qubex-local-slot",
        "tasks": [{"name": task}],
        **({"batch": batch} if batch is not None else {}),
    }
    spec = CalibrationSpec.model_validate(
        {"spec_version": 4, "targets": {"qids": SIXTEEN}, "steps": [step]}
    )
    planning = PlanningContext(
        chip_id=CHIP,
        candidate_qids=frozenset(SIXTEEN),
        qid_to_mux={qid: int(qid) // 4 for qid in SIXTEEN},
    )
    [segment] = lower_calibration_spec(
        spec, step_targets={"amp": SIXTEEN}, task_registry=TASKS, backend=Recording(),
        planning=planning,
    )  # fmt: skip
    assert isinstance(segment, CalibrationSegment)
    return segment.plan


def test_a_batch_step_a_planner_groups_shares_one_call_per_group(tmp_path: Path):
    plan = slot_planned_step(True)
    hints = {op.sites[0]: op.batch_hint for op in plan.ops}
    assert hints == {qid: f"batch:amp/slot-{int(qid) % 4}" for qid in SIXTEEN}
    running, backend = sixteen_qubits_on_four_muxes(tmp_path)

    summary = running.run(plan, execution_record=execution())

    assert summary.ok
    calls = calls_made(backend)
    # One call per slot, each with that slot's qubit of every MUX: occupancy 4.00.
    assert {frozenset(call) for call in calls} == {
        frozenset(str(mux * 4 + slot) for mux in range(4)) for slot in range(4)
    } and len(calls) == 4
    assert sum(len(call) for call in calls) / len(calls) == 4.0


@pytest.mark.parametrize(
    ("batch", "task", "profile"),
    [
        (None, "CheckAmplitude", None),
        (False, "CheckAmplitude", None),
        (True, "CheckAmplitude", HardwareProfile("explicit", max_batch_size=1)),
        (None, "CheckFreq", None),
    ],
    ids=["unrequested", "batch_false", "explicit_cap", "unbatchable_task"],
)
def test_a_planner_s_groups_alone_never_batch_unless_asked_for_and_allowed(
    tmp_path: Path, batch: bool | None, task: str, profile: HardwareProfile | None
) -> None:
    kwargs = {"profile": profile} if profile is not None else {}
    running, backend = sixteen_qubits_on_four_muxes(tmp_path, **kwargs)

    summary = running.run(slot_planned_step(batch, task), execution_record=execution())

    assert summary.ok
    if task == "CheckFreq":
        ran = [event[2] for event in backend.events if event[:2] == ("run", "CheckFreq")]
        assert sorted(ran) == sorted(SIXTEEN)
    else:
        assert sorted(calls_made(backend)) == sorted((qid,) for qid in SIXTEEN)
