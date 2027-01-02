"""What a MUX-level call leaves behind when its run is cancelled, its device is lost, or what
it measured does not stand: in this process and in a worker process."""

from __future__ import annotations

import asyncio
from concurrent.futures import CancelledError, Future
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from typing_extensions import override

from qdash.common.mux_mapping import MuxMapping
from qdash.plugin_sdk import (
    DeferredCalibrationNoteCapability,
    InputParameterSpec,
    OutputParameterSpec,
)
from qdash.repository.calibration_state import CalibrationTarget, CalibrationWriteOptions
from qdash.repository.inmemory.chip_history import InMemoryChipHistoryRepository
from qdash.workflow.core import HardwareProfile, TaskCall
from qdash.workflow.execution import dask_executor
from qdash.workflow.execution.dask_executor import DaskBatchExecutor, WorkerResources
from qdash.workflow.execution.execution_fence import execution_fence_dir
from qdash.workflow.execution.segment_runner import run_segments
from qdash.workflow.execution.task.errors import is_run_ending
from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.execution.task.results.provenance_recorder import ProvenanceRecorder
from qdash.workflow.execution.task.types import TaskExecutionError
from qdash.workflow.planning import FilterPlanInput, StepPlanInput, plan_from_steps
from qdash.workflow.planning.graph import CalibrationSegment

from ..core.fakes import FREQ, READOUT, MuxScan, ReadsReadout
from ..core.helpers import line_device
from .test_mux_fan_out import (
    CALLS,
    NEXT,
    ONE_MUX,
    QUBITS,
    SCAN,
    TWO_MUXES,
    continuing,
    ended,
)
from .test_session import (
    CHIP,
    PROJECT,
    TASKS,
    DeviceLost,
    History,
    Provenance,
    Recording,
    calibration,
    execution,
    session,
    stored,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping, Sequence
    from pathlib import Path

    from qdash.plugin_sdk import BaseBackend, PostProcessResult, RunResult, TaskDescriptorProtocol
    from qdash.workflow.core import CalibrationPlan
    from qdash.workflow.execution.session import ExecutionSession, RunSummary

BEFORE = 6.5
"""The readout frequency of each qubit before the scan."""


class CancelledRun(Exception):
    """Stands in for Prefect's, which the engine knows by its name."""


@dataclass(frozen=True)
class Notes(DeferredCalibrationNoteCapability):
    """Notes each qubit it measured, and keeps what was published."""

    published: list[str]

    @override
    def extract_note(
        self,
        *,
        chip_id: str,
        execution_id: str,
        project_id: str | None = None,
        qid: str | None = None,
        task: TaskDescriptorProtocol | None = None,
    ) -> Mapping[str, Any] | None:
        return {"measured": {str(qid): type(task).__name__}}

    @override
    def publish_note(
        self,
        *,
        note: Mapping[str, Any],
        username: str,
        chip_id: str,
        execution_id: str,
        project_id: str | None = None,
    ) -> None:
        scanned = [qid for qid, task in note["measured"].items() if task == "MuxScan"]
        self.published.extend(scanned)


@dataclass
class Withdrawing(Provenance):
    """Notes the qubit and the run of each version withdrawn."""

    withdrawn: list[str] = field(default_factory=list)

    def withdraw_version(
        self, *, project_id: str, entity_id: str, restore_previous: bool = True
    ) -> None:
        self.withdrawn.append(entity_id)


class Inline(Future[Any]):
    """A future of :class:`InlineClient`, with the status a Dask one has."""

    @property
    def status(self) -> str:
        return "finished" if self.exception() is None else "error"


class InlineClient:
    """Runs what a worker process would in this one, before ``submit`` returns."""

    def submit(self, call: Callable[[Any], Any], request: Any, **_options: Any) -> Inline:
        future = Inline()
        try:
            future.set_result(call(request))
        except BaseException as err:
            future.set_exception(err)
        return future


class Lab:
    """Four qubits, two to a MUX unless told otherwise, on one shared database, scanned by sessions of this process
    (``remote=False``) or through a worker."""

    def __init__(self, root: Path, fences: str, *, remote: bool) -> None:
        self.root, self.fences, self.remote = root, fences, remote
        self.store = calibration(q0=5.0, q1=5.0, q2=5.0, q3=5.0)
        before = {READOUT: {"value": BEFORE, "unit": ""}}
        options = CalibrationWriteOptions(username="bob", source="workflow")
        for qid in QUBITS:
            target = CalibrationTarget(PROJECT, CHIP, qid, "qubit")
            self.store.apply_parameters(target, before, options)
        self.provenance, self.notes = Withdrawing(), list[str]()
        self.backend = self._backend()
        self.use(TWO_MUXES)

    def use(self, muxes: MuxMapping) -> None:
        self.muxes = muxes
        self.running = self.session()

    def _backend(self) -> Recording:
        class Noting(Recording):
            capabilities = (*Recording.capabilities, Notes(self.notes))

        return Noting()

    def _resources(self) -> WorkerResources:
        recorder = ProvenanceRecorder(self.provenance, self.provenance, self.provenance)
        history = TaskHistoryRecorder(History(), InMemoryChipHistoryRepository(), recorder)
        return WorkerResources(self.backend, self.store, history, TASKS)

    def session(self) -> ExecutionSession:
        """A new session, which knows nothing but the database."""
        executor: dict[str, Any] = {}
        if self.remote:
            executor["batch_executor"] = DaskBatchExecutor(
                InlineClient(), self._resources, self.fences
            )
        running, _ = session(
            self.store,
            self.root,
            backend=self.backend if not self.remote else self._backend(),
            provenance=self.provenance,
            device=line_device(4, mux_size=4 // len(self.muxes.mux_ids)),
            mux_mapping=self.muxes,
            profile=HardwareProfile("fake", max_batch_size=4),
            **executor,
        )
        return running

    def plan(self, *calls: TaskCall, qids: Sequence[str] = QUBITS) -> CalibrationPlan:
        step = StepPlanInput(
            "bringup",
            tuple(qids),
            calls or CALLS,
            representatives=self.muxes.representatives_of(qids),
        )
        return plan_from_steps([step], TASKS, backend=self.backend)

    def run(self, *calls: TaskCall) -> RunSummary:
        return self.running.run(self.plan(*calls), execution_record=execution())

    def scanned(self) -> list[str]:
        return [e[2] for e in self.backend.events if e[:2] == ("run", "MuxScan")]

    def readouts(self) -> list[float]:
        return [stored(self.store, qid)[READOUT]["value"] for qid in QUBITS]

    def next_session_reads(self) -> list[float]:
        """The readout frequency of each qubit that a brand-new session measures with."""
        plan = self.plan(TaskCall("EchoesReadout"))
        summary = self.session().run(plan, execution_record=execution("20261230-002"))
        assert summary.ok, summary.errors
        return [op.output["used"]["value"] for op in summary.op_results]


class FailsOn0(ReadsReadout):
    """Measures nothing of use, and fails on qubit 0."""

    name = "FailsOn0"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = dict[str, OutputParameterSpec]()

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.reject("no signal") if qid == "0" else self.accept()


class TunesReadout(ReadsReadout):
    """Finds the readout frequency of one qubit by itself."""

    name = "TunesReadout"
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
        FREQ: InputParameterSpec.database_or_default(default=5.0)
    }
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {READOUT: OutputParameterSpec()}

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs={READOUT: 8.0})


class EchoesReadout(ReadsReadout):
    """Reports the readout frequency it measured with."""

    name = "EchoesReadout"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {"used": OutputParameterSpec()}

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs={"used": self.input_float(READOUT) or 0.0})


@pytest.fixture(params=[False, True], ids=["driver", "worker"])
def lab(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[Lab]:
    monkeypatch.setattr(dask_executor, "_sessions", {})
    monkeypatch.setattr(dask_executor, "_unclosed", [])
    for task in (MuxScan, ReadsReadout, EchoesReadout, FailsOn0, TunesReadout):
        monkeypatch.setitem(TASKS, task.name, task)
    with execution_fence_dir() as fences:
        yield Lab(tmp_path, fences, remote=request.param)
    MuxScan.REJECTS, MuxScan.MEANWHILE = set(), None


def raising(error: BaseException) -> Callable[[], None]:
    def meanwhile() -> None:
        raise error

    return meanwhile


@pytest.mark.parametrize(
    "error",
    [CancelledRun("the flow run was cancelled"), asyncio.CancelledError(), CancelledError()],
    ids=["prefect", "asyncio", "future"],
)
def test_a_cancelled_run_scans_no_further_mux_whatever_the_policy(
    lab: Lab, error: BaseException
) -> None:
    MuxScan.MEANWHILE = raising(error)

    ending = (TaskExecutionError, asyncio.CancelledError, CancelledError)
    with pytest.raises(ending) as raised:
        lab.run(*(continuing(call) for call in CALLS))

    assert is_run_ending(raised.value)
    assert lab.scanned() == ["0"]
    assert len([e for e in lab.backend.events if e[0] == "run"]) == 1
    scheduler = lab.running.scheduler
    assert scheduler is not None
    assert [scheduler.status(f"bringup:{SCAN}@{qid}") for qid in ("0", "1")] == ["ambiguous"] * 2
    assert scheduler.status(f"bringup:{SCAN}@2") not in {"running", "succeeded"}
    assert "ro:0" in lab.running.quarantined
    assert lab.readouts() == [BEFORE] * 4


def test_a_lost_device_alone_leaves_the_other_muxes_running(lab: Lab) -> None:
    MuxScan.MEANWHILE = raising(DeviceLost("box timed out mid-sequence"))

    lab.run(*(continuing(call) for call in CALLS))

    assert lab.scanned() == ["0", "2"]


@pytest.mark.parametrize("rejected", [set[str](), {"1"}], ids=["accepted", "rejected"])
def test_no_note_of_a_scan_measured_with_a_voided_input_is_published(
    lab: Lab, rejected: set[str]
) -> None:
    """The scan ran on the representative's input, so a member's note is void with it."""
    MuxScan.REJECTS = rejected

    def invalidate_input() -> None:
        lab.running.store.invalidate(("0", FREQ), by="operator")

    MuxScan.MEANWHILE = invalidate_input

    summary = lab.run()

    status = {qid: found[0] for qid, found in ended(summary, SCAN).items()}
    assert status == {"0": "failed", "1": "failed", "2": "succeeded", "3": "succeeded"}
    assert sorted(lab.notes) == ["2", "3"]


def lose_the_device_on(monkeypatch: pytest.MonkeyPatch, lost: str) -> None:
    """Lose the device while the result of ``lost`` is analyzed."""
    analyze = MuxScan.postprocess

    def postprocess(self: MuxScan, backend: Any, qid: str, run_result: Any) -> Any:
        if qid == lost:
            raise DeviceLost("the controller stopped answering")
        return analyze(self, backend, qid, run_result)

    monkeypatch.setattr(MuxScan, "postprocess", postprocess)


@pytest.mark.parametrize("before", [BEFORE, None], ids=["replaced", "first"])
def test_what_a_scan_stored_before_the_device_was_lost_is_taken_back(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, before: float | None
) -> None:
    """The next session, which knows nothing of this one, reads what was there before."""
    lab.use(ONE_MUX)
    if before is None:
        for qid in QUBITS:
            lab.store.delete_parameter(
                CalibrationTarget(PROJECT, CHIP, qid, "qubit"),
                READOUT,
                CalibrationWriteOptions(username="bob", source="workflow"),
            )
    # Qubits 0, 1 and 3 store what the one scan found for them.
    lose_the_device_on(monkeypatch, "2")

    summary = lab.run()

    assert {found[0] for found in ended(summary, SCAN).values()} == {"ambiguous"}
    found = [stored(lab.store, qid).get(READOUT, {}).get("value") for qid in QUBITS]
    assert found == [before] * 4
    assert lab.next_session_reads() == [before or 6.0] * 4
    assert len(lab.provenance.withdrawn) == 3
    assert all("may still be stored" not in why for why in summary.errors.values())


def refuse_the_readout_of_1(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the session's parameter store refuse what a scan finds on qubit 1."""
    commit_many = lab.running.store.commit_many

    def refuse(values: Mapping[Any, Any], **kwargs: Any) -> Any:
        if values.get(("1", READOUT)) == 7.1:
            raise ValueError("refused")
        return commit_many(values, **kwargs)

    monkeypatch.setattr(lab.running.store, "commit_many", refuse)


def test_a_member_s_value_the_store_refuses_is_taken_back(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    refuse_the_readout_of_1(lab, monkeypatch)

    summary = lab.run(*(continuing(call) for call in CALLS))

    assert {qid: found[0] for qid, found in ended(summary, SCAN).items()} == {
        "0": "succeeded", "1": "ambiguous", "2": "succeeded", "3": "succeeded",
    }  # fmt: skip
    assert ended(summary, NEXT)["1"][0] == "skipped"
    assert lab.readouts() == [7.0, BEFORE, 7.2, 7.3]
    assert lab.next_session_reads() == [7.0, BEFORE, 7.2, 7.3]
    assert len(lab.provenance.withdrawn) == 1


def test_a_newer_value_is_left_alone_when_the_device_is_lost(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    lose_the_device_on(monkeypatch, "1")
    write = type(lab.store).apply_parameters
    newer = {READOUT: {"value": 8.0, "unit": ""}}
    options = CalibrationWriteOptions(username="bob", source="workflow")

    def apply(self: Any, target: Any, parameters: Any, given: Any) -> Any:
        if given.expected_revisions is not None and target.qid == "0":
            write(self, target, newer, options)
        return write(self, target, parameters, given)

    monkeypatch.setattr(type(lab.store), "apply_parameters", apply)

    lab.run()

    assert lab.readouts() == [8.0, BEFORE, 7.2, 7.3]


@pytest.mark.parametrize("together", [True, False], ids=["same-segment", "next-segment"])
def test_a_failed_readout_stays_failed_until_a_scan_replaces_it(
    lab: Lab, *, together: bool
) -> None:
    """A later scan without the representative measures nothing, so its reader never runs on
    the readout frequency the failed one left in the database."""
    MuxScan.REJECTS = {"1"}
    scan, read = CALLS[0], TaskCall("ReadsReadout", call_id=NEXT, update_params=False)
    later = [(scan, read)] if together else [(scan,), (read,)]
    plans = [
        lab.plan(scan),
        *(lab.plan(*calls, qids=["1"]) for calls in later),
        lab.plan(scan, qids=["0", "1"]),
        lab.plan(read, qids=["1"]),
    ]

    def record(segment: CalibrationSegment) -> Any:
        if segment.segment_id == segments[-2].segment_id:
            MuxScan.REJECTS = set()
        return nullcontext(execution(f"20261230-{segment.segment_id}"))

    segments = [CalibrationSegment(f"{100 + n}", (), plan) for n, plan in enumerate(plans)]

    result = run_segments(segments, lab.running, execution_factory=record)

    summaries = [outcome.summary for outcome in result.outcomes]
    reads = [found["1"][0] for s in summaries if s is not None and (found := ended(s, NEXT))]
    assert reads == ["skipped", "succeeded"]
    assert lab.scanned() == ["0", "2", "0"]


@pytest.mark.parametrize("refused", [True, False], ids=["refused", "failed"])
@pytest.mark.parametrize("excluded", [True, False], ids=["excluded", "missing"])
@pytest.mark.parametrize("replaced", [True, False], ids=["replaced", "not-replaced"])
def test_a_plan_never_measures_with_a_readout_its_scan_failed_to_replace(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, *, refused: bool, excluded: bool, replaced: bool
) -> None:
    """The first scan fails on qubit 1, or the store refuses its value, and the next one goes
    without the representative: only a measured value lets the reader of qubit 1 run."""
    if refused:
        refuse_the_readout_of_1(lab, monkeypatch)
    else:
        MuxScan.REJECTS = {"1"}
    scan, both = CALLS[0], ("0", "1")
    representatives = lab.muxes.representatives_of(both)
    later = (scan, *((TaskCall("TunesReadout"),) if replaced else ()), TaskCall("EchoesReadout"))
    steps = [
        StepPlanInput("test", both, (TaskCall("FailsOn0"),)),
        StepPlanInput("first", both, (scan,), representatives=representatives),
        *((FilterPlanInput("f", "status", "test", ("FailsOn0",)),) if excluded else ()),
        StepPlanInput(
            "again", both if excluded else ("1",), later, representatives=representatives
        ),
    ]
    plan = plan_from_steps(steps, TASKS, backend=lab.backend)

    summary = lab.running.run(plan, execution_record=execution())

    echoes = [op for op in summary.op_results if op.op_id == "again:EchoesReadout@1"]
    found = [(op.status, {name: o["value"] for name, o in op.output.items()}) for op in echoes]
    assert found == [("succeeded", {"used": 8.0}) if replaced else ("skipped", {})]
    assert lab.scanned() == ["0"]


@pytest.mark.parametrize("nested", [False, True], ids=["ordinary", "delegated"])
def test_a_member_measured_by_an_op_that_makes_no_mux_level_call_is_refused(
    lab: Lab, *, nested: bool
) -> None:
    plan = lab.plan(*CALLS, qids=["0", "1"])
    ops = {op.op_id: op for op in plan.ops}
    wrong = "bringup:{}@{}".format(*((SCAN, "1") if nested else (NEXT, "0")))
    member = replace(ops[f"bringup:{SCAN}@1"], op_id="member", after=frozenset(), measured_by=wrong)

    with pytest.raises(ValueError, match=f"member: {wrong} makes no MUX-level call of its own"):
        lab.running.run(replace(plan, ops=(*plan.ops, member)), execution_record=execution())

    assert lab.backend.events == []


@pytest.mark.parametrize(
    ("changes", "refusal"),
    [
        ({"sites": ("2",)}, "2 is not in the MUX that 0 measures"),
        ({"sites": ("0",)}, "measures 0 twice"),
        ({"call_id": "other"}, "makes another call than it"),
        ({"input_params": {FREQ: 5.1}}, "makes another call than it"),
    ],
    ids=["another-mux", "itself", "another-call", "other-parameters"],
)
def test_a_plan_whose_members_a_scan_does_not_measure_is_refused(
    lab: Lab, changes: dict[str, Any], refusal: str
) -> None:
    plan = lab.plan(CALLS[0], qids=["0", "1"])
    nowhere: dict[str, Any] = {
        "writes": frozenset(), "output_writes": (), "optional_writes": frozenset(),
        "update_params": False,
    }  # fmt: skip
    representative, member = (replace(op, **nowhere) for op in plan.ops)
    member = replace(member, **changes)

    with pytest.raises(ValueError, match=refusal):
        lab.running.run(replace(plan, ops=(representative, member)), execution_record=execution())

    assert lab.backend.events == []


def test_a_scan_planned_on_another_mapping_is_refused(lab: Lab) -> None:
    """The mapping changed since planning: qubit 0 no longer stands for its MUX."""
    plan = lab.plan(CALLS[0])
    lab.use(MuxMapping.from_groups({0: ("1", "0"), 1: ("2", "3")}))

    with pytest.raises(ValueError, match=r"runs on its MUX's representative \(1\), not on 0"):
        lab.running.run(plan, execution_record=execution())

    assert lab.backend.events == []
