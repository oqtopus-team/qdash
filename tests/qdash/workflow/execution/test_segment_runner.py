"""A calibration spec's segments run in order on one V2 session, under their caps."""

from __future__ import annotations

import contextlib
import threading
import time
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
from typing_extensions import override

from qdash.common.execution_resources import UNCONFIRMED_WORKERS_NOTE_KEY
from qdash.datamodel.calibration_spec import CalibrationSpec, TwoQubitStep
from qdash.plugin_sdk import TopologyView
from qdash.repository.calibration_state import (
    CalibrationTarget,
    CalibrationWriteOptions,
    InMemoryCalibrationStateStore,
)
from qdash.workflow.core import BatchPolicy, HardwareProfile, Scheduler, TaskCall
from qdash.workflow.core.operation import Batch
from qdash.workflow.core.scheduler import OpOutcome
from qdash.workflow.execution import run_segments, run_spec
from qdash.workflow.execution.segment_runner import NOTE_RUNTIME_KEY, TARGET_PLAN_NOTE_KEY
from qdash.workflow.execution.session import UnconfirmedWorkerError
from qdash.workflow.planning import plan_from_steps
from qdash.workflow.planning.graph import (
    BarrierSegment,
    CalibrationSegment,
    PlanningContext,
    lower_calibration_spec,
)
from qdash.workflow.planning.pair_planning import calibration_state_from_store

from ..core.fakes import FREQ, AmplitudeRunner, CheckAmplitude, CheckFreq, FakeBackend
from ..core.helpers import line_device, op
from ..planning.test_graph import FailsOnZero, TimedCR
from .test_session import (
    CHIP,
    PROJECT,
    TASKS,
    Recording,
    Timed,
    calibration,
    disjoint_device,
    eventually,
    execution,
    plan_of,
    session,
    stored,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from pathlib import Path

    from qdash.plugin_sdk import BaseBackend, RunResult
    from qdash.workflow.execution import SegmentOutcome
    from qdash.workflow.execution.session import ExecutionSession
    from qdash.workflow.planning.graph import ExecutionSegment

QUBITS = [str(q) for q in range(6)]


class SlowRunner(AmplitudeRunner):
    @override
    def run(self, backend: Any, qids: list[str]) -> RunResult:
        return _timed(backend, qids, lambda: super(SlowRunner, self).run(backend, qids))


class Slow(CheckAmplitude):
    """An amplitude check that may measure many qubits in one call, logging each one's
    start and end."""

    name = "Slow"

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self._runner = SlowRunner()

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return _timed(backend, [qid], lambda: super(Slow, self).run(backend, qid))


def _timed(backend: Any, qids: list[str], measure: Callable[[], RunResult]) -> RunResult:
    assert isinstance(backend, FakeBackend)
    backend.events.extend(("start", "slow", qid, time.monotonic()) for qid in qids)
    time.sleep(0.05)
    backend.events.extend(("end", "slow", qid, time.monotonic()) for qid in qids)
    return measure()


TASKS.update({"Slow": Slow, "TimedCR": TimedCR})


def peak(events: list[tuple[Any, ...]]) -> int:
    """The most ops measuring at once, from their logged starts and ends."""
    current = highest = 0
    for event in events:
        if event[0] == "start":
            current += 1
            highest = max(highest, current)
        elif event[0] == "end":
            current -= 1
    return highest


def measuring(events: list[tuple[Any, ...]]) -> int:
    """How many ops are still measuring after ``events``."""
    return sum(1 for e in events if e[0] == "start") - sum(1 for e in events if e[0] == "end")


def six_qubits(**values: float) -> InMemoryCalibrationStateStore:
    store = InMemoryCalibrationStateStore()
    for qid in QUBITS:
        value = values.get(f"q{qid}", 5.0)
        store.seed(CalibrationTarget(PROJECT, CHIP, qid, "qubit"), {FREQ: {"value": value}})
    for coupling in ("0-1", "2-3", "4-5"):
        store.seed(CalibrationTarget(PROJECT, CHIP, coupling, "coupling"), {})
    return store


def six_qubit_session(tmp_path: Path, **kwargs: Any) -> tuple[ExecutionSession, Recording]:
    backend = Recording()
    kwargs.setdefault("session_reuse", "safe")
    kwargs.setdefault("max_workers", 4)
    running, _ = session(
        six_qubits(), tmp_path, backend=backend, device=line_device(6, mux_size=1),
        profile=HardwareProfile("fake", max_batch_size=4), policy=BatchPolicy(), **kwargs,
    )  # fmt: skip
    return running, backend


def parse(*steps: dict[str, Any]) -> CalibrationSpec:
    return CalibrationSpec.model_validate(
        {"spec_version": 3, "targets": {"qids": QUBITS}, "steps": list(steps)}
    )


def one_qubit(step_id: str, task: str, **fields: Any) -> dict[str, Any]:
    return {"type": "OneQubit", "step_id": step_id, "tasks": [{"name": task}], **fields}


def timed(step_id: str, step: int, **fields: Any) -> dict[str, Any]:
    call = {"name": "Timed", "call_id": step_id, "run": {"step": step}}
    return {"type": "OneQubit", "step_id": step_id, "tasks": [call], **fields}


def two_qubit(step_id: str, **fields: Any) -> dict[str, Any]:
    call = {"name": "TimedCR", "update_calibration_parameters": False}
    return {"type": "TwoQubit", "step_id": step_id, "tasks": [call], **fields}


def lower(
    spec: CalibrationSpec, targets: dict[str, list[str]], backend: FakeBackend
) -> tuple[ExecutionSegment, ...]:
    return lower_calibration_spec(spec, step_targets=targets, task_registry=TASKS, backend=backend)


def records(segment: CalibrationSegment) -> Any:
    return contextlib.nullcontext(execution(f"20261230-{segment.segment_id}"))


class Executions:
    """Opens each segment's Execution and logs how it closed, with the note it closed with."""

    def __init__(self) -> None:
        self.log: list[tuple[str, str]] = []
        self.notes: dict[str, dict[str, Any]] = {}

    @contextlib.contextmanager
    def __call__(self, segment: CalibrationSegment) -> Generator[Any, None, None]:
        key = segment.segment_id
        record = execution(f"20261230-{key}")
        self.log.append((key, "opened"))
        try:
            yield record
        except BaseException:
            self.log.append((key, "failed"))
            raise
        else:
            self.log.append((key, "completed"))
        finally:
            self.notes[key] = dict(record.state.note.extra)


@pytest.mark.parametrize(("cap", "expected"), [(2, 2), (None, 6)], ids=["capped", "uncapped"])
def test_no_more_ops_than_the_cap_measure_at_once(
    tmp_path: Path, cap: int | None, expected: int
) -> None:
    running, backend = six_qubit_session(tmp_path)
    # A batching step: uncapped, its six qubits share one call.
    [segment] = lower(parse(one_qubit("amp", "Slow", batch=True)), {"amp": QUBITS}, backend)
    assert isinstance(segment, CalibrationSegment)

    summary = running.run(segment.plan, execution_record=execution(), max_concurrency=cap)

    assert summary.status_counts == {"succeeded": 6} and summary.ok
    assert peak(backend.events) == expected


def test_a_fused_proposal_starts_as_far_as_the_cap_leaves_room() -> None:
    ops = [op(f"a{i}", [str(i)]) for i in range(4)]
    engine = Scheduler(
        line_device(4, mux_size=1), HardwareProfile("p", max_batch_size=4), max_in_flight_ops=2
    )
    engine.submit(ops)
    engine.admit(Batch("first", (ops[0],)), 0.0)

    # One op runs and one slot is left: the four-op proposal starts one op, not none.
    [second] = engine.dispatch(BatchPolicy(), 0.0)
    assert second.op_ids == ("a1",)
    assert engine.dispatch(BatchPolicy(), 0.0) == []
    refused = engine.can_admit(Batch(engine.new_batch_id(), (ops[2],)), 0.0)
    assert (refused.ok, refused.reason) == (False, "a2: in_flight_cap")

    engine.complete_batch("first", {"a0": OpOutcome("succeeded")}, 1.0)
    [third] = engine.dispatch(BatchPolicy(), 1.0)
    assert third.op_ids == ("a2",)


@pytest.mark.parametrize("cap", [0, -1, True, 1.5])
def test_an_invalid_cap_is_refused_before_the_hardware(tmp_path: Path, cap: Any) -> None:
    running, backend = six_qubit_session(tmp_path)
    [segment] = lower(parse(one_qubit("amp", "Slow")), {"amp": QUBITS}, backend)
    assert isinstance(segment, CalibrationSegment)

    with pytest.raises(ValueError, match="max_concurrency must be an int of at least 1"):
        running.run(segment.plan, execution_record=execution(), max_concurrency=cap)
    with pytest.raises(ValueError, match="max_in_flight_ops must be an int of at least 1"):
        Scheduler(line_device(1), HardwareProfile("p"), max_in_flight_ops=cap)

    assert backend.events == []


PIPELINE = parse(
    {"type": "ConfigureAll"},
    timed("sched", 1),
    timed("seq", 2, execution_mode="sequential"),
    timed("man", 3, execution_mode="manual", rounds=[["0", "2", "4"], ["1", "3", "5"]]),
    {"type": "FilterByStatus", "step": "sched"},
    two_qubit("cr_auto", max_parallel_ops=2),
    two_qubit("cr_man", execution_mode="manual", rounds=[[["0", "1"], ["2", "3"]], [["4", "5"]]]),
    one_qubit("batch", "CheckFreq", execution_mode="parallel_batch"),
)
PIPELINE_TARGETS = {
    "sched": QUBITS,
    "seq": ["0", "1", "2"],
    "man": QUBITS,
    "cr_auto": ["0-1", "2-3", "4-5"],
    "cr_man": ["0-1", "2-3", "4-5"],
}


class Barriers:
    """The step runtime of the barrier steps: logs each, and ConfigureAll writes the
    calibration database as a hardware setup step may."""

    def __init__(self, store: InMemoryCalibrationStateStore, backend: Recording) -> None:
        self.store, self.backend = store, backend

    def __call__(self, segment: BarrierSegment) -> str:
        self.backend.events.append(("barrier", segment.node.key))
        if segment.node.key == "configure_all":
            options = CalibrationWriteOptions(username="bob", source="workflow")
            target = CalibrationTarget(PROJECT, CHIP, "0", "qubit")
            self.store.apply_parameters(target, {FREQ: {"value": 6.5, "unit": ""}}, options)
            target = CalibrationTarget(PROJECT, CHIP, "2", "qubit")
            self.store.apply_parameters(target, {"bias": {"value": 0.25, "unit": ""}}, options)
        return f"ran {segment.node.key}"


def test_a_whole_spec_runs_segment_after_segment(tmp_path: Path) -> None:
    Timed.DELAYS.clear()
    TimedCR.DELAYS.clear()
    # Long enough that three independent couplings would all measure at once uncapped.
    TimedCR.DELAYS.update(dict.fromkeys(["0-1", "2-3", "4-5"], 0.1))
    store, backend, recreated = six_qubits(), Recording(), []
    running, history = session(
        store, tmp_path, backend=backend, device=line_device(6, mux_size=1),
        profile=HardwareProfile("fake", max_batch_size=4), policy=BatchPolicy(),
        max_workers=4, session_reuse="safe",
        recreate=lambda _backend, fingerprint: recreated.append(fingerprint),
    )  # fmt: skip
    segments = lower(PIPELINE, PIPELINE_TARGETS, backend)
    ends: list[tuple[str, int]] = []

    def completed(_segment: ExecutionSegment, outcome: SegmentOutcome) -> None:
        ends.append((outcome.segment_id, len(backend.events)))

    result = run_segments(
        segments,
        running,
        execution_factory=records,
        barrier_runner=Barriers(store, backend),
        on_segment_complete=completed,
    )

    assert [(o.segment_id, o.kind, o.step_ids) for o in result.outcomes] == [
        ("configure_all", "barrier", ("configure_all",)),
        ("segment-1", "calibration", ("sched", "seq", "man")),
        ("filter_by_status", "barrier", ("filter_by_status",)),
        ("segment-2", "calibration", ("cr_auto", "cr_man")),
        ("batch", "barrier", ("batch",)),
    ]
    # A capped step shares its segment, which carries its cap.
    capped = {
        s.segment_id: dict(s.step_caps) for s in segments if isinstance(s, CalibrationSegment)
    }
    assert capped == {"segment-1": {}, "segment-2": {"cr_auto": 2}}
    assert result.ok and result.failed_segments == ()
    assert result.outcomes[0].barrier_result == "ran configure_all"
    assert result.outcomes[0].barrier_reason == "hardware_mode"
    assert result.outcomes[2].barrier_reason == "transform"
    # No op measures across a barrier, and each barrier runs in its place.
    barriers = [
        backend.events.index(("barrier", key))
        for key in ("configure_all", "filter_by_status", "batch")
    ]
    assert barriers == sorted(barriers) and barriers[0] == 0
    assert all(measuring(backend.events[:at]) == 0 for at in barriers)
    first_cr = next(i for i, e in enumerate(backend.events) if e[:2] == ("start", "cr"))
    assert first_cr > barriers[1]
    bounds = dict(ends)
    cr_events = backend.events[bounds["filter_by_status"] : bounds["segment-2"]]
    # cr_auto's three independent couplings run at most two at once; cr_man's rounds too.
    assert peak(cr_events) == 2
    summaries = {o.segment_id: o.summary for o in result.outcomes if o.summary is not None}
    assert summaries["segment-2"] is not None and summaries["segment-2"].status_counts == {
        "succeeded": 8
    }  # Three couplings of each step, and the two ordering barriers around cr_man's rounds.
    # The value ConfigureAll wrote is what the first segment measured from, and what the
    # session's store holds for a parameter no op writes.
    assert history.final("Timed", "0").input_parameters[FREQ].value == 6.5
    bias = running.store.current(("2", "bias"))
    assert bias is not None and bias.value == 0.25 and bias.source_op_id == "database"
    # ConfigureAll set the hardware up: the first segment recreated the session.
    first = summaries["segment-1"]
    assert first is not None and first.sessions_recreated == 1
    assert stored(store, "0")[FREQ]["value"] == 6.5


@pytest.mark.parametrize(
    ("reason", "recreations"),
    [("transform", 0), ("hardware_mode", 1), ("explicit", 1)],
)
def test_only_a_barrier_that_may_set_the_hardware_up_recreates_the_session(
    tmp_path: Path, reason: str, recreations: int
) -> None:
    store, backend, recreated = six_qubits(), Recording(), []
    running, _ = session(
        store, tmp_path, backend=backend, device=line_device(6, mux_size=1),
        session_reuse="safe", recreate=lambda _b, fingerprint: recreated.append(fingerprint),
    )  # fmt: skip
    spec = parse(timed("s1", 1), {"type": "FilterByStatus", "step": "s1"}, timed("s2", 2))
    first, barrier, second = lower(spec, {"s1": QUBITS, "s2": QUBITS}, backend)
    assert isinstance(barrier, BarrierSegment) and barrier.reason == "transform"

    result = run_segments(
        [first, replace(barrier, reason=reason), second],
        running,
        execution_factory=records,
        barrier_runner=lambda _segment: None,
    )

    summaries = [o.summary for o in result.outcomes if o.summary is not None]
    assert [s.sessions_recreated for s in summaries] == [0, recreations]
    assert len(recreated) == recreations


def test_a_barrier_without_a_runner_is_refused_before_anything_runs(tmp_path: Path) -> None:
    running, backend = six_qubit_session(tmp_path)
    segments = lower(PIPELINE, PIPELINE_TARGETS, backend)
    made: list[str] = []

    def factory(segment: CalibrationSegment) -> Any:
        made.append(segment.segment_id)
        return records(segment)

    # The calibration segment before the first barrier does not run either.
    assert isinstance(segments[1], CalibrationSegment)
    with pytest.raises(ValueError, match="'filter_by_status' is a transform barrier"):
        run_segments(segments[1:], running, execution_factory=factory)

    assert made == [] and backend.events == []


def test_an_invalid_segment_cap_is_refused_before_anything_runs(tmp_path: Path) -> None:
    running, backend = six_qubit_session(tmp_path)
    first, *_ = (
        s for s in lower(PIPELINE, PIPELINE_TARGETS, backend) if isinstance(s, CalibrationSegment)
    )
    broken = replace(first, segment_id="broken", max_concurrency=0)

    with pytest.raises(ValueError, match="broken: max_concurrency must be an int of at least 1"):
        run_segments([first, broken], running, execution_factory=records)

    assert backend.events == []


@pytest.mark.parametrize("failing", ["barrier", "factory"])
def test_a_raising_segment_stops_the_run(tmp_path: Path, failing: str) -> None:
    running, backend = six_qubit_session(tmp_path)
    spec = parse(timed("s1", 1), {"type": "ConfigureAll"}, timed("s2", 2))
    segments = lower(spec, {"s1": QUBITS, "s2": QUBITS}, backend)
    made: list[str] = []

    def factory(segment: CalibrationSegment) -> Any:
        made.append(segment.segment_id)
        if failing == "factory" and segment.segment_id == "segment-2":
            raise RuntimeError("no execution record")
        return records(segment)

    def barrier(_segment: BarrierSegment) -> None:
        if failing == "barrier":
            raise RuntimeError("box unreachable")

    with pytest.raises(RuntimeError, match=r"box unreachable|no execution record"):
        run_segments(segments, running, execution_factory=factory, barrier_runner=barrier)

    assert made == (["segment-1"] if failing == "barrier" else ["segment-1", "segment-2"])
    assert not [e for e in backend.events if e[:2] == ("start", 2)]
    # The barrier may have touched the hardware even though it raised.
    assert running.freshness.invalidated


@pytest.mark.parametrize("run", ["segments", "spec"])
def test_a_segment_completes_inside_its_open_execution(tmp_path: Path, run: str) -> None:
    running, backend = six_qubit_session(tmp_path)
    executions = Executions()
    spec = parse(timed("s", 1))

    def completed(segment: ExecutionSegment, _outcome: SegmentOutcome) -> None:
        assert isinstance(segment, CalibrationSegment)
        executions.log.append((segment.segment_id, "recorded"))

    if run == "segments":
        run_segments(
            lower(spec, {"s": QUBITS}, backend),
            running,
            execution_factory=executions,
            on_segment_complete=completed,
        )
    else:
        run_spec(
            spec,
            running,
            planning=line_planning(),
            execution_factory=executions,
            step_targets={"s": QUBITS},
            on_segment_complete=completed,
        )

    assert [event for _, event in executions.log] == ["opened", "recorded", "completed"]
    note = executions.notes["segment-1"]
    assert note[NOTE_RUNTIME_KEY]["batches_executed"] >= 1
    assert UNCONFIRMED_WORKERS_NOTE_KEY not in note


@pytest.mark.parametrize("ending", ["returned", "interrupted"])
def test_workers_never_seen_to_end_are_noted_before_the_execution_closes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    running, backend = six_qubit_session(tmp_path)
    segments = lower(parse(timed("s", 1), {"type": "ConfigureAll"}), {"s": QUBITS}, backend)
    held = {"batch-1": ("/fences/batch-1", "connection lost")}
    monkeypatch.setattr(running, "unconfirmed_worker_details", lambda: held)
    if ending == "interrupted":

        def interrupted(*args: Any, **kwargs: Any) -> Any:
            raise KeyboardInterrupt

        monkeypatch.setattr(running, "run", interrupted)
    executions, ran = Executions(), []
    expected = UnconfirmedWorkerError if ending == "returned" else KeyboardInterrupt

    with pytest.raises(expected):
        run_segments(
            segments,
            running,
            execution_factory=executions,
            barrier_runner=lambda b: ran.append(b.node.key),
        )

    assert [event for _, event in executions.log] == ["opened", "failed"]
    assert executions.notes["segment-1"][UNCONFIRMED_WORKERS_NOTE_KEY] == {
        "batch-1": {"fence_path": "/fences/batch-1", "reason": "connection lost"}
    }
    assert ran == []


def test_a_segment_with_ops_left_unrun_is_not_ok(tmp_path: Path) -> None:
    running, backend = six_qubit_session(tmp_path)
    # Qubit 0's drive line was quarantined by an earlier run: its op can never start.
    running.quarantined.add("drive:0")
    [segment] = lower(parse(timed("s", 1)), {"s": ["0", "1"]}, backend)
    assert isinstance(segment, CalibrationSegment)

    result = run_segments([segment], running, execution_factory=records)

    [outcome] = result.outcomes
    summary = outcome.summary
    assert summary is not None
    assert summary.status_counts == {"succeeded": 1, "ready": 1}
    assert summary.failed_ops == () and not summary.ok
    assert not result.ok and result.failed_segments == ("segment-1",)


def test_ops_the_host_cannot_fit_leave_the_segment_not_ok(tmp_path: Path) -> None:
    running, _ = session(
        six_qubits(), tmp_path, device=line_device(6, mux_size=1),
        profile=HardwareProfile("fake", memory_mib_per_target=2.0, memory_budget_mib=1.0),
    )  # fmt: skip
    plan = plan_of(("s", ["0"], [TaskCall("CheckFreq")]))
    segment = CalibrationSegment("segment-1", (), plan)

    result = run_segments([segment], running, execution_factory=records)

    summary = result.outcomes[0].summary
    assert summary is not None and summary.batches_executed == 0
    assert summary.failed_ops == () and "succeeded" not in summary.status_counts
    assert not summary.ok and not result.ok and result.failed_segments == ("segment-1",)


def test_an_empty_segment_is_ok(tmp_path: Path) -> None:
    running, backend = six_qubit_session(tmp_path)
    segment = CalibrationSegment("segment-1", (), plan_from_steps([], TASKS, name="empty"))

    result = run_segments([segment], running, execution_factory=records)

    summary = result.outcomes[0].summary
    assert summary is not None and summary.status_counts == {} and summary.ok
    assert result.ok and backend.events == []


@pytest.mark.parametrize("reason", ["hardware_mode", "explicit"])
def test_no_barrier_sets_the_hardware_up_while_abandoned_workers_still_measure(
    tmp_path: Path, reason: str
) -> None:
    measuring, release = threading.Event(), threading.Event()

    class Held(CheckFreq):
        """Measures until the test lets it finish."""

        name = "Held"

        @override
        def run(self, backend: BaseBackend, qid: str) -> RunResult:
            measuring.set()
            assert release.wait(timeout=5.0)
            return super().run(backend, qid)

    class Stops(CheckFreq):
        """The operator stops the run once the other worker is measuring."""

        name = "Stops"

        @override
        def run(self, backend: BaseBackend, qid: str) -> RunResult:
            assert measuring.wait(timeout=5.0)
            raise KeyboardInterrupt

    TASKS.update({"Held": Held, "Stops": Stops})
    backend = Recording()
    running, _ = session(
        calibration(q0=5.0, q2=5.0), tmp_path, backend=backend, device=disjoint_device(),
        max_workers=2, session_reuse="safe",
    )  # fmt: skip
    interrupted = plan_of(
        ("held", ["0"], [TaskCall("Held", update_params=False)]),
        ("stop", ["2"], [TaskCall("Stops", update_params=False)]),
    )
    with pytest.raises(KeyboardInterrupt):
        running.run(interrupted, execution_record=execution())
    spec = parse({"type": "ConfigureAll"}, timed("s", 1))
    barrier, segment = lower(spec, {"s": ["2"]}, backend)
    assert isinstance(barrier, BarrierSegment) and isinstance(segment, CalibrationSegment)
    segments = [replace(barrier, reason=reason), segment]
    ran: list[str] = []

    def setup(step: BarrierSegment) -> None:
        ran.append(step.node.key)

    try:
        with pytest.raises(RuntimeError, match=r"abandoned workers .* still finishing"):
            run_segments(segments, running, execution_factory=records, barrier_runner=setup)
        assert ran == []
    finally:
        release.set()

    eventually(lambda: not running._unfinished)
    # The interrupted measurement quarantined its target until an operator checked it.
    for resource in sorted(running.quarantined):
        running.release_quarantine(resource)
    result = run_segments(segments, running, execution_factory=records, barrier_runner=setup)
    assert ran == ["configure_all"] and result.ok


def test_a_barrier_after_a_segment_waits_for_abandoned_workers(tmp_path: Path) -> None:
    running, backend = six_qubit_session(tmp_path)
    segments = lower(parse(timed("s", 1), {"type": "ConfigureAll"}), {"s": ["0"]}, backend)
    ran: list[str] = []

    def completed(segment: ExecutionSegment, _outcome: SegmentOutcome) -> None:
        if isinstance(segment, CalibrationSegment):
            # As if a worker of this segment were still measuring after an interrupt.
            running._unfinished = 1

    with pytest.raises(RuntimeError, match="abandoned workers"):
        run_segments(
            segments,
            running,
            execution_factory=records,
            barrier_runner=lambda b: ran.append(b.node.key),
            on_segment_complete=completed,
        )

    assert ran == []
    assert [e for e in backend.events if e[0] == "start"]


# --- Planning again after a filter ---------------------------------------------------------

RISING = {f"q{qid}": 5.0 + int(qid) / 10 for qid in QUBITS}
"""Frequencies rising with the qubit ID: a CR runs from qubit i to i + 1."""


def line_planning(**overrides: Any) -> PlanningContext:
    couplings = tuple(
        pair for i in range(5) for pair in ((str(i), str(i + 1)), (str(i + 1), str(i)))
    )
    fields: dict[str, Any] = {
        "chip_id": CHIP,
        "candidate_qids": frozenset(QUBITS),
        "topology": TopologyView(qubits=tuple(QUBITS), couplings=couplings),
        "qid_to_mux": {qid: int(qid) // 2 for qid in QUBITS},
    }
    return PlanningContext(**{**fields, **overrides})


def cr_step(step_id: str, **fields: Any) -> dict[str, Any]:
    call = {"name": "TimedCR", "call_id": step_id, "update_calibration_parameters": False}
    return {"type": "TwoQubit", "step_id": step_id, "tasks": [call], **fields}


class Filter:
    """A FilterByStatus barrier that drops ``dropped``, and the replanning after it: the
    survivors, and the calibration the store holds now."""

    def __init__(self, store: InMemoryCalibrationStateStore, dropped: set[str]) -> None:
        self.store, self.dropped = store, dropped
        self.ran: list[str] = []

    def __call__(self, segment: BarrierSegment) -> frozenset[str]:
        self.ran.append(segment.node.key)
        return frozenset(QUBITS) - self.dropped

    def replan(
        self, segment: BarrierSegment, survivors: frozenset[str], planning: PlanningContext
    ) -> PlanningContext:
        state = calibration_state_from_store(
            self.store, project_id=PROJECT, chip_id=CHIP, targets=survivors
        )
        return replace(planning, candidate_qids=survivors, calibration_state=state)


def test_a_two_qubit_step_after_a_filter_plans_its_couplings_among_the_survivors(
    tmp_path: Path,
) -> None:
    TimedCR.DELAYS.clear()
    store = six_qubits(**RISING)
    backend = Recording()
    running, _ = session(
        store, tmp_path, backend=backend, device=line_device(6, mux_size=1),
        profile=HardwareProfile("fake", max_batch_size=4), session_reuse="safe", max_workers=4,
    )  # fmt: skip
    spec = parse(
        one_qubit("freq", "CheckFreq"),
        cr_step("cr", execution_mode="auto", scheduler="qubex-cr"),
        {"type": "FilterByStatus", "step": "freq"},
        cr_step("cr_after", scheduler="qubex-cr"),
        cr_step("zx", targets_from="cr"),
    )
    state = calibration_state_from_store(store, project_id=PROJECT, chip_id=CHIP, targets=QUBITS)
    planning = line_planning(calibration_state=state)
    filtering = Filter(store, dropped={"2"})
    records: dict[str, Any] = {}

    def execution_factory(segment: CalibrationSegment) -> Any:
        records[segment.segment_id] = execution(f"20261231-{segment.segment_id}")
        return contextlib.nullcontext(records[segment.segment_id])

    result = run_spec(
        spec,
        running,
        planning=planning,
        execution_factory=execution_factory,
        step_targets={"freq": QUBITS},
        barrier_runner=filtering,
        replan=filtering.replan,
    )

    assert result.ok and filtering.ran == ["filter_by_status"]
    plans = result.target_plans
    assert set(plans["cr"].selected_targets) == {"0-1", "1-2", "2-3", "3-4", "4-5"}
    # Planned again on the survivors: nothing on qubit 2, and the planner says why.
    assert set(plans["cr_after"].selected_targets) == {"0-1", "3-4", "4-5"}
    reasons = {e.target: e.reason for e in plans["cr_after"].excluded}
    assert reasons["1-2"] == reasons["2-3"] == "qubits ['2'] are not candidate qubits"
    # The reused plan is cr's, less what the filter dropped since.
    assert set(plans["zx"].selected_targets) == {"0-1", "3-4", "4-5"}
    assert (
        "were dropped after step 'cr' planned it"
        in {e.target: e.reason for e in plans["zx"].excluded}["1-2"]
    )
    ran = [event[2] for event in backend.events if event[:2] == ("start", "cr")]
    assert sorted(ran) == sorted(
        [*plans["cr"].selected_targets, *plans["cr_after"].selected_targets,
         *plans["zx"].selected_targets]
    )  # fmt: skip
    # Each segment's execution notes the plan each of its steps ran with.
    first, second = records["segment-1"], records["segment-2"]
    assert set(first.state.note.extra[TARGET_PLAN_NOTE_KEY]) == {"freq", "cr"}
    noted = second.state.note.extra[TARGET_PLAN_NOTE_KEY]
    assert set(noted) == {"cr_after", "zx"}
    assert sorted(noted["cr_after"]["selected_targets"]) == ["0-1", "3-4", "4-5"]
    assert {"target": "1-2", "reason": "qubits ['2'] are not candidate qubits"} in noted[
        "cr_after"
    ]["excluded"]
    persisted = second.repository.find_by_id(second.execution_id)
    assert persisted is not None and persisted.note[TARGET_PLAN_NOTE_KEY] == noted


def test_without_replanning_the_steps_after_a_barrier_keep_the_run_s_candidates(
    tmp_path: Path,
) -> None:
    TimedCR.DELAYS.clear()
    store = six_qubits(**RISING)
    running, _ = session(
        store, tmp_path, backend=Recording(), device=line_device(6, mux_size=1),
        profile=HardwareProfile("fake", max_batch_size=4), session_reuse="safe",
    )  # fmt: skip
    spec = parse(
        one_qubit("freq", "CheckFreq"),
        {"type": "FilterByStatus", "step": "freq"},
        cr_step("cr", scheduler="qubex-cr"),
    )
    state = calibration_state_from_store(store, project_id=PROJECT, chip_id=CHIP, targets=QUBITS)

    result = run_spec(
        spec,
        running,
        planning=line_planning(calibration_state=state),
        execution_factory=records,
        step_targets={"freq": QUBITS},
        barrier_runner=lambda segment: None,
    )

    assert result.ok
    assert set(result.target_plans["cr"].selected_targets) == {"0-1", "1-2", "2-3", "3-4", "4-5"}


def run_filtered(
    tmp_path: Path,
    spec: CalibrationSpec,
    dropped: set[str],
    targets: dict[str, list[str]] | None = None,
) -> tuple[Any, Recording, Filter]:
    TimedCR.DELAYS.clear()
    store = six_qubits(**RISING)
    backend = Recording()
    running, _ = session(
        store, tmp_path, backend=backend, device=line_device(6, mux_size=1),
        profile=HardwareProfile("fake", max_batch_size=4), session_reuse="safe",
    )  # fmt: skip
    state = calibration_state_from_store(store, project_id=PROJECT, chip_id=CHIP, targets=QUBITS)
    filtering = Filter(store, dropped=dropped)
    result = run_spec(
        spec,
        running,
        planning=line_planning(calibration_state=state),
        execution_factory=records,
        step_targets={"freq": QUBITS, "after": QUBITS, **(targets or {})},
        barrier_runner=filtering,
        replan=filtering.replan,
    )
    return result, backend, filtering


def test_after_a_filter_that_drops_every_qubit_nothing_more_is_measured(tmp_path: Path) -> None:
    spec = parse(
        one_qubit("freq", "CheckFreq"),
        cr_step("cr", scheduler="qubex-cr"),
        {"type": "FilterByStatus", "step": "freq"},
        one_qubit("after", "Slow"),
        cr_step("cr_after", scheduler="qubex-cr"),
        cr_step("zx", targets_from="cr"),
    )

    result, backend, _ = run_filtered(tmp_path, spec, dropped=set(QUBITS))

    plans = result.target_plans
    assert set(plans["cr"].selected_targets) == {"0-1", "1-2", "2-3", "3-4", "4-5"}
    for key in ("after", "cr_after", "zx"):
        assert plans[key].selected_targets == (), key
        assert plans[key].excluded, key
    measured = {event[2] for event in backend.events if event[0] == "start"}
    # Only the couplings planned before the filter ran; nothing after it.
    assert measured == set(plans["cr"].selected_targets)
    assert result.outcomes[-1].summary is not None and result.outcomes[-1].summary.ok


def test_manual_rounds_after_a_filter_are_refused_before_they_measure(tmp_path: Path) -> None:
    spec = parse(
        timed("early", 1, rounds=[["0", "2"], ["4"]]),
        one_qubit("freq", "CheckFreq"),
        {"type": "FilterByStatus", "step": "freq"},
        cr_step("late", rounds=[[["0", "1"]], [["2", "3"]]]),
    )

    with pytest.raises(ValueError, match=r"step 'late': its manual rounds run qubits \['2'\]"):
        run_filtered(
            tmp_path,
            spec,
            dropped={"2"},
            targets={"early": ["0", "2", "4"], "late": ["0-1", "2-3"]},
        )


def test_manual_rounds_that_ran_before_a_filter_are_not_checked_again(tmp_path: Path) -> None:
    spec = parse(
        timed("early", 1, rounds=[["0", "2"], ["4"]]),
        one_qubit("freq", "CheckFreq"),
        {"type": "FilterByStatus", "step": "freq"},
        cr_step("late", rounds=[[["0", "1"]], [["4", "5"]]]),
    )

    result, backend, filtering = run_filtered(
        tmp_path, spec, dropped={"2"}, targets={"early": ["0", "2", "4"], "late": ["0-1", "4-5"]}
    )

    assert result.ok and filtering.ran == ["filter_by_status"]
    late = [event[2] for event in backend.events if event[:2] == ("start", "cr")]
    assert sorted(late) == ["0-1", "4-5"]


@pytest.mark.parametrize("cap", [None, 1], ids=["default_cap", "cap_1"])
def test_a_failed_frequency_holds_back_the_automatic_two_qubit_step_that_reads_it(
    tmp_path: Path, cap: int | None
) -> None:
    """Q0's frequency calibration fails; Q1 to Q3 move to 5.25. The automatic two-qubit step
    right after it, capped, shares the plan: 0-1 reads Q0's frequency, so it is skipped and
    publishes nothing, while 2-3 runs on its fresh frequencies."""
    TASKS["FailsOnZero"] = FailsOnZero
    store = six_qubits()
    running, _ = session(
        store, tmp_path, backend=Recording(), device=line_device(6, mux_size=1),
        session_reuse="safe", max_workers=4,
    )  # fmt: skip
    freq = {"name": "FailsOnZero", "run": {"detuning": 0.25}, "on_failure": "stop"}
    cr: dict[str, Any] = {"type": "TwoQubit", "step_id": "cr", "tasks": [{"name": "CheckCR"}]}
    if cap is not None:
        cr["max_parallel_ops"] = cap
    spec = parse({"type": "OneQubit", "step_id": "freq", "tasks": [freq]}, cr)
    segments: list[CalibrationSegment] = []

    def execution_factory(segment: CalibrationSegment) -> Any:
        segments.append(segment)
        return contextlib.nullcontext(execution(f"20261231-{segment.segment_id}"))

    result = run_spec(
        spec,
        running,
        planning=line_planning(),
        execution_factory=execution_factory,
        step_targets={"freq": ["0", "1", "2", "3"], "cr": ["0-1", "2-3"]},
    )

    [segment] = segments
    assert [node.key for node in segment.steps] == ["freq", "cr"]
    assert segment.step_caps == {"cr": 10 if cap is None else cap}
    [outcome] = result.outcomes
    assert outcome.summary is not None
    assert outcome.summary.status_counts == {"succeeded": 4, "failed": 1, "skipped": 1}
    engine = running.scheduler
    assert engine is not None
    assert engine.status("cr:CheckCR@0-1") == "skipped"
    assert engine.status("cr:CheckCR@2-3") == "succeeded"
    assert stored(store, "0-1", "coupling") == {}
    assert stored(store, "2-3", "coupling")["cr_amplitude"]["value"] == 0.0
    assert stored(store, "1")[FREQ]["value"] == 5.25
    assert stored(store, "0")[FREQ]["value"] == 5.0


def test_a_step_cap_holds_while_the_step_shares_the_plan(tmp_path: Path) -> None:
    """Three independent couplings run at most one at a time under a cap of one, while the
    qubit step they share the plan with runs as the hardware allows."""
    TimedCR.DELAYS.clear()
    TimedCR.DELAYS.update(dict.fromkeys(["0-1", "2-3", "4-5"], 0.05))
    running, backend = six_qubit_session(tmp_path)
    spec = parse(timed("before", 1), two_qubit("cr", max_parallel_ops=1))
    [segment] = lower(spec, {"before": QUBITS, "cr": ["0-1", "2-3", "4-5"]}, backend)
    assert isinstance(segment, CalibrationSegment) and segment.step_caps == {"cr": 1}

    summary = running.run(segment.plan, execution_record=execution(), step_caps=segment.step_caps)

    assert summary.status_counts == {"succeeded": 9}
    cr_events = [e for e in backend.events if len(e) > 1 and e[1] == "cr"]
    assert peak(cr_events) == 1
    with pytest.raises(ValueError, match="step 'cr' cap must be an int of at least 1"):
        running.run(segment.plan, execution_record=execution("2"), step_caps={"cr": 0})


def test_replan_mutating_later_step_target_assignment_uses_updated_spec(tmp_path: Path) -> None:
    """When ``replan`` mutates a later step's target assignment on ``spec``, ``run_spec``
    rebuilds the graph from the mutated spec instead of reusing the stale initial graph."""
    TimedCR.DELAYS.clear()
    store = six_qubits(**RISING)
    backend = Recording()
    running, _ = session(
        store, tmp_path, backend=backend, device=line_device(6, mux_size=1),
        profile=HardwareProfile("fake", max_batch_size=4), session_reuse="safe",
    )  # fmt: skip
    spec = parse(
        one_qubit("freq", "CheckFreq"),
        cr_step("cr", scheduler="qubex-cr"),
        {"type": "FilterByStatus", "step": "freq"},
        cr_step("late"),
    )
    state = calibration_state_from_store(store, project_id=PROJECT, chip_id=CHIP, targets=QUBITS)
    stale_graph = spec.logical_graph()

    def mutate_replan(
        _segment: BarrierSegment, _result: Any, planning: PlanningContext
    ) -> PlanningContext:
        # Switch ``late`` from explicit step_targets to reusing ``cr``'s plan on survivors.
        late = spec.steps[3]
        assert isinstance(late, TwoQubitStep)
        late.targets_from = "cr"
        return replace(planning, candidate_qids=frozenset({"0", "1"}))

    result = run_spec(
        spec,
        running,
        planning=line_planning(calibration_state=state),
        execution_factory=records,
        step_targets={"freq": QUBITS, "late": ["0-1", "4-5"]},
        barrier_runner=lambda _segment: None,
        replan=mutate_replan,
        graph=stale_graph,
    )

    assert result.ok
    assert result.target_plans["late"].selected_targets == ("0-1",)
    assert result.target_plans["late"].metadata["targets_from"] == "cr"
    late_events = [e[2] for e in backend.events if e[:2] == ("start", "cr")]
    assert late_events.count("0-1") == 2 and late_events.count("4-5") == 1


def test_replan_renaming_later_step_id_refuses_changed_segment_instead_of_measuring_stale_graph(
    tmp_path: Path,
) -> None:
    """When ``replan`` changes a later step's ``step_id``, ``run_spec`` sees the new graph
    and refuses the segment-shape change rather than measuring the stale step ID."""
    TimedCR.DELAYS.clear()
    store = six_qubits(**RISING)
    backend = Recording()
    running, _ = session(
        store, tmp_path, backend=backend, device=line_device(6, mux_size=1),
        profile=HardwareProfile("fake", max_batch_size=4), session_reuse="safe",
    )  # fmt: skip
    spec = parse(
        one_qubit("freq", "CheckFreq"),
        {"type": "FilterByStatus", "step": "freq"},
        cr_step("late"),
    )
    state = calibration_state_from_store(store, project_id=PROJECT, chip_id=CHIP, targets=QUBITS)

    def rename_replan(
        _segment: BarrierSegment, _result: Any, planning: PlanningContext
    ) -> PlanningContext:
        late = spec.steps[2]
        assert isinstance(late, TwoQubitStep)
        late.step_id = "late_renamed"
        return planning

    with pytest.raises(RuntimeError, match="planning the spec again changed the segments it runs"):
        run_spec(
            spec,
            running,
            planning=line_planning(calibration_state=state),
            execution_factory=records,
            step_targets={"freq": QUBITS, "late": ["0-1"], "late_renamed": ["4-5"]},
            barrier_runner=lambda _segment: None,
            replan=rename_replan,
            graph=spec.logical_graph(),
        )

    assert [e for e in backend.events if e[:2] == ("start", "cr")] == []


def test_replan_introducing_duplicate_step_id_fails_before_measuring_later_step(
    tmp_path: Path,
) -> None:
    """When ``replan`` mutates ``spec`` into an invalid duplicate ``step_id``, ``run_spec``
    raises ``ValueError`` before measuring the later segment."""
    TimedCR.DELAYS.clear()
    store = six_qubits(**RISING)
    backend = Recording()
    running, _ = session(
        store, tmp_path, backend=backend, device=line_device(6, mux_size=1),
        profile=HardwareProfile("fake", max_batch_size=4), session_reuse="safe",
    )  # fmt: skip
    spec = parse(
        one_qubit("freq", "CheckFreq"),
        {"type": "FilterByStatus", "step": "freq"},
        cr_step("late"),
    )
    state = calibration_state_from_store(store, project_id=PROJECT, chip_id=CHIP, targets=QUBITS)

    def duplicate_replan(
        _segment: BarrierSegment, _result: Any, planning: PlanningContext
    ) -> PlanningContext:
        late = spec.steps[2]
        assert isinstance(late, TwoQubitStep)
        late.step_id = "freq"
        return planning

    with pytest.raises(ValueError, match="reuses step_id 'freq'"):
        run_spec(
            spec,
            running,
            planning=line_planning(calibration_state=state),
            execution_factory=records,
            step_targets={"freq": QUBITS, "late": ["0-1"]},
            barrier_runner=lambda _segment: None,
            replan=duplicate_replan,
            graph=spec.logical_graph(),
        )

    assert [e for e in backend.events if e[:2] == ("start", "cr")] == []
