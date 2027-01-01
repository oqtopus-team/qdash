"""Filters and ``Barrier`` steps on a running session, batch by batch.

The newest batch always ends first and the run only goes on once it did, so the qubit
started last runs ahead of the others as far as the plan lets it: the order of the
measurements shows what waited for what, with no clock involved.
"""

from __future__ import annotations

from concurrent.futures import Executor, Future
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from typing_extensions import override

from qdash.datamodel.step_record import NOTE_FILTER_RESULTS
from qdash.repository.calibration_state import CalibrationTarget, CalibrationWriteOptions
from qdash.workflow.core import HardwareProfile
from qdash.workflow.execution import run_spec, worker_pool
from qdash.workflow.execution.segment_runner import NOTE_RUNTIME_KEY

from ..core.fakes import FREQ, CheckFreq
from ..core.helpers import line_device
from .test_segment_runner import FREQ_STEP, Drops, Executions, line_planning, parse
from .test_session import (
    CHIP,
    PROJECT,
    TASKS,
    USER,
    DeviceLost,
    Recording,
    calibration,
    session,
    stored,
)

if TYPE_CHECKING:
    from collections.abc import Collection
    from pathlib import Path

    from qdash.plugin_sdk import BaseBackend, RunResult
    from qdash.repository.calibration_state import InMemoryCalibrationStateStore
    from qdash.workflow.execution import SegmentOutcome, SpecRunResult

QUBITS = ["0", "1", "2", "3"]
BARRIER = {"type": "Barrier"}
PASSED = {"type": "FilterByStatus", "step": "freq"}
ABOVE_5 = {
    "type": "FilterByMetric",
    "step": "freq",
    "call_id": "Drops",
    "metric": FREQ,
    "threshold": 5.0,
}


class NewestFirst(Executor):
    """Ends one job each time the run waits for one: the newest."""

    def __init__(self) -> None:
        self._jobs: list[tuple[Future[Any], Any]] = []

    @override
    def submit(self, fn: Any, /, *args: Any, **kwargs: Any) -> Future[Any]:
        future: Future[Any] = Future()
        self._jobs.append((future, lambda: fn(*args, **kwargs)))
        return future

    def wait(self, futures: Collection[Future[Any]], **_kwargs: Any) -> tuple[set[Any], set[Any]]:
        future, work = self._jobs.pop()
        try:
            future.set_result(work())
        except BaseException as err:
            future.set_exception(err)
        return {future}, set(futures) - {future}


class Measure(CheckFreq):
    """Measures each qubit in a batch of its own and publishes nothing another step reads."""

    name = "Measure"


class Loses(Measure):
    """Loses the device while it measures one of ``QUBITS``, or is stopped by ``ERROR``."""

    name = "Loses"
    QUBITS: ClassVar[set[str]] = set()
    ERROR: ClassVar[type[BaseException]] = DeviceLost

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        if qid in self.QUBITS:
            raise self.ERROR("stopped mid-sequence")
        return super().run(backend, qid)


TASKS.update({"Measure": Measure, "Loses": Loses})


class Lab:
    """Runs specs on four independent qubits; ``freq`` fails on ``dropped``."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.store: InMemoryCalibrationStateStore = calibration(
            coupling=True, q0=5.0, q1=5.1, q2=5.2, q3=5.3
        )
        self.backend = Recording()
        self.executions = Executions()
        executor = NewestFirst()
        monkeypatch.setattr(worker_pool, "wait", executor.wait)
        self.session, self.history = session(
            self.store,
            tmp_path,
            backend=self.backend,
            device=line_device(4, mux_size=1),
            profile=HardwareProfile("fake", max_batch_size=1),
            session_reuse="safe",
            max_workers=4,
            executor=executor,
        )
        Drops.QUBITS, Loses.QUBITS, Loses.ERROR = set(), set(), DeviceLost

    def run(
        self, *steps: dict[str, Any], dropped: Collection[str] = (), **targets: list[str]
    ) -> SpecRunResult:
        Drops.QUBITS = set(dropped)
        spec = parse(*steps)
        by_step = {step["step_id"]: QUBITS for step in steps if "step_id" in step}
        return run_spec(
            spec,
            self.session,
            planning=line_planning(candidate_qids=frozenset(QUBITS)),
            execution_factory=self.executions,
            step_targets={**by_step, **targets},
            barrier_runner=lambda segment: self.backend.events.append(("box", segment.node.key)),
        )

    def store_frequency(self, qid: str, value: float) -> None:
        target = CalibrationTarget(PROJECT, CHIP, qid, "qubit")
        options = CalibrationWriteOptions(username=USER, source="workflow")
        self.store.apply_parameters(target, {FREQ: {"value": value, "unit": ""}}, options)

    def measured(self) -> list[str]:
        """``task@target`` of every measurement, in the order they were made."""
        names = {"Drops": "a", "Loses": "a", "Measure": "b", "TimedCR": "cr"}
        return [f"{names[e[1]]}@{e[2]}" for e in self.backend.events if e[0] == "run"]

    def sessions(self) -> int:
        return sum(1 for event in self.backend.events if event[0] == "connect")


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Lab:
    return Lab(tmp_path, monkeypatch)


def after(step_id: str = "after") -> dict[str, Any]:
    call = {"name": "Measure", "update_calibration_parameters": False}
    return {"type": "OneQubit", "step_id": step_id, "tasks": [call]}


def pair(step_id: str = "cr", **fields: Any) -> dict[str, Any]:
    return {"type": "TwoQubit", "step_id": step_id, "tasks": [{"name": "TimedCR"}], **fields}


def only(result: SpecRunResult) -> SegmentOutcome:
    [outcome] = result.outcomes
    return outcome


INCREMENTAL = ["a@3", "b@3", "a@2", "a@1", "b@1", "a@0", "b@0"]
TOGETHER = ["a@3", "a@2", "a@1", "a@0", "b@3", "b@1", "b@0"]


@pytest.mark.parametrize(
    ("between", "order"),
    [
        ([ABOVE_5], INCREMENTAL),
        ([BARRIER, ABOVE_5], TOGETHER),
        ([ABOVE_5, BARRIER], TOGETHER),
        ([BARRIER, BARRIER, ABOVE_5, BARRIER], TOGETHER),
    ],
    ids=["filter", "barrier-filter", "filter-barrier", "barriers_everywhere"],
)
def test_only_a_barrier_makes_the_qubits_that_passed_wait(
    lab: Lab, between: list[dict[str, Any]], order: list[str]
) -> None:
    """Qubit 3 runs ahead and qubit 2 misses the threshold: whatever waits, the same qubits
    go on."""
    lab.store_frequency("2", 4.9)
    result = lab.run(FREQ_STEP, *between, after())

    assert result.ok and lab.measured() == order
    outcome = only(result)
    assert list(outcome.excluded_ops) == ["after:Measure@2"]
    [decided] = outcome.filter_results.values()
    assert decided.eligible_qids == ["0", "1", "3"]
    assert decided.counts == {"input": 4, "eligible": 3, "excluded": 1, "pending": 0}
    [excluded] = decided.excluded
    assert (excluded.target, excluded.reason) == ("2", f"metric {FREQ} = 4.9 < threshold 5.0")
    # Waiting is all a barrier does: the session it was set up with measures on.
    assert lab.sessions() <= 1 and ("disconnect",) not in lab.backend.events


@pytest.mark.parametrize(
    "steps",
    [
        [BARRIER, after()],
        [after(), BARRIER],
        [BARRIER, BARRIER, after(), BARRIER, BARRIER],
    ],
    ids=["leading", "trailing", "consecutive"],
)
def test_a_barrier_with_nothing_on_one_side_changes_nothing(
    lab: Lab, steps: list[dict[str, Any]]
) -> None:
    result = lab.run(*steps)

    assert result.ok and lab.measured() == ["b@3", "b@2", "b@1", "b@0"]
    assert lab.executions.log == [("segment-1", "opened"), ("segment-1", "completed")]
    assert lab.sessions() <= 1 and ("disconnect",) not in lab.backend.events


def test_a_spec_of_barriers_alone_completes_without_an_execution(lab: Lab) -> None:
    result = lab.run(BARRIER, BARRIER)

    assert result.ok and result.outcomes == ()
    assert lab.backend.events == [] and lab.executions.log == []


def test_an_excluded_op_is_no_failure_but_what_failed_still_is(lab: Lab) -> None:
    measured = lab.run(FREQ_STEP, PASSED, after(), dropped={"2"})

    summary = only(measured).summary
    assert summary is not None
    # Qubit 2's measurement failed; leaving it out of ``after`` adds no failure of its own.
    assert not summary.ok and set(summary.failed_ops) == {"freq:Drops@2"}
    assert set(summary.errors) == {"freq:Drops@2"}
    assert summary.status_counts == {"succeeded": 6, "failed": 1, "skipped": 1}
    note = lab.executions.notes["segment-1"]
    assert note[NOTE_RUNTIME_KEY]["excluded_ops"] == 1


@pytest.mark.parametrize(
    "between",
    [[PASSED], [BARRIER, PASSED], [PASSED, BARRIER]],
    ids=["filter", "barrier-filter", "filter-barrier"],
)
def test_what_reads_a_failed_result_is_excluded_wherever_the_barrier_stands(
    lab: Lab, between: list[dict[str, Any]]
) -> None:
    publishes = {"type": "OneQubit", "step_id": "freq", "tasks": [{"name": "Drops"}]}
    amplitude = {"type": "OneQubit", "step_id": "amp", "tasks": [{"name": "CheckAmplitude"}]}

    summary = only(lab.run(publishes, *between, amplitude, dropped={"2"})).summary

    assert summary is not None
    assert set(summary.excluded_ops) == {"amp:CheckAmplitude@2"}
    assert set(summary.failed_ops) == set(summary.errors) == {"freq:Drops@2"}
    assert lab.executions.notes["segment-1"][NOTE_RUNTIME_KEY]["excluded_ops"] == 1


def test_a_metric_filter_reads_what_was_measured_not_what_is_stored(lab: Lab) -> None:
    """Stored frequencies of 5.0 to 5.3 all pass; a run that publishes nothing measures them
    0.2 lower."""
    call = {"name": "CheckFreq", "run": {"detuning": -0.2}, "update_calibration_parameters": False}
    metric = {
        "type": "FilterByMetric",
        "step": "low",
        "call_id": "CheckFreq",
        "metric": FREQ,
        "threshold": 4.95,
    }

    result = lab.run({"type": "OneQubit", "step_id": "low", "tasks": [call]}, metric, after())

    [decided] = only(result).filter_results.values()
    assert decided.eligible_qids == ["2", "3"]
    assert {e.target: e.reason for e in decided.excluded} == {
        "0": f"metric {FREQ} = 4.8 < threshold 4.95",
        "1": f"metric {FREQ} = 4.9 < threshold 4.95",
    }
    assert [stored(lab.store, qid)[FREQ]["value"] for qid in QUBITS] == [5.0, 5.1, 5.2, 5.3]


def test_what_passed_measures_on_from_the_value_just_published(lab: Lab) -> None:
    call = {"name": "CheckFreq", "run": {"detuning": 0.5}}
    lab.run(
        {"type": "OneQubit", "step_id": "up", "tasks": [call]},
        {"type": "FilterByStatus", "step": "up"},
        after(),
    )

    for qid, value in zip(QUBITS, (5.5, 5.6, 5.7, 5.8), strict=True):
        assert lab.history.final("Measure", qid).input_parameters[FREQ].value == value


def test_a_known_pair_waits_for_its_own_two_qubits_only(lab: Lab) -> None:
    lab.store_frequency("1", 4.9)
    result = lab.run(FREQ_STEP, ABOVE_5, pair(), cr=["0-1", "2-3"])

    # 2-3 measures before qubits 0 and 1 end; one endpoint left out leaves the pair out.
    assert lab.measured() == ["a@3", "a@2", "cr@2-3", "a@1", "a@0"]
    outcome = only(result)
    assert {op: d.reason for op, d in outcome.excluded_ops.items()} == {
        "cr:TimedCR@0-1": f"metric {FREQ} = 4.9 < threshold 5.0"
    }


def test_a_filter_with_nothing_left_to_run_still_decides_and_records(lab: Lab) -> None:
    """A filter between two hardware steps reads the segment before them."""
    box = {"type": "ConfigureAll"}
    result = lab.run(
        FREQ_STEP, box, PASSED, {**box, "step_id": "again"}, after(), dropped={"0", "2"}
    )

    first, _, decided, _, last = result.outcomes
    assert first.filter_results == {}
    assert decided.summary is not None and decided.summary.op_results == ()
    assert decided.summary.ok
    [record] = decided.filter_results.values()
    assert record.eligible_qids == ["1", "3"]
    assert lab.executions.notes["segment-2"][NOTE_FILTER_RESULTS] == {
        "filter_by_status": record.model_dump(mode="json")
    }
    assert last.summary is not None and last.summary.ok


def test_a_measurement_that_lost_the_device_never_passes(lab: Lab) -> None:
    Loses.QUBITS = {"3"}
    lost = {"type": "OneQubit", "step_id": "freq", "tasks": [{"name": "Loses"}]}

    outcome = only(lab.run(lost, PASSED, after()))

    assert outcome.summary is not None
    assert outcome.summary.status_counts["ambiguous"] == 1
    [decided] = outcome.filter_results.values()
    assert "3" not in decided.eligible_qids
    assert "after:Measure@3" in outcome.excluded_ops
    assert "b@3" not in lab.measured()
    assert lab.session.quarantined


def test_a_run_stopped_before_its_filter_decided_records_no_decision(lab: Lab) -> None:
    Loses.QUBITS, Loses.ERROR = {"1"}, KeyboardInterrupt
    stopped = {"type": "OneQubit", "step_id": "freq", "tasks": [{"name": "Loses"}]}

    with pytest.raises(KeyboardInterrupt):
        lab.run(stopped, PASSED, after())

    # Qubits 3 and 2 went on by themselves before the stop; nothing started after it.
    assert lab.measured() == ["a@3", "b@3", "a@2", "b@2"]
    assert lab.executions.log[-1] == ("segment-1", "failed")
    assert NOTE_FILTER_RESULTS not in lab.executions.notes["segment-1"]


def test_the_hardware_steps_around_a_filter_still_set_a_session_up(lab: Lab) -> None:
    lab.run(FREQ_STEP, PASSED, BARRIER, {"type": "ConfigureAll"}, after())

    events = [e[0] for e in lab.backend.events]
    box = events.index("box")
    assert "disconnect" not in events[:box]
    assert events[box:].count("disconnect") == 1 and events[box:].count("connect") == 1
