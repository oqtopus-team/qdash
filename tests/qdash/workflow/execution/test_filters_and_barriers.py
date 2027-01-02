"""Filters and ``Barrier`` steps on a running session, batch by batch.

The newest batch always ends first and the run only goes on once it did, so the qubit
started last runs ahead of the others as far as the plan lets it: the order of the
measurements shows what waited for what, with no clock involved.
"""

from __future__ import annotations

from concurrent.futures import Executor, Future
from dataclasses import replace
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from typing_extensions import override

from qdash.datamodel.step_record import NOTE_FILTER_RESULTS
from qdash.repository.calibration_state import CalibrationTarget, CalibrationWriteOptions
from qdash.workflow.core import HardwareProfile, PlanBuilder
from qdash.workflow.execution import run_spec, worker_pool
from qdash.workflow.execution.segment_runner import NOTE_RUNTIME_KEY, _prior_outcomes

from ..core.fakes import FREQ, CheckFreq, Echo, RefineFreq, store_unreadable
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
    from qdash.workflow.planning.graph import PlanningContext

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


TASKS.update({"Measure": Measure, "Loses": Loses, "RefineFreq": RefineFreq, "Echo": Echo})


class Lab:
    """Runs specs on four independent qubits; ``freq`` fails on ``dropped``."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.store: InMemoryCalibrationStateStore = calibration(
            coupling=True, q0=5.0, q1=5.1, q2=5.2, q3=5.3
        )
        self.backend = Recording()
        self.executions = Executions()
        self.replanned_on: list[frozenset[str] | None] = []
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
        RefineFreq.QUBITS, Echo.FAILS = set(), set()
        RefineFreq.MEANWHILE = self.spoil_amplitude

    def run(
        self, *steps: dict[str, Any], dropped: Collection[str] = (), **targets: list[str]
    ) -> SpecRunResult:
        """Run ``steps``, its one-qubit ones in the wavefront unless they say otherwise: in the
        rounds they run in by default, each qubit waits for the others of its round."""
        Drops.QUBITS = set(dropped)
        spec = parse(
            *({"execution_mode": "auto", **s} if s["type"] == "OneQubit" else s for s in steps)
        )
        by_step = {step["step_id"]: QUBITS for step in steps if "step_id" in step}
        return run_spec(
            spec,
            self.session,
            planning=line_planning(candidate_qids=frozenset(QUBITS)),
            replan=self.replan,
            execution_factory=self.executions,
            step_targets={**by_step, **targets},
            barrier_runner=lambda segment: self.backend.events.append(("box", segment.node.key)),
        )

    def replan(self, planning: PlanningContext) -> PlanningContext:
        self.replanned_on.append(planning.candidate_qids)
        return planning

    def store_frequency(self, qid: str, value: float) -> None:
        target = CalibrationTarget(PROJECT, CHIP, qid, "qubit")
        options = CalibrationWriteOptions(username=USER, source="workflow")
        self.store.apply_parameters(target, {FREQ: {"value": value, "unit": ""}}, options)

    def spoil_amplitude(self, qid: str) -> None:
        store_unreadable(self.store, CalibrationTarget(PROJECT, CHIP, qid, "qubit"), "amplitude")

    def invalidate_frequency(self, qid: str) -> None:
        self.session.store.invalidate((qid, FREQ), by="operator")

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


def calls(step_id: str, *names: str) -> dict[str, Any]:
    return {"type": "OneQubit", "step_id": step_id, "tasks": [{"name": name} for name in names]}


REFINED = [calls("pulse", "CheckAmplitude"), calls("refine", "RefineFreq"), calls("echo", "Echo")]
"""``echo`` needs the pulse, which an unreadable one may replace during ``refine``."""
ECHOED = {"type": "FilterByStatus", "step": "echo"}
HELD = (
    "input parameter invalidated: amplitude@{qid} (by unreadable database value), "
    "qubit_frequency@{qid} (by unreadable database value)"
)
"""The frequency goes with the amplitude it was refined with."""


def test_an_op_whose_input_was_invalidated_is_unfinished_and_says_so(lab: Lab) -> None:
    RefineFreq.QUBITS = {"1"}

    result = lab.run(*REFINED)

    summary = only(result).summary
    assert summary is not None
    assert summary.status_counts == {"succeeded": 11, "ready": 1}
    assert summary.failed_ops == () and summary.unfinished_ops == ("echo:Echo@1",)
    assert dict(summary.errors) == {"echo:Echo@1": HELD.format(qid="1")}
    assert not summary.ok and not result.ok and result.failed_segments == ("segment-1",)
    note = lab.executions.notes["segment-1"][NOTE_RUNTIME_KEY]
    assert note["unfinished_ops"] == ["echo:Echo@1"]


@pytest.mark.parametrize("publishes", [True, False])
@pytest.mark.parametrize("kind", ["FilterByStatus", "FilterByMetric"])
def test_a_measurement_whose_input_was_invalidated_meanwhile_passes_no_filter(
    lab: Lab, kind: str, publishes: bool
) -> None:
    RefineFreq.QUBITS = {"1"}
    RefineFreq.MEANWHILE = lab.invalidate_frequency
    call = {"name": "RefineFreq", "update_calibration_parameters": publishes}
    passed: dict[str, Any] = {"type": kind, "step": "refine"}
    if kind == "FilterByMetric":
        passed |= {"call_id": "RefineFreq", "metric": FREQ, "threshold": 1.0}

    result = lab.run({"type": "OneQubit", "step_id": "refine", "tasks": [call]}, passed, after())

    outcome = only(result)
    summary, [decided] = outcome.summary, outcome.filter_results.values()
    assert summary is not None and not summary.ok and not result.ok
    assert set(summary.failed_ops) == {"refine:RefineFreq@1"}
    assert decided.eligible_qids == ["0", "2", "3"] and decided.pending_qids == []
    assert [(e.target, e.reason) for e in decided.excluded] == [("1", "refine:RefineFreq@1 failed")]
    # The other qubits went on; qubit 1 was measured once.
    assert summary.status_counts == {"succeeded": 6, "failed": 1, "skipped": 1}
    assert (FREQ in stored(lab.store, "1")) is not publishes


def test_an_undecided_qubit_is_neither_kept_nor_excluded(lab: Lab) -> None:
    """Qubit 1 never echoes, as its pulse became unreadable; qubit 2 echoes and fails."""
    RefineFreq.QUBITS, Echo.FAILS = {"1"}, {"2"}

    outcome = only(lab.run(*REFINED, ECHOED, after()))

    summary, [decided] = outcome.summary, outcome.filter_results.values()
    assert summary is not None and not summary.ok
    assert decided.eligible_qids == ["0", "3"] and decided.pending_qids == ["1"]
    assert [entry.target for entry in decided.excluded] == ["2"]
    assert summary.undecided_filters == {"filter_by_status": ["1"]}
    assert set(outcome.excluded_ops) == {"after:Measure@2"}
    assert summary.unfinished_ops == ("echo:Echo@1", "after:Measure@1")
    assert summary.errors["after:Measure@1"].endswith("filter undecided: filter_by_status@1")


def test_a_filter_on_a_quarantined_qubit_stays_undecided(lab: Lab) -> None:
    lab.session.quarantined.add("drive:0")

    summary = only(lab.run(FREQ_STEP, PASSED, after())).summary

    assert summary is not None and not summary.ok and summary.failed_ops == ()
    assert summary.undecided_filters == {"filter_by_status": ["0"]}
    assert dict(summary.errors) == {
        "freq:Drops@0": "resource quarantined: drive:0",
        "after:Measure@0": ("resource quarantined: drive:0; filter undecided: filter_by_status@0"),
    }


def test_an_undecided_filter_alone_makes_a_run_not_ok(lab: Lab) -> None:
    """Whatever the ops did: here every one of them succeeded."""
    summary = only(lab.run(FREQ_STEP, PASSED)).summary
    assert summary is not None and summary.ok
    [decided] = summary.filter_results.values()
    undecided = decided.model_copy(update={"pending_qids": ["0"]})

    assert not replace(summary, filter_results={"filter_by_status": undecided}).ok


@pytest.mark.parametrize(
    ("between", "refused"),
    [
        ([], "'cr'"),
        ([{"type": "GenerateCRSchedule"}], "'generate_cr_schedule'"),
        ([{"type": "ConfigureAll"}], "'configure_all'"),
        # The last filter has nothing left undecided: what the first one left still counts.
        ([{"type": "FilterByStatus", "step": "pulse"}], "'cr'"),
    ],
    ids=["planned-step", "cr-schedule", "configure-all", "later-filter"],
)
def test_nothing_is_planned_on_candidates_a_filter_left_undecided(
    lab: Lab, between: list[dict[str, Any]], refused: str
) -> None:
    """Qubits 0 and 3 passed, 2 failed, 1 is undecided: the pairs to plan are unknown."""
    RefineFreq.QUBITS, Echo.FAILS = {"1"}, {"2"}

    with pytest.raises(RuntimeError, match="undecided") as stopped:
        lab.run(*REFINED, ECHOED, *between, pair(target_planner="qubex-cr"))

    assert f"segment-1 did not finish, so step {refused} cannot run" in str(stopped.value)
    assert "left qubits ['1'] undecided" in str(stopped.value)
    assert lab.replanned_on == []
    assert not {event[0] for event in lab.backend.events} & {"box", "start"}
    assert [key for key, event in lab.executions.log if event == "opened"] == ["segment-1"]


def test_a_decided_filter_still_lets_the_next_pairs_be_planned(lab: Lab) -> None:
    Echo.FAILS = {"2"}

    result = lab.run(*REFINED, ECHOED, pair(target_planner="qubex-cr"))

    assert lab.replanned_on == [frozenset({"0", "1", "3"})]
    assert "cr" in result.target_plans
    assert result.outcomes[-1].summary is not None and result.outcomes[-1].summary.ok


def test_an_unfinished_op_is_no_failure_to_a_filter_after_a_hardware_step(lab: Lab) -> None:
    """Qubit 3 never echoes and qubit 2 fails to, in a segment whose filter comes after the
    hardware step: the run stops before that step, not with qubit 3 excluded."""
    RefineFreq.QUBITS, Echo.FAILS = {"3"}, {"2"}
    setup = {"type": "ConfigureAll"}

    with pytest.raises(RuntimeError, match="segment-1 did not finish") as stopped:
        lab.run(*REFINED, setup, ECHOED, pair(target_planner="qubex-cr"))

    assert "1 unfinished: echo:Echo@3" in str(stopped.value)
    engine = lab.session.scheduler
    assert engine is not None
    assert [engine.status(f"echo:Echo@{qid}") for qid in ("2", "3")] == ["failed", "ready"]
    assert lab.replanned_on == []
    assert not {event[0] for event in lab.backend.events} & {"box", "start"}
    assert [key for key, event in lab.executions.log if event == "opened"] == ["segment-1"]
    assert NOTE_FILTER_RESULTS not in lab.executions.notes["segment-1"]


def test_ops_that_only_failed_let_the_hardware_step_and_its_filter_go_on(lab: Lab) -> None:
    Echo.FAILS = {"2"}

    result = lab.run(*REFINED, {"type": "ConfigureAll"}, ECHOED, after())

    assert ("box", "configure_all") in lab.backend.events
    [decided] = result.outcomes[-1].filter_results.values()
    assert decided.eligible_qids == ["0", "1", "3"] and decided.pending_qids == []


@pytest.mark.parametrize(
    ("status", "unmeasured", "handed"),
    [
        ("succeeded", False, "succeeded"),
        ("succeeded", True, "delegated"),
        ("failed", False, "failed"),
        ("skipped", False, "failed"),
        ("ambiguous", False, "failed"),
        ("pending", False, None),
        ("ready", False, None),
        ("running", False, None),
    ],
)
def test_only_an_op_that_ended_has_an_outcome_for_a_later_segment(
    lab: Lab, status: str, unmeasured: bool, handed: str | None
) -> None:
    first = only(lab.run(FREQ_STEP))
    assert first.summary is not None
    [ended] = [op for op in first.summary.op_results if op.site == "0"]
    summary = replace(
        first.summary, op_results=(replace(ended, status=status, unmeasured=unmeasured),)
    )
    builder = PlanBuilder("later")
    builder.add_filter(
        "passed", kind="status", source_step="freq", source_calls=("Drops",), targets=("0",)
    )

    found = _prior_outcomes(builder.build(()), [replace(first, summary=summary)], None)

    assert {op_id: outcome.status for op_id, outcome in found.items()} == (
        {} if handed is None else {"freq:Drops@0": handed}
    )
