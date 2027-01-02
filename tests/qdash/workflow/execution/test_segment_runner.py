"""A calibration spec's segments run in order on one V2 session, under their caps."""

from __future__ import annotations

import contextlib
import threading
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from typing_extensions import override

from qdash.common.execution_resources import UNCONFIRMED_WORKERS_NOTE_KEY
from qdash.datamodel.calibration_spec import CalibrationSpec, TwoQubitStep
from qdash.datamodel.step_record import NOTE_FILTER_RESULTS
from qdash.plugin_sdk import TargetPlan, TopologyView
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
from qdash.workflow.planning import plan_from_steps, registry
from qdash.workflow.planning.graph import (
    BarrierSegment,
    CalibrationSegment,
    PlanningContext,
    lower_calibration_spec,
)
from qdash.workflow.planning.pair_planning import calibration_state_from_store

from ..core.fakes import FREQ, AmplitudeRunner, CheckAmplitude, CheckFreq, FakeBackend
from ..core.helpers import LastTargetFirst, line_device, op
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
    from collections.abc import Callable, Generator, Iterable, Mapping
    from pathlib import Path

    from qdash.plugin_sdk import BaseBackend, PostProcessResult, RunResult, TargetPlanRequest
    from qdash.workflow.execution import SegmentOutcome, SpecRunResult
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
        {"spec_version": 4, "targets": {"qids": QUBITS}, "steps": list(steps)}
    )


def one_qubit(step_id: str, task: str, **fields: Any) -> dict[str, Any]:
    """A step on the scheduling policy of the two-qubit steps, so they may share a segment."""
    step = {"type": "OneQubit", "step_id": step_id, "execution_mode": "auto"}
    return {**step, "tasks": [{"name": task}], **fields}


def timed(step_id: str, step: int, **fields: Any) -> dict[str, Any]:
    call = {"name": "Timed", "call_id": step_id, "run": {"step": step}}
    one = {"type": "OneQubit", "step_id": step_id, "execution_mode": "auto"}
    return {**one, "tasks": [call], **fields}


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
    timed("seq", 2, max_parallel_ops=1),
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
        (
            "segment-1",
            "calibration",
            ("sched", "seq", "man", "filter_by_status", "cr_auto", "cr_man"),
        ),
        ("batch", "barrier", ("batch",)),
    ]
    # A capped step shares its segment, which carries each cap.
    capped = {
        s.segment_id: dict(s.step_caps) for s in segments if isinstance(s, CalibrationSegment)
    }
    assert capped == {"segment-1": {"seq": 1, "cr_auto": 2}}
    assert result.ok and result.failed_segments == ()
    assert result.outcomes[0].barrier_result == "ran configure_all"
    assert result.outcomes[0].barrier_reason == "hardware_mode"
    # No op measures across a barrier, and each barrier runs in its place.
    barriers = [backend.events.index(("barrier", key)) for key in ("configure_all", "batch")]
    assert barriers == sorted(barriers) and barriers[0] == 0
    assert all(measuring(backend.events[:at]) == 0 for at in barriers)
    assert [segment_id for segment_id, _ in ends] == ["configure_all", "segment-1", "batch"]
    cr_events = [e for e in backend.events if len(e) > 1 and e[1] == "cr"]
    # cr_auto's three independent couplings run at most two at once; cr_man's rounds too.
    assert peak(cr_events) == 2
    first = result.outcomes[1]
    assert first.summary is not None and set(first.summary.status_counts) == {"succeeded"}
    assert len(first.summary.op_results) == 21 and first.excluded_ops == {}
    assert first.filter_results["filter_by_status"].eligible_qids == QUBITS
    # The value ConfigureAll wrote is what the first segment measured from, and what the
    # session's store holds for a parameter no op writes.
    assert history.final("Timed", "0").input_parameters[FREQ].value == 6.5
    bias = running.store.current(("2", "bias"))
    assert bias is not None and bias.value == 0.25
    # ConfigureAll set the hardware up: the first segment recreated the session.
    assert first.summary.sessions_recreated == 1
    assert stored(store, "0")[FREQ]["value"] == 6.5


@pytest.mark.parametrize(
    ("reason", "recreations"),
    [("planning", 0), ("hardware_mode", 1)],
)
def test_only_a_barrier_that_may_set_the_hardware_up_recreates_the_session(
    tmp_path: Path, reason: str, recreations: int
) -> None:
    store, backend, recreated = six_qubits(), Recording(), []
    running, _ = session(
        store, tmp_path, backend=backend, device=line_device(6, mux_size=1),
        session_reuse="safe", recreate=lambda _b, fingerprint: recreated.append(fingerprint),
    )  # fmt: skip
    spec = parse(timed("s1", 1), {"type": "ConfigureAll"}, timed("s2", 2))
    first, barrier, second = lower(spec, {"s1": QUBITS, "s2": QUBITS}, backend)
    assert isinstance(barrier, BarrierSegment)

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
    with pytest.raises(ValueError, match="'batch' is a hardware_mode barrier"):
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


class Drops(CheckFreq):
    """A frequency check whose fit fails on ``QUBITS``: a status filter drops them."""

    name = "Drops"
    QUBITS: ClassVar[set[str]] = set()

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        if qid in self.QUBITS:
            return self.reject(f"fit failed on {qid}")
        return super().postprocess(backend, qid, run_result)


TASKS["Drops"] = Drops
FREQ_STEP: dict[str, Any] = {
    "type": "OneQubit",
    "step_id": "freq",
    # Publishing nothing, a failure holds back no step by itself: only the filter does.
    "tasks": [{"name": "Drops", "update_calibration_parameters": False}],
}
FILTER: dict[str, Any] = {"type": "FilterByStatus", "step": "freq"}


@dataclass
class FilteredRun:
    """A run of a spec whose ``freq`` step fails on the dropped qubits."""

    result: SpecRunResult
    backend: Recording
    notes: dict[str, dict[str, Any]]
    replanned_on: list[frozenset[str] | None]

    def couplings(self) -> list[str]:
        return [event[2] for event in self.backend.events if event[:2] == ("start", "cr")]


def run_filtered(
    tmp_path: Path,
    spec: CalibrationSpec,
    dropped: set[str],
    targets: dict[str, list[str]] | None = None,
    planners: dict[str, Any] | None = None,
) -> FilteredRun:
    TimedCR.DELAYS.clear()
    Drops.QUBITS = dropped
    store, backend, executions = six_qubits(**RISING), Recording(), Executions()
    running, _ = session(
        store, tmp_path, backend=backend, device=line_device(6, mux_size=1),
        profile=HardwareProfile("fake", max_batch_size=4), session_reuse="safe", max_workers=4,
    )  # fmt: skip
    replanned_on: list[frozenset[str] | None] = []

    def stored_state(qids: Iterable[str]) -> dict[str, dict[str, Any]]:
        return calibration_state_from_store(
            store, project_id=PROJECT, chip_id=CHIP, targets=list(qids)
        )

    def replan(planning: PlanningContext) -> PlanningContext:
        replanned_on.append(planning.candidate_qids)
        state = stored_state(planning.candidate_qids or ())
        return replace(planning, calibration_state=state)

    result = run_spec(
        spec,
        running,
        planning=line_planning(
            calibration_state=stored_state(QUBITS),
            **({} if planners is None else {"planners": planners}),
        ),
        execution_factory=executions,
        step_targets={"freq": QUBITS, "after": QUBITS, **(targets or {})},
        barrier_runner=lambda _segment: None,
        replan=replan,
    )
    return FilteredRun(result, backend, executions.notes, replanned_on)


def test_a_two_qubit_step_after_a_filter_plans_its_couplings_among_the_survivors(
    tmp_path: Path,
) -> None:
    spec = parse(
        FREQ_STEP,
        cr_step("cr", execution_mode="auto", target_planner="qubex-cr"),
        FILTER,
        cr_step("cr_after", target_planner="qubex-cr"),
        cr_step("zx", targets_from="cr"),
    )

    run = run_filtered(tmp_path, spec, dropped={"2"})

    assert [outcome.step_ids for outcome in run.result.outcomes] == [
        ("freq",),
        ("cr", "filter_by_status"),
        ("cr_after", "zx"),
    ]
    # Each step that picks its couplings is planned on what the steps before it left.
    assert run.replanned_on == [frozenset(QUBITS), frozenset(QUBITS) - {"2"}]
    plans = run.result.target_plans
    assert set(plans["cr"].selected_targets) == {"0-1", "1-2", "2-3", "3-4", "4-5"}
    # Nothing on qubit 2, and the planner says why.
    assert set(plans["cr_after"].selected_targets) == {"0-1", "3-4", "4-5"}
    reasons = {e.target: e.reason for e in plans["cr_after"].excluded}
    assert reasons["1-2"] == reasons["2-3"] == "qubits ['2'] are not candidate qubits"
    # The reused plan is cr's, less what the filter dropped since.
    assert set(plans["zx"].selected_targets) == {"0-1", "3-4", "4-5"}
    assert (
        "were dropped after step 'cr' planned it"
        in {e.target: e.reason for e in plans["zx"].excluded}["1-2"]
    )
    assert sorted(run.couplings()) == sorted(
        [*plans["cr"].selected_targets, *plans["cr_after"].selected_targets,
         *plans["zx"].selected_targets]
    )  # fmt: skip
    # The filter read the step of the segment before its own.
    decided = run.result.outcomes[1].filter_results["filter_by_status"]
    assert decided.counts == {"input": 6, "eligible": 5, "excluded": 1, "pending": 0}
    assert [(e.target, e.reason) for e in decided.excluded] == [("2", "freq:Drops@2 failed")]
    assert run.notes["segment-2"][NOTE_FILTER_RESULTS] == {
        "filter_by_status": decided.model_dump(mode="json")
    }
    assert NOTE_FILTER_RESULTS not in run.notes["segment-1"]
    # Each segment's execution notes the plan each of its steps ran with.
    assert [set(note[TARGET_PLAN_NOTE_KEY]) for note in run.notes.values()] == [
        {"freq"},
        {"cr"},
        {"cr_after", "zx"},
    ]
    noted = run.notes["segment-3"][TARGET_PLAN_NOTE_KEY]["cr_after"]
    assert sorted(noted["selected_targets"]) == ["0-1", "3-4", "4-5"]
    assert {"target": "1-2", "reason": "qubits ['2'] are not candidate qubits"} in noted["excluded"]


@pytest.mark.parametrize("policy", ["wavefront", "serial", "mux_first", "round", "lab-order"])
def test_couplings_planned_on_a_filter_s_survivors_are_the_same_under_every_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, policy: str
) -> None:
    monkeypatch.setitem(registry._registered_policies, "lab-order", LastTargetFirst)
    named = {"scheduling_policy": policy}
    spec = parse(
        {**FREQ_STEP, **named}, FILTER, cr_step("cr", target_planner="qubex-cr", **named),
        one_qubit("after", "Slow", **named),
    )  # fmt: skip

    run = run_filtered(tmp_path, spec, dropped={"2"})

    assert [outcome.step_ids for outcome in run.result.outcomes] == [
        ("freq", "filter_by_status"),
        ("cr", "after"),
    ]
    assert run.result.outcomes[0].filter_results["filter_by_status"].counts["eligible"] == 5
    assert sorted(run.couplings()) == ["0-1", "3-4", "4-5"]
    # Each Execution says which policy ordered it.
    assert [note[NOTE_RUNTIME_KEY]["scheduling_policy"] for note in run.notes.values()] == [
        policy,
        policy,
    ]
    last = run.result.outcomes[-1].summary
    assert last is not None and last.ok
    if policy == "serial":
        assert last.runtime_note()["peak_concurrency"] == 1


class CountingPlanner:
    """Selects every candidate it is given, and counts how often it is asked."""

    name = "counting"
    supported_kinds = frozenset({"one_qubit", "two_qubit"})

    def __init__(self) -> None:
        self.asked: list[str] = []

    def plan(self, request: TargetPlanRequest) -> TargetPlan:
        self.asked.append(request.operation_kind)
        qids = sorted(request.candidate_qids)
        # Strict rounds, last qubit first: what a policy boundary must keep as planned.
        groups = tuple((qid,) for qid in reversed(qids))
        return TargetPlan(tuple(reversed(qids)), ordering_groups=groups)


def test_a_policy_boundary_keeps_the_targets_already_planned_less_what_a_filter_dropped(
    tmp_path: Path,
) -> None:
    """No planner and no ``replan`` is asked, and the later step has no op on qubit 2."""
    planner = CountingPlanner()
    spec = parse(
        {**FREQ_STEP, "scheduling_policy": "round"},
        FILTER,
        one_qubit("after", "Slow", target_planner="counting"),
        one_qubit("last", "Slow", target_planner="counting", scheduling_policy="serial"),
    )

    run = run_filtered(
        tmp_path, spec, {"2"}, targets={"last": QUBITS}, planners={"counting": planner}
    )

    assert [note[NOTE_RUNTIME_KEY]["scheduling_policy"] for note in run.notes.values()] == [
        "round",
        "wavefront",
        "serial",
    ]
    # Once for each step, before the run.
    assert planner.asked == ["one_qubit", "one_qubit"]
    assert run.replanned_on == []
    for key, outcome in zip(("after", "last"), run.result.outcomes[1:], strict=True):
        assert outcome.summary is not None and outcome.summary.ok
        plan = run.result.target_plans[key]
        assert plan.selected_targets == ("5", "4", "3", "1", "0")
        assert plan.ordering_groups == (("5",), ("4",), ("3",), ("1",), ("0",))
        assert [op.site for op in outcome.summary.op_results] == ["5", "4", "3", "1", "0"]
        assert outcome.excluded_ops == {}
        reasons = {e.target: e.reason for e in plan.excluded}
        assert "candidate" in reasons["2"] or "dropped" in reasons["2"]


@pytest.mark.parametrize("before", [[], [FREQ_STEP]], ids=["first", "after-a-step"])
def test_a_policy_boundary_builds_no_planner_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before: list[dict[str, Any]]
) -> None:
    """A registered planner class is built as often as without the boundary, so one that
    fails when it is built again cannot stop a run whose step it already planned."""
    built: list[str] = []
    planned: list[tuple[str, ...]] = []
    allowed: int | None = None

    class CountCR:
        name = "count-cr"
        supported_kinds = frozenset({"two_qubit"})

        def __init__(self) -> None:
            if allowed is not None and len(built) >= allowed:
                raise RuntimeError("built again")
            built.append(self.name)

        def plan(self, request: TargetPlanRequest) -> TargetPlan:
            planned.append(("0-1", "2-3"))
            return TargetPlan(planned[-1])

    monkeypatch.setitem(registry._registered_planners, "count-cr", CountCR)

    def run(policy: str) -> tuple[FilteredRun, int, int]:
        built.clear()
        planned.clear()
        spec = parse(
            *before,
            cr_step("cr", target_planner="count-cr"),
            one_qubit("after", "Slow", scheduling_policy=policy),
        )
        return run_filtered(tmp_path, spec, set()), len(built), len(planned)

    without, allowed, asked = run("wavefront")
    past_boundary, *counts = run("serial")

    assert counts == [allowed, asked]
    assert len(past_boundary.result.outcomes) == len(without.result.outcomes) + 1
    assert sorted(past_boundary.couplings()) == ["0-1", "2-3"]
    last = past_boundary.result.outcomes[-1].summary
    assert last is not None and last.ok


def test_a_policy_boundary_keeps_the_sessions_and_workers_of_the_run(tmp_path: Path) -> None:
    spec = parse(
        timed("rounds", 1, scheduling_policy="round"),
        timed("by_mux", 2, scheduling_policy="mux_first"),
        timed("default", 3),
    )
    targets = {"rounds": QUBITS, "by_mux": QUBITS, "default": QUBITS}

    run = run_filtered(tmp_path, spec, set(), targets=targets)

    assert [outcome.step_ids for outcome in run.result.outcomes] == [
        ("rounds",), ("by_mux",), ("default",),
    ]  # fmt: skip
    summaries = [outcome.summary for outcome in run.result.outcomes]
    assert all(summary is not None and summary.ok for summary in summaries)
    assert [s.runtime_note()["sessions_recreated"] for s in summaries if s is not None] == [0] * 3
    assert run.replanned_on == []


@pytest.mark.parametrize("policy", [None, "serial"])
def test_a_failed_input_holds_back_its_readers_past_a_policy_boundary(
    tmp_path: Path, policy: str | None
) -> None:
    """As in one segment: the second segment starts with the inputs the first did not write,
    and reads those it did."""
    spec = parse(
        {"type": "OneQubit", "step_id": "freq", "tasks": [{"name": "Drops"}]},
        one_qubit("amp", "CheckAmplitude", scheduling_policy=policy),
    )

    run = run_filtered(tmp_path, spec, {"2"}, targets={"amp": QUBITS})

    assert len(run.result.outcomes) == (1 if policy is None else 2)
    last = run.result.outcomes[-1].summary
    assert last is not None
    amp = {op.site: op.status for op in last.op_results if op.op_id.startswith("amp:")}
    assert amp == {qid: "skipped" if qid == "2" else "succeeded" for qid in QUBITS}


def test_after_a_filter_that_drops_every_qubit_nothing_more_is_measured(tmp_path: Path) -> None:
    spec = parse(
        FREQ_STEP,
        cr_step("cr", target_planner="qubex-cr"),
        FILTER,
        one_qubit("after", "Slow"),
        cr_step("cr_after", target_planner="qubex-cr"),
        cr_step("zx", targets_from="cr"),
    )

    run = run_filtered(tmp_path, spec, dropped=set(QUBITS))

    plans = run.result.target_plans
    assert set(plans["cr"].selected_targets) == {"0-1", "1-2", "2-3", "3-4", "4-5"}
    for key in ("cr_after", "zx"):
        assert plans[key].selected_targets == (), key
        assert plans[key].excluded, key
    measured = {event[2] for event in run.backend.events if event[0] == "start"}
    # Only the couplings planned before the filter ran; nothing after it.
    assert measured == set(plans["cr"].selected_targets)
    _, filtered, last = run.result.outcomes
    assert set(filtered.excluded_ops) == {f"after:Slow@{qid}" for qid in QUBITS}
    assert filtered.summary is not None and filtered.summary.ok
    assert last.summary is not None and last.summary.ok and last.summary.op_results == ()


@pytest.mark.parametrize("policy", ["wavefront", "round"])
def test_manual_rounds_after_a_filter_leave_out_what_it_excluded(
    tmp_path: Path, policy: str
) -> None:
    """In the filter's segment, or in the next one when the steps' policies differ."""
    late = cr_step("late", rounds=[[["0", "1"]], [["2", "3"]], [["4", "5"]]])

    run = run_filtered(
        tmp_path,
        parse({**FREQ_STEP, "scheduling_policy": policy}, FILTER, late),
        dropped={"2"},
        targets={"late": ["0-1", "2-3", "4-5"]},
    )

    assert run.couplings() == ["0-1", "4-5"]
    excluded = [set(outcome.excluded_ops) for outcome in run.result.outcomes]
    # A segment of its own has no op at all on the qubit the filter dropped.
    assert excluded == ([{"late:late@2-3"}] if policy == "wavefront" else [set(), set()])


def test_manual_rounds_in_a_later_segment_name_only_the_qubits_left(tmp_path: Path) -> None:
    early = timed("early", 1, rounds=[["0", "2"], ["4"]])
    configure = {"type": "ConfigureAll"}
    targets = {"early": ["0", "2", "4"], "late": ["0-1", "4-5"]}
    kept = cr_step("late", rounds=[[["0", "1"]], [["4", "5"]]])

    # ``early`` ran on qubit 2 before the filter dropped it: it is not checked again.
    run = run_filtered(tmp_path, parse(early, FREQ_STEP, FILTER, configure, kept), {"2"}, targets)
    assert run.couplings() == ["0-1", "4-5"]

    dropped = cr_step("late", rounds=[[["0", "1"]], [["2", "3"]]])
    targets["late"] = ["0-1", "2-3"]
    with pytest.raises(ValueError, match=r"step 'late': its manual rounds run qubits \['2'\]"):
        run_filtered(tmp_path, parse(early, FREQ_STEP, FILTER, configure, dropped), {"2"}, targets)


@pytest.mark.parametrize("on_failure", ["stop", "continue"])
def test_a_planned_two_qubit_step_never_runs_on_an_input_the_step_before_it_failed_to_write(
    tmp_path: Path, on_failure: str
) -> None:
    """Without a filter, a step split off to be planned last is held back as in one plan."""
    freq = {"name": "Drops", "on_failure": on_failure}
    cr = {"type": "TwoQubit", "step_id": "cr", "target_planner": "qubex-cr"}
    spec = parse(
        {"type": "OneQubit", "step_id": "freq", "tasks": [freq]},
        {**cr, "tasks": [{"name": "CheckCR"}]},
    )

    run = run_filtered(tmp_path, spec, dropped={"2"})

    _, outcome = run.result.outcomes
    assert outcome.summary is not None and outcome.excluded_ops == {}
    skipped = {op.site for op in outcome.summary.op_results if op.status == "skipped"}
    assert skipped == ({"1-2", "2-3"} if on_failure == "stop" else set())
    assert set(outcome.summary.failed_ops) >= {f"cr:CheckCR@{site}" for site in skipped}


@pytest.mark.parametrize(
    ("between", "skipped"),
    [(None, {"2"}), ("planning", {"2"}), ("hardware_mode", set[str]())],
)
def test_segments_skip_what_reads_an_input_an_earlier_segment_failed_to_write(
    tmp_path: Path, between: str | None, skipped: set[str]
) -> None:
    Drops.QUBITS = {"2"}
    running, backend = six_qubit_session(tmp_path)
    unrelated = {"name": "Timed", "update_calibration_parameters": False}
    spec = parse(
        {"type": "OneQubit", "step_id": "freq", "tasks": [{"name": "Drops"}]},
        {"type": "ConfigureAll", "step_id": "barrier_1"},
        {"type": "OneQubit", "step_id": "unrelated", "tasks": [unrelated]},
        {"type": "ConfigureAll", "step_id": "barrier_2"},
        one_qubit("amp", "CheckAmplitude"),
    )
    lowered = lower(spec, {"freq": QUBITS, "unrelated": ["0"], "amp": QUBITS}, backend)
    segments = [
        replace(segment, reason=between) if isinstance(segment, BarrierSegment) else segment
        for segment in lowered
        if between is not None or isinstance(segment, CalibrationSegment)
    ]

    result = run_segments(
        segments, running, execution_factory=records, barrier_runner=lambda _segment: None
    )

    assert len(result.outcomes) == (3 if between is None else 5)
    last = result.outcomes[-1].summary
    assert last is not None
    assert {op.site for op in last.op_results if op.status == "skipped"} == skipped
    assert {op.site for op in last.op_results if op.status == "succeeded"} == {*QUBITS} - skipped


@pytest.mark.parametrize(
    ("barrier", "reason", "skipped"),
    [
        ("GenerateCRSchedule", "planning", {"1-2", "2-3"}),
        ("ConfigureAll", "hardware_mode", set[str]()),
    ],
)
def test_only_a_hardware_mode_barrier_lets_the_readers_of_a_failed_input_run(
    tmp_path: Path, barrier: str, reason: str, skipped: set[str]
) -> None:
    spec = parse(
        {"type": "OneQubit", "step_id": "freq", "tasks": [{"name": "Drops"}]},
        {"type": barrier},
        {"type": "TwoQubit", "step_id": "cr", "tasks": [{"name": "CheckCR"}]},
    )
    couplings = ["0-1", "1-2", "2-3", "4-5"]

    run = run_filtered(tmp_path, spec, dropped={"2"}, targets={"cr": couplings})

    _, between, last = run.result.outcomes
    assert between.barrier_reason == reason and last.summary is not None
    status = {op.site: op.status for op in last.summary.op_results}
    assert {site for site, ended in status.items() if ended == "skipped"} == skipped
    assert status["0-1"] == status["4-5"] == "succeeded"


@pytest.mark.parametrize("between", [[], [{"type": "GenerateCRSchedule"}]], ids=["one", "two"])
def test_what_the_store_refused_holds_back_its_readers_in_any_segment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, between: list[dict[str, Any]]
) -> None:
    """Whatever ``on_failure`` says: the store still holds the value from before."""
    running, _ = six_qubit_session(tmp_path)
    commit_many = running.store.commit_many

    def refuse(values: Mapping[Any, Any], **kwargs: Any) -> Any:
        if values.get(("2", FREQ)) == 5.25:
            raise ValueError("refused")
        return commit_many(values, **kwargs)

    monkeypatch.setattr(running.store, "commit_many", refuse)
    freq = {"name": "CheckFreq", "run": {"detuning": 0.25}, "on_failure": "continue"}
    spec = parse(
        {"type": "OneQubit", "step_id": "freq", "execution_mode": "auto", "tasks": [freq]},
        *between,
        {"type": "TwoQubit", "step_id": "cr", "tasks": [{"name": "CheckCR"}]},
    )

    result = run_spec(
        spec,
        running,
        planning=line_planning(),
        execution_factory=records,
        step_targets={"freq": QUBITS, "cr": ["0-1", "1-2", "2-3", "4-5"]},
        barrier_runner=lambda _segment: None,
    )

    assert len(result.outcomes) == (3 if between else 1)
    summaries = [o.summary for o in result.outcomes if o.summary is not None]
    assert all(summary.finished for summary in summaries)
    ended = {op.site: op for summary in summaries for op in summary.op_results}
    assert ended["2"].status == "ambiguous" and ended["2"].unstored
    assert {site: op.status for site, op in ended.items() if "-" in site} == {
        "0-1": "succeeded",
        "1-2": "skipped",
        "2-3": "skipped",
        "4-5": "succeeded",
    }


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
    one = {"type": "OneQubit", "step_id": "freq", "execution_mode": "auto", "tasks": [freq]}
    spec = parse(one, cr)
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
        cr_step("cr", target_planner="qubex-cr"),
        one_qubit("freq", "CheckFreq"),
        {"type": "ConfigureAll"},
        cr_step("late"),
    )
    state = calibration_state_from_store(store, project_id=PROJECT, chip_id=CHIP, targets=QUBITS)
    stale_graph = spec.logical_graph()

    def mutate_replan(planning: PlanningContext) -> PlanningContext:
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
        {"type": "ConfigureAll"},
        cr_step("late"),
    )
    state = calibration_state_from_store(store, project_id=PROJECT, chip_id=CHIP, targets=QUBITS)

    def rename_replan(planning: PlanningContext) -> PlanningContext:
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
        {"type": "ConfigureAll"},
        cr_step("late"),
    )
    state = calibration_state_from_store(store, project_id=PROJECT, chip_id=CHIP, targets=QUBITS)

    def duplicate_replan(planning: PlanningContext) -> PlanningContext:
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


@pytest.mark.parametrize("boundary", ["calibration", "barrier"])
@pytest.mark.parametrize("open_part", ["op", "filter"])
def test_no_segment_runs_after_one_that_did_not_finish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, boundary: str, open_part: str
) -> None:
    """Whether an op never ran or only a filter never decided, whatever comes next."""
    running, backend = six_qubit_session(tmp_path)
    spec = parse(
        timed("s1", 1),
        {"type": "FilterByStatus", "step": "s1"},
        {"type": "ConfigureAll"},
        timed("s2", 2),
    )
    first, barrier, second = lower(spec, {"s1": QUBITS, "s2": QUBITS}, backend)
    if open_part == "op":
        running.quarantined.add("drive:0")
    else:
        run = running.run

        def undecided(*args: Any, **kwargs: Any) -> Any:
            summary = run(*args, **kwargs)
            decided = {
                key: record.model_copy(update={"pending_qids": ["0"]})
                for key, record in summary.filter_results.items()
            }
            return replace(summary, filter_results=decided)

        monkeypatch.setattr(running, "run", undecided)
    executions, completed = Executions(), []
    after = [second] if boundary == "calibration" else [barrier, second]

    with pytest.raises(RuntimeError, match="segment-1 did not finish") as stopped:
        run_segments(
            [first, *after],
            running,
            execution_factory=executions,
            barrier_runner=Barriers(six_qubits(), backend),
            on_segment_complete=lambda _segment, outcome: completed.append(outcome.segment_id),
        )

    refused = "'s2'" if boundary == "calibration" else "'configure_all'"
    assert f"so step {refused} cannot run" in str(stopped.value)
    assert "filter 'filter_by_status' left qubits ['0'] undecided" in str(stopped.value)
    assert ("1 unfinished: s1:s1@0" in str(stopped.value)) is (open_part == "op")
    # What the first segment did was completed and reported; nothing ran after it.
    assert executions.log == [("segment-1", "opened"), ("segment-1", "completed")]
    assert completed == ["segment-1"]
    assert not [e for e in backend.events if e[0] == "barrier" or e[:2] == ("start", 2)]


@pytest.mark.parametrize("continue_on_failure", [False, True])
def test_ops_that_only_failed_do_not_stop_the_segments_after_them(
    tmp_path: Path, continue_on_failure: bool
) -> None:
    running, backend = six_qubit_session(tmp_path)
    failing = one_qubit("s1", "Rejecting", continue_on_failure=continue_on_failure)
    segments = lower(
        parse(failing, {"type": "ConfigureAll"}, timed("s2", 2)),
        {"s1": QUBITS, "s2": QUBITS},
        backend,
    )

    result = run_segments(
        segments,
        running,
        execution_factory=records,
        barrier_runner=Barriers(six_qubits(), backend),
    )

    first, _, last = result.outcomes
    assert first.summary is not None and last.summary is not None
    assert first.summary.finished and len(first.summary.failed_ops) == 6
    assert last.summary.ok and result.failed_segments == ("segment-1",)


def test_the_last_segment_returns_what_it_left_open(tmp_path: Path) -> None:
    running, backend = six_qubit_session(tmp_path)
    running.quarantined.add("drive:0")
    spec = parse(timed("s1", 1), {"type": "ConfigureAll"}, timed("s2", 2))
    segments = lower(spec, {"s1": ["1", "2"], "s2": ["0", "1"]}, backend)

    result = run_segments(
        segments,
        running,
        execution_factory=records,
        barrier_runner=Barriers(six_qubits(), backend),
    )

    last = result.outcomes[-1].summary
    assert last is not None and not last.finished and last.unfinished_ops == ("s2:s2@0",)
    assert result.failed_segments == ("segment-2",)
