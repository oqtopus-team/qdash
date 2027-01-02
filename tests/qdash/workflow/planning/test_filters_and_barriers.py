"""Filters, ``Barrier`` steps and planning boundaries, lowered from a spec into segments.

Filters and barriers stay inside a calibration segment: a filter gates each qubit's later ops,
a barrier orders everything around it. A segment ends only where the hardware is reconfigured
or a planner has to see who survived.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from qdash.datamodel.calibration_spec import CalibrationSpec
from qdash.plugin_sdk import TargetPlan, TopologyView
from qdash.workflow.core import BatchPolicy, HardwareProfile, OpOutcome, Scheduler, TaskCall
from qdash.workflow.planning import (
    BarrierPlanInput,
    FilterPlanInput,
    StepPlanInput,
    plan_from_steps,
)
from qdash.workflow.planning.graph import (
    BarrierSegment,
    CalibrationSegment,
    PlanningContext,
    lower_calibration_spec,
)

from ..core.fakes import FREQ, REGISTRY
from ..core.helpers import line_device

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from qdash.plugin_sdk import TargetPlanRequest
    from qdash.workflow.core import CalibrationPlan
    from qdash.workflow.planning.graph import ExecutionSegment

QUBITS = ("0", "1", "2", "3")
PAIRS = ("0-1", "2-3")
BARRIER: dict[str, Any] = {"type": "Barrier"}
CONFIGURE: dict[str, Any] = {"type": "ConfigureAll"}
SCHEDULE: dict[str, Any] = {"type": "GenerateCRSchedule"}
STATUS: dict[str, Any] = {"type": "FilterByStatus"}


def one_qubit(step_id: str, task: str) -> dict[str, Any]:
    """A step on the scheduling policy of the two-qubit steps, so they may share a segment."""
    fields = {"step_id": step_id, "execution_mode": "auto", "tasks": [{"name": task}]}
    return {"type": "OneQubit", **fields}


def freq(step_id: str = "freq") -> dict[str, Any]:
    return one_qubit(step_id, "CheckFreq")


def amp(step_id: str = "amp") -> dict[str, Any]:
    return one_qubit(step_id, "CheckAmplitude")


def metric(source: str = "freq") -> dict[str, Any]:
    return {
        "type": "FilterByMetric",
        "step": source,
        "call_id": "CheckFreq",
        "metric": FREQ,
        "threshold": 5.0,
    }


def cr(step_id: str = "cr", **fields: Any) -> dict[str, Any]:
    call = {"name": "CheckCR", "update_calibration_parameters": False}
    return {"type": "TwoQubit", "step_id": step_id, "tasks": [call], **fields}


class Picker:
    """A planner that selects the given pairs, whoever is a candidate: not ``identity``."""

    name = "picker"
    supported_kinds = frozenset({"one_qubit", "two_qubit"})

    def plan(self, request: TargetPlanRequest) -> TargetPlan:
        if request.operation_kind == "one_qubit":
            return TargetPlan(tuple(sorted(request.candidate_qids)))
        return TargetPlan(
            tuple(p for p in PAIRS if set(p.split("-")) <= set(request.candidate_qids))
        )


def planning(candidates: Collection[str] = QUBITS) -> PlanningContext:
    return PlanningContext(
        chip_id="chip",
        candidate_qids=frozenset(candidates),
        topology=TopologyView(qubits=QUBITS, couplings=(("0", "1"), ("1", "2"), ("2", "3"))),
        planners={"picker": Picker()},
    )


def lower(*steps: dict[str, Any], **kwargs: Any) -> tuple[ExecutionSegment, ...]:
    spec = CalibrationSpec.model_validate(
        {"spec_version": 4, "targets": {"qids": list(QUBITS)}, "steps": list(steps)}
    )
    targets = {
        str(step.get("step_id")): QUBITS if step["type"] == "OneQubit" else PAIRS
        for step in steps
        if step["type"] == "OneQubit"
        or (step["type"] == "TwoQubit" and "target_planner" not in step)
    }
    fields: dict[str, Any] = {
        "step_targets": targets,
        "task_registry": REGISTRY,
        "planning": planning(),
        **kwargs,
    }
    return lower_calibration_spec(spec, **fields)


def shape(segments: tuple[ExecutionSegment, ...]) -> list[Any]:
    """Each segment as its reason, or as its boundary and the keys of its steps."""
    return [
        s.reason
        if isinstance(s, BarrierSegment)
        else (s.segment_id, s.boundary, [node.key for node in s.steps])
        for s in segments
    ]


def only_plan(*steps: dict[str, Any], **kwargs: Any) -> CalibrationPlan:
    [segment] = lower(*steps, **kwargs)
    assert isinstance(segment, CalibrationSegment)
    return segment.plan


def barriers(plan: CalibrationPlan) -> list[tuple[str, str]]:
    return [(op.op_id, op.on_failure) for op in plan.ops if op.is_barrier]


def run(
    plan: CalibrationPlan,
    *,
    failed: Collection[str] = (),
    outputs: Mapping[str, Mapping[str, Any]] | None = None,
) -> Scheduler:
    """``plan`` run to its end, every op but the ``failed`` ones succeeding."""
    engine = Scheduler(line_device(4, mux_size=1), HardwareProfile("p", max_batch_size=1))
    # What every task reads before this run measured it.
    for qid in QUBITS:
        engine.store.commit((qid, FREQ), 5.0, at=0.0)
    engine.submit(plan.ops, gates=plan.gates)
    now = 0.0
    while batches := engine.dispatch(BatchPolicy(), now):
        now += 1.0
        for batch in batches:
            outcomes = {
                op.op_id: OpOutcome("failed", error="no signal")
                if op.op_id in failed
                else OpOutcome(
                    "succeeded",
                    published=dict.fromkeys(op.writes, 5.0),
                    outputs=(outputs or {}).get(op.op_id, {FREQ: 5.0}),
                )
                for op in batch.ops
            }
            engine.complete_batch(batch.batch_id, outcomes, now)
    assert engine.is_done
    return engine


# --- Filters and barriers inside a segment --------------------------------------------------


def test_filters_and_barriers_stay_in_the_segment_of_their_steps() -> None:
    segments = lower(BARRIER, freq(), BARRIER, STATUS, metric(), BARRIER, amp(), cr(), BARRIER)

    assert shape(segments) == [
        (
            "segment-1",
            None,
            [
                "barrier_1",
                "freq",
                "barrier_3",
                "filter_by_status",
                "filter_by_qubit_frequency",
                "barrier_6",
                "amp",
                "cr",
                "barrier_9",
            ],
        )
    ]


def test_a_filter_gates_the_later_steps_and_orders_nothing() -> None:
    plan = only_plan(freq(), metric(), amp(), cr())

    assert barriers(plan) == []
    gates = {op.op_id: op.gate_ids for op in plan.ops}
    assert gates["freq:CheckFreq@0"] == ()
    assert gates["amp:CheckAmplitude@0"] == ("filter_by_qubit_frequency@0",)
    # A pair needs the gates of both its qubits.
    assert gates["cr:CheckCR@2-3"] == (
        "filter_by_qubit_frequency@2",
        "filter_by_qubit_frequency@3",
    )
    # An op waits for its own target's measurement, never for another's.
    assert plan.dependencies["amp:CheckAmplitude@0"] == {"freq:CheckFreq@0"}
    [gate] = [g for g in plan.gates if g.target == "1"]
    assert (gate.kind, gate.op_ids, gate.metric, gate.threshold, gate.after_op_id) == (
        "metric",
        ("freq:CheckFreq@1",),
        FREQ,
        5.0,
        None,
    )
    assert (gate.source_step, gate.source_call_id) == ("freq", "CheckFreq")


@pytest.mark.parametrize(
    ("steps", "after", "dependency"),
    [
        ((freq(), BARRIER, STATUS, amp()), "barrier:1", "barrier:1"),
        ((freq(), STATUS, BARRIER, amp()), None, "barrier:1"),
    ],
    ids=["barrier then filter", "filter then barrier"],
)
def test_a_barrier_stands_on_the_side_of_the_filter_it_was_written_on(
    steps: tuple[dict[str, Any], ...], after: str | None, dependency: str
) -> None:
    plan = only_plan(*steps)

    assert barriers(plan) == [("barrier:1", "continue")]
    assert {gate.after_op_id for gate in plan.gates} == {after}
    assert dependency in plan.dependencies["amp:CheckAmplitude@0"]
    assert plan.dependencies["barrier:1"] == {f"freq:CheckFreq@{q}" for q in QUBITS}


@pytest.mark.parametrize(
    ("steps", "expected"),
    [
        ((BARRIER, freq(), amp()), 0),
        ((freq(), amp(), BARRIER, BARRIER), 0),
        ((freq(), BARRIER, BARRIER, BARRIER, amp()), 1),
        ((freq(), BARRIER, amp(), BARRIER, freq("again")), 2),
        ((freq(), BARRIER, STATUS, BARRIER, amp()), 1),
    ],
    ids=["leading", "terminal", "consecutive", "two", "around a filter"],
)
def test_a_barrier_that_orders_nothing_more_adds_no_op(
    steps: tuple[dict[str, Any], ...], expected: int
) -> None:
    plan = only_plan(*steps)

    assert len(barriers(plan)) == expected
    assert run(plan).counts()["succeeded"] == len(plan.ops)


def test_manual_rounds_next_to_a_barrier_share_it() -> None:
    rounds = {**amp(), "execution_mode": "manual", "rounds": [["0", "1"], ["2", "3"]]}

    plan = only_plan(freq(), BARRIER, rounds, BARRIER, freq("again"))

    # One before the step, one between its rounds, one after it.
    assert len(barriers(plan)) == 3


def test_what_a_qubit_did_decides_its_own_later_steps_alone() -> None:
    plan = only_plan(freq(), STATUS, metric(), BARRIER, amp(), cr())

    engine = run(plan, failed=["freq:CheckFreq@0"], outputs={"freq:CheckFreq@3": {FREQ: 4.0}})

    assert {op_id: d.filter_id for op_id, d in engine.excluded_ops.items()} == {
        "amp:CheckAmplitude@0": "filter_by_status",
        "cr:CheckCR@0-1": "filter_by_status",
        "amp:CheckAmplitude@3": "filter_by_qubit_frequency",
        "cr:CheckCR@2-3": "filter_by_qubit_frequency",
    }
    assert engine.status("amp:CheckAmplitude@1") == engine.status("amp:CheckAmplitude@2")
    assert engine.status("amp:CheckAmplitude@1") == "succeeded"


def test_a_filter_at_the_end_keeps_its_decision_to_record() -> None:
    plan = only_plan(freq(), STATUS)

    [planned] = plan.filters
    assert (planned.filter_id, planned.source_step, planned.targets) == (
        "filter_by_status",
        "freq",
        QUBITS,
    )
    decisions = run(plan, failed=["freq:CheckFreq@2"]).gate_decisions()
    assert [d.target for d in decisions.values() if d.state == "excluded"] == ["2"]


def test_a_filter_reads_a_step_of_an_earlier_segment() -> None:
    segments = lower(freq(), CONFIGURE, STATUS, amp())

    assert shape(segments) == [
        ("segment-1", None, ["freq"]),
        "hardware_mode",
        ("segment-2", None, ["filter_by_status", "amp"]),
    ]
    second = segments[2]
    assert isinstance(second, CalibrationSegment)
    assert set(second.plan.external_reads) == {f"freq:CheckFreq@{q}" for q in QUBITS}


def test_a_filter_alone_between_boundaries_still_decides_on_the_candidates() -> None:
    segments = lower(freq(), CONFIGURE, STATUS, {**CONFIGURE, "step_id": "again"})

    assert shape(segments)[2] == ("segment-2", None, ["filter_by_status"])
    alone = segments[2]
    assert isinstance(alone, CalibrationSegment)
    assert alone.plan.ops == ()
    assert [gate.target for gate in alone.plan.gates] == list(QUBITS)


# --- Planning boundaries --------------------------------------------------------------------


def test_a_step_its_planner_picks_couplings_for_starts_a_segment() -> None:
    segments = lower(freq(), STATUS, cr(target_planner="picker"), amp())

    assert shape(segments) == [
        ("segment-1", None, ["freq", "filter_by_status"]),
        # What follows it joins it: only the planning had to wait.
        ("segment-2", "planning", ["cr", "amp"]),
    ]


@pytest.mark.parametrize(
    "static",
    [
        cr(),
        cr(target_planner="identity"),
        cr(execution_mode="manual", rounds=[[["0", "1"]], [["2", "3"]]]),
    ],
    ids=["given pairs", "identity", "manual rounds"],
)
def test_a_step_whose_couplings_are_known_stays_in_the_segment(static: dict[str, Any]) -> None:
    targets = {"freq": QUBITS, "cr": PAIRS}

    segments = lower(freq(), STATUS, static, step_targets=targets)

    assert shape(segments) == [("segment-1", None, ["freq", "filter_by_status", "cr"])]


def test_reusing_the_couplings_of_a_planned_step_needs_no_boundary_of_its_own() -> None:
    segments = lower(
        freq(),
        cr(target_planner="picker"),
        STATUS,
        cr("zx", targets_from="cr"),
        step_targets={"freq": QUBITS},
    )

    assert shape(segments) == [
        ("segment-1", None, ["freq"]),
        ("segment-2", "planning", ["cr", "filter_by_status", "zx"]),
    ]


def test_a_backend_s_default_planner_makes_a_boundary_too(monkeypatch: pytest.MonkeyPatch) -> None:
    def resolve(kind: str, name: str | None, **_: Any) -> Any:
        assert (kind, name) == ("two_qubit", None)
        return Picker()

    one_qubit_plan = TargetPlan(QUBITS)
    monkeypatch.setattr("qdash.workflow.planning.graph.resolve_step_planner", resolve)

    segments = lower(freq(), cr(), plans={"freq": one_qubit_plan, "cr": TargetPlan(PAIRS)})

    assert shape(segments) == [("segment-1", None, ["freq"]), ("segment-2", "planning", ["cr"])]


def test_two_steps_that_plan_their_couplings_each_start_a_segment() -> None:
    segments = lower(cr("a", target_planner="picker"), cr("b", target_planner="picker"))

    # Nothing runs before the first one, so it has nothing to wait for.
    assert shape(segments) == [
        ("segment-1", None, ["a"]),
        ("segment-2", "planning", ["b"]),
    ]


def test_a_cr_schedule_is_the_boundary_of_the_step_it_plans() -> None:
    plans = {"freq": TargetPlan(QUBITS), "cr": TargetPlan(PAIRS, ordering_groups=(PAIRS,))}

    segments = lower(freq(), STATUS, SCHEDULE, amp(), cr(), plans={**plans, "amp": plans["freq"]})

    # The schedule fixed the pairs, so the step after it needs no second boundary.
    assert shape(segments) == [
        ("segment-1", None, ["freq", "filter_by_status"]),
        "planning",
        ("segment-2", None, ["amp", "cr"]),
    ]


@pytest.mark.parametrize(
    ("steps", "expected"),
    [
        (
            (freq(), BARRIER, SCHEDULE, BARRIER, cr()),
            [("segment-1", None, ["freq", "barrier_2"]), "planning"],
        ),
        (
            (freq(), BARRIER, CONFIGURE, BARRIER, cr()),
            [("segment-1", None, ["freq", "barrier_2"]), "hardware_mode"],
        ),
    ],
    ids=["CR schedule", "hardware mode"],
)
def test_a_barrier_next_to_a_boundary_adds_nothing(
    steps: tuple[dict[str, Any], ...], expected: list[Any]
) -> None:
    plans = {"freq": TargetPlan(QUBITS), "cr": TargetPlan(PAIRS)}

    segments = lower(*steps, plans=plans)

    assert shape(segments) == [*expected, ("segment-2", None, ["barrier_4", "cr"])]
    for segment in segments:
        if isinstance(segment, CalibrationSegment):
            assert barriers(segment.plan) == []


def test_a_barrier_before_a_planned_step_adds_nothing_to_its_boundary() -> None:
    segments = lower(freq(), BARRIER, cr(target_planner="picker"))

    assert shape(segments) == [
        ("segment-1", None, ["freq", "barrier"]),
        ("segment-2", "planning", ["cr"]),
    ]
    assert all(isinstance(s, CalibrationSegment) and barriers(s.plan) == [] for s in segments)


def test_barriers_alone_between_boundaries_make_no_segment() -> None:
    assert shape(lower(CONFIGURE, BARRIER, BARRIER, SCHEDULE, BARRIER)) == [
        "hardware_mode",
        "planning",
    ]
    assert lower(BARRIER, BARRIER) == ()


def test_lowering_splits_a_spec_alike_whoever_is_left() -> None:
    steps = (freq(), STATUS, cr(target_planner="picker"), STATUS, cr("zx", targets_from="cr"))

    whole = lower(*steps, step_targets={"freq": QUBITS})
    fewer = lower(
        *steps,
        step_targets={"freq": QUBITS},
        planning=planning({"0", "1"}),
    )

    assert shape(fewer) == shape(whole)


# --- plan_from_steps ------------------------------------------------------------------------


def one(step_id: str, task: str = "CheckFreq", **fields: Any) -> StepPlanInput:
    return StepPlanInput(step_id, fields.pop("targets", ("0", "1")), (TaskCall(task),), **fields)


def test_an_ordering_barrier_never_replaces_a_stopping_one() -> None:
    both = plan_from_steps(
        [one("a", barrier_after=True), BarrierPlanInput("sync"), one("b")], REGISTRY
    )
    before = plan_from_steps(
        [one("a"), BarrierPlanInput("sync"), one("b", barrier_before=True)], REGISTRY
    )

    assert barriers(both) == barriers(before) == [("barrier:1", "stop")]


def test_a_filter_on_a_step_left_with_no_target_lets_nobody_through() -> None:
    status = FilterPlanInput("ok", "status", "a", ("CheckFreq",))

    plan = plan_from_steps([one("a", targets=()), status, one("b")], REGISTRY)

    # The step is this plan's, so nothing is expected from an earlier one.
    assert plan.external_reads == ()
    assert {d.reason for d in run(plan).excluded_ops.values()} == {"no result for target"}


def test_steps_filters_and_barriers_share_one_namespace() -> None:
    with pytest.raises(ValueError, match=r"steps repeat a step_id: \['a'\]"):
        plan_from_steps([one("a"), BarrierPlanInput("a")], REGISTRY)
