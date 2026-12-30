"""Target planners pick and rank a step's targets; V2 still decides what runs together.

A planner's ``priorities`` and ``batch_hints`` only order and group proposals (no wave
barrier), its ``ordering_groups`` are mandatory rounds, and whatever it returns, the engine
and the device's claims keep conflicting work apart.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from qdash.datamodel.calibration_spec import CalibrationSpec, step_calls
from qdash.plugin_sdk import (
    ExcludedTarget,
    IdentityTargetPlanner,
    ParameterModel,
    PluginSpec,
    SchedulerSpec,
    TargetPlan,
    TargetPlanner,
    TargetPlanRequest,
    TopologyView,
    WiringIR,
)
from qdash.workflow.engine.scheduler import registry
from qdash.workflow.engine.v2_graph import (
    CalibrationSegment,
    StepExecution,
    lower_logical_graph,
    run_target_planner,
    validate_target_plan,
)
from qdash.workflow.v2 import (
    BatchPolicy,
    Engine,
    HardwareProfile,
    SerialPolicy,
    StepPlanInput,
    TaskCall,
    TaskRun,
    plan_from_steps,
)
from qdash.workflow.v2.engine import OpOutcome
from qdash.workflow.v2.model import Claim, ResourceSpec
from qdash.workflow.v2.policy import Context

from .fakes import REGISTRY
from .v2_helpers import line_device

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from qdash.workflow.v2 import CalibrationPlan, Device
    from qdash.workflow.v2.model import Batch

QUBITS = tuple(str(q) for q in range(8))
TOPOLOGY = TopologyView(qubits=QUBITS, couplings=(("0", "1"), ("2", "3"), ("4", "5"), ("6", "7")))


def one_qubit(*targets: str, **fields: Any) -> TargetPlanRequest:
    return TargetPlanRequest(
        "chip", "one_qubit", ("CheckFreq",), candidate_targets=targets, topology=TOPOLOGY, **fields
    )


class Fixed:
    """A planner that returns the plan it was given, for any one-qubit request."""

    def __init__(self, plan: TargetPlan, kinds: frozenset[str] = frozenset({"one_qubit"})):
        self.name, self.supported_kinds, self._plan, self.asked = "fixed", kinds, plan, 0

    def plan(self, request: TargetPlanRequest) -> TargetPlan:
        self.asked += 1
        return self._plan


def plan_of(
    targets: Sequence[str],
    task: str = "CheckFreq",
    *,
    two_qubit: bool = False,
    target_plan: TargetPlan | None = None,
) -> CalibrationPlan:
    plan = target_plan or TargetPlan(tuple(targets))
    return plan_from_steps(
        [
            StepPlanInput(
                "s",
                tuple(targets),
                (TaskCall(task),),
                is_two_qubit=two_qubit,
                rounds=plan.ordering_groups,
                priorities=plan.priorities,
                batch_hints=plan.batch_hints,
            )
        ],
        REGISTRY,
    )


def batches(engine: Engine, now: float, policy: Any = None) -> list[tuple[str, ...]]:
    """The sites of each batch one dispatch admits, in admission order."""
    admitted = engine.dispatch(policy or BatchPolicy(), now)
    return [tuple(op.sites[0] for op in batch.ops) for batch in admitted]


def finish(engine: Engine, site: str, now: float) -> None:
    """Complete the running op of ``site``, alone in its batch, as succeeded."""
    op_id = next(op.op_id for op in engine.ops() if op.sites == (site,))
    state = engine.state(op_id)
    assert state is not None and state.batch_id is not None
    engine.complete_batch(state.batch_id, {op_id: OpOutcome("succeeded")}, now)


@pytest.mark.parametrize(
    ("fields", "error", "message"),
    [
        ({"selected_targets": ("0", "0")}, ValueError, "repeat"),
        ({"selected_targets": ("0", "")}, ValueError, "must not be blank"),
        ({"selected_targets": ("0",), "priorities": {"0": True}}, TypeError, "must be an int"),
        ({"selected_targets": ("0",), "priorities": {"0": 1.5}}, TypeError, "must be an int"),
        ({"selected_targets": ("0",), "batch_hints": {"0": ""}}, ValueError, "must not be blank"),
        ({"selected_targets": ("0",), "ordering_groups": (("0",), ())}, ValueError, "non-empty"),
        ({"selected_targets": ("0", "1"), "ordering_groups": (("0",),)}, ValueError, "once"),
        ({"selected_targets": ("0",), "ordering_groups": (("0",), ("0",))}, ValueError, "once"),
        ({"selected_targets": (), "ordering_groups": (("0",),)}, ValueError, "none selected"),
    ],
    ids=[
        "repeated",
        "empty-target",
        "bool-priority",
        "float-priority",
        "empty-hint",
        "empty-group",
        "missing-from-groups",
        "repeated-in-groups",
        "groups-without-selection",
    ],
)
def test_a_malformed_target_plan_is_refused(
    fields: dict[str, Any], error: type[Exception], message: str
) -> None:
    with pytest.raises(error, match=message):
        TargetPlan(**fields)


def test_an_empty_plan_may_have_empty_ordering_groups() -> None:
    assert TargetPlan((), ordering_groups=()).ordering_groups == ()
    assert TargetPlan(()).ordering_groups is None


def test_the_identity_planner_selects_every_candidate() -> None:
    planner = IdentityTargetPlanner()
    assert isinstance(planner, TargetPlanner)

    assert run_target_planner(planner, one_qubit("2", "0", "2")).selected_targets == ("2", "0")
    qubits = TargetPlanRequest("chip", "bringup", candidate_qids=frozenset({"3", "1"}))
    assert run_target_planner(planner, qubits).selected_targets == ("1", "3")


def test_a_kind_the_planner_does_not_support_is_refused_before_it_plans() -> None:
    planner = Fixed(TargetPlan(("0",)))

    with pytest.raises(ValueError, match="'fixed' does not plan 'two_qubit' steps"):
        run_target_planner(planner, TargetPlanRequest("chip", "two_qubit"))

    assert planner.asked == 0


@pytest.mark.parametrize(
    ("request_", "plan", "message"),
    [
        (one_qubit("0", "9"), TargetPlan(("9",)), r"selects \['9'\], which are not on the chip"),
        (one_qubit("0", "1"), TargetPlan(("0", "2")), r"selects \['2'\], which are not candidates"),
        (
            TargetPlanRequest(
                "chip", "two_qubit", candidate_qids=frozenset({"0", "1"}), topology=TOPOLOGY
            ),
            TargetPlan(("1-0",)),
            r"selects \['1-0'\], which are not on the chip",
        ),
        (
            TargetPlanRequest(
                "chip", "two_qubit", candidate_qids=frozenset({"0", "1", "2"}), topology=TOPOLOGY
            ),
            TargetPlan(("0-1", "2-3")),
            r"selects \['2-3'\], which are not on candidate qubits",
        ),
        (
            one_qubit("0", "1"),
            TargetPlan(("0",), excluded=(ExcludedTarget("0", "too hot"),)),
            r"both selects and excludes \['0'\]",
        ),
        (
            one_qubit("0", "1"),
            TargetPlan(("0",), priorities={"1": 3}),
            r"ranks or hints \['1'\]",
        ),
    ],
    ids=[
        "off-chip-qubit",
        "injected-qubit",
        "reversed-coupling",
        "coupling-on-a-filtered-qubit",
        "selected-and-excluded",
        "ranks-an-unselected-target",
    ],
)
def test_a_plan_beyond_its_request_is_refused(
    request_: TargetPlanRequest, plan: TargetPlan, message: str
) -> None:
    planner = Fixed(plan, frozenset({"one_qubit", "two_qubit"}))

    with pytest.raises(ValueError, match=message):
        run_target_planner(planner, request_)
    with pytest.raises(ValueError, match=message):
        validate_target_plan(planner, request_, plan)


def test_default_preferences_keep_the_plan_digest() -> None:
    plain = plan_of(["0", "1"])

    assert plan_of(["0", "1"], target_plan=TargetPlan(("0", "1"), priorities={"0": 0})) == plain
    ranked = plan_of(["0", "1"], target_plan=TargetPlan(("0", "1"), priorities={"0": 1}))
    hinted = plan_of(["0", "1"], target_plan=TargetPlan(("0", "1"), batch_hints={"0": "a"}))
    assert len({plain.digest, ranked.digest, hinted.digest}) == 3
    with pytest.raises(TypeError, match="priority must be an int"):
        TaskRun("x", "s", "c", "T", ("0",), priority=True)


class Ranking:
    """A 1-qubit planner that ranks qubit 0 over 1 over 4."""

    name = "ranking"
    supported_kinds = frozenset({"one_qubit"})

    def plan(self, request: TargetPlanRequest) -> TargetPlan:
        ranks = {"0": 10, "1": 5, "4": 1}
        return TargetPlan(request.candidate_targets, priorities=ranks)


def mux_chip() -> Device:
    """Eight qubits; 0 to 3 share one readout MUX, 4 to 7 another."""
    return line_device(8, mux_size=4)


def test_a_busy_high_priority_qubit_never_holds_back_a_free_one() -> None:
    target_plan = run_target_planner(Ranking(), one_qubit("4", "1", "0"))
    engine = Engine(mux_chip(), HardwareProfile("p"))
    engine.submit(plan_of(target_plan.selected_targets, target_plan=target_plan).ops)

    # Qubit 0 first; qubit 1 ranks above 4 but shares 0's MUX, so 4 starts beside 0 now.
    assert batches(engine, 0.0) == [("0",), ("4",)]
    finish(engine, "4", 1.0)
    # Qubit 0 is still measuring: 4 finished without waiting for it, 1 waits for its MUX.
    assert engine.status("s:CheckFreq@0") == "running"
    assert batches(engine, 1.0) == []
    finish(engine, "0", 2.0)
    assert batches(engine, 2.0) == [("1",)]


def test_without_priorities_the_plan_order_decides() -> None:
    engine = Engine(mux_chip(), HardwareProfile("p"))
    engine.submit(plan_of(["4", "1", "0"]).ops)

    assert batches(engine, 0.0) == [("4",), ("1",)]


@pytest.mark.parametrize(
    ("hints", "expected"),
    [
        ({"0": "a", "1": "b", "2": "a", "3": "b"}, [("0", "2"), ("1", "3")]),
        ({}, [("0", "1", "2", "3")]),
        ({"0": "a"}, [("0",), ("1", "2", "3")]),
    ],
    ids=["two-hints", "no-hints", "one-hinted"],
)
def test_ops_with_one_batch_hint_share_a_call_and_others_do_not(
    hints: dict[str, str], expected: list[tuple[str, ...]]
) -> None:
    targets = ("0", "1", "2", "3")
    engine = Engine(line_device(4, mux_size=1), HardwareProfile("p", max_batch_size=8))
    engine.submit(
        plan_of(targets, "CheckAmplitude", target_plan=TargetPlan(targets, batch_hints=hints)).ops
    )

    assert batches(engine, 0.0) == expected


def drive(engine: Engine, failing: str | None = None) -> list[list[str]]:
    """Run everything, completing each dispatch's batches in turn; the sites started per
    dispatch. ``failing``'s op fails."""
    waves: list[list[str]] = []
    now = 0.0
    while admitted := engine.dispatch(BatchPolicy(), now):
        waves.append(sorted(op.sites[0] for batch in admitted for op in batch.ops))
        for batch in admitted:
            now += 1.0
            outcomes = {
                op.op_id: OpOutcome("failed", error="no fit")
                if op.sites[0] == failing
                else OpOutcome("succeeded")
                for op in batch.ops
            }
            engine.complete_batch(batch.batch_id, outcomes, now)
    return waves


def test_ordering_groups_run_in_order_and_a_failure_skips_nothing_unrelated() -> None:
    groups = (("0", "2"), ("1", "3"))
    target_plan = run_target_planner(
        Fixed(TargetPlan(("0", "1", "2", "3"), ordering_groups=groups)), one_qubit(*QUBITS[:4])
    )
    spec = CalibrationSpec.model_validate(
        {
            "spec_version": 3,
            "targets": {"qids": list(QUBITS[:4])},
            "steps": [{"type": "OneQubit", "step_id": "s", "tasks": [{"name": "CheckFreq"}]}],
        }
    )
    [segment] = lower_logical_graph(
        spec.logical_graph(),
        step_targets={},
        step_calls={"s": step_calls(spec.steps[0])},
        task_registry=REGISTRY,
        step_execution={"s": StepExecution(target_plan=target_plan)},
    )
    assert isinstance(segment, CalibrationSegment)
    engine = Engine(line_device(4, mux_size=1), HardwareProfile("p"))
    engine.submit(segment.plan.ops)

    assert drive(engine, failing="0") == [["0", "2"], ["1", "3"]]
    statuses = {op.op_id: engine.status(op.op_id) for op in engine.ops() if not op.is_barrier}
    assert statuses == {
        "s:CheckFreq@0": "failed",
        "s:CheckFreq@2": "succeeded",
        "s:CheckFreq@1": "succeeded",
        "s:CheckFreq@3": "succeeded",
    }


def test_a_target_plan_without_ordering_groups_adds_no_barrier() -> None:
    spec = CalibrationSpec.model_validate(
        {
            "spec_version": 3,
            "targets": {"qids": ["0", "1"]},
            "steps": [{"type": "OneQubit", "step_id": "s", "tasks": [{"name": "CheckFreq"}]}],
        }
    )
    target_plan = TargetPlan(("1", "0"), priorities={"0": 5}, batch_hints={"1": "left"})

    [segment] = lower_logical_graph(
        spec.logical_graph(),
        step_targets={"s": ["0", "1"]},
        step_calls={"s": step_calls(spec.steps[0])},
        task_registry=REGISTRY,
        step_execution={"s": StepExecution(target_plan=target_plan)},
    )

    assert isinstance(segment, CalibrationSegment)
    ops = [(op.sites, op.priority, op.batch_hint) for op in segment.plan.ops]
    assert ops == [(("1",), 0, "left"), (("0",), 5, None)]


def test_a_target_plan_selects_only_among_the_steps_targets() -> None:
    spec = CalibrationSpec.model_validate(
        {
            "spec_version": 3,
            "targets": {"qids": ["0", "1"]},
            "steps": [{"type": "OneQubit", "step_id": "s", "tasks": [{"name": "CheckFreq"}]}],
        }
    )

    with pytest.raises(ValueError, match=r"'s': its target plan selects \['1'\] it lacks"):
        lower_logical_graph(
            spec.logical_graph(),
            step_targets={"s": ["0"]},
            step_calls={"s": step_calls(spec.steps[0])},
            task_registry=REGISTRY,
            step_execution={"s": StepExecution(target_plan=TargetPlan(("0", "1")))},
        )
    with pytest.raises(ValueError, match="fixes its own order"):
        StepExecution(rounds=(("0",),), target_plan=TargetPlan(("0",)))


class CrossResonance:
    """A CR-like planner: every coupling whose qubits are both candidates, the ones named
    ``fast`` in the options ranked first; the others excluded with their reason."""

    name = "cr-fast-slow"
    supported_kinds = frozenset({"two_qubit"})

    def plan(self, request: TargetPlanRequest) -> TargetPlan:
        assert request.topology is not None
        fast = set(request.options.get("fast", ()))
        selected: list[str] = []
        excluded: list[ExcludedTarget] = []
        for control, target in request.topology.couplings:
            pair = f"{control}-{target}"
            missing = sorted({control, target} - request.candidate_qids)
            if missing:
                excluded.append(ExcludedTarget(pair, f"qubits {missing} are not candidates"))
            else:
                selected.append(pair)
        ranks = {pair: 10 if pair in fast else 1 for pair in selected}
        return TargetPlan(tuple(selected), tuple(excluded), ranks, metadata={"fast": sorted(fast)})


def test_a_slow_coupling_on_free_qubits_streams_beside_a_fast_one() -> None:
    request = TargetPlanRequest(
        "chip",
        "two_qubit",
        ("CheckCR",),
        candidate_qids=frozenset(QUBITS[:6]),
        topology=TOPOLOGY,
        options={"fast": ("4-5",)},
    )
    target_plan = run_target_planner(CrossResonance(), request)
    assert target_plan.selected_targets == ("0-1", "2-3", "4-5")
    assert target_plan.excluded == (ExcludedTarget("6-7", "qubits ['6', '7'] are not candidates"),)
    engine = Engine(line_device(8, mux_size=2), HardwareProfile("p"))
    plan = plan_of(target_plan.selected_targets, "CheckCR", two_qubit=True, target_plan=target_plan)
    engine.submit(plan.ops)

    # The fast pair first, and the slow ones at once beside it: no wave waits for it.
    assert batches(engine, 0.0) == [("4-5",), ("0-1",), ("2-3",)]
    finish(engine, "0-1", 1.0)
    assert engine.status("s:CheckCR@4-5") == "running"


class Conflicting:
    """A buggy planner: couplings that share a qubit or a MUX, all ranked first and put in
    one ordering group, as if they could run together."""

    name = "conflicting"
    supported_kinds = frozenset({"two_qubit"})

    def plan(self, request: TargetPlanRequest) -> TargetPlan:
        pairs = ("0-1", "1-2", "2-3")
        return TargetPlan(pairs, priorities=dict.fromkeys(pairs, 100), ordering_groups=(pairs,))


def test_the_device_keeps_conflicting_couplings_apart_whatever_the_plan() -> None:
    topology = TopologyView(qubits=QUBITS[:4], couplings=(("0", "1"), ("1", "2"), ("2", "3")))
    request = TargetPlanRequest(
        "chip", "two_qubit", candidate_qids=frozenset(QUBITS[:4]), topology=topology
    )
    target_plan = run_target_planner(Conflicting(), request)
    # Two qubits per readout MUX: 0-1 on MUX 0, 2-3 on MUX 1, and 1-2 on both.
    engine = Engine(line_device(4, mux_size=2), HardwareProfile("p", max_batch_size=8))
    plan = plan_of(target_plan.selected_targets, "CheckCR", two_qubit=True, target_plan=target_plan)
    engine.submit(plan.ops)
    together: list[set[str]] = []
    now = 0.0
    while admitted := engine.dispatch(BatchPolicy(), now):
        running = {op.sites[0] for op in engine.ops() if engine.status(op.op_id) == "running"}
        together.append(running)
        for batch in admitted:
            now += 1.0
            engine.complete_batch(
                batch.batch_id, dict.fromkeys(batch.op_ids, OpOutcome("succeeded")), now
            )

    for running in together:
        muxes = [{int(q) // 2 for q in pair.split("-")} for pair in running]
        assert all(a.isdisjoint(b) for i, a in enumerate(muxes) for b in muxes[i + 1 :]), running
    assert {engine.status(op.op_id) for op in engine.ops()} == {"succeeded"}


class Reverse:
    """A 1-qubit planner that ranks the candidates last first."""

    name = "reverse"
    supported_kinds = frozenset({"one_qubit"})

    def plan(self, request: TargetPlanRequest) -> TargetPlan:
        targets = request.candidate_targets
        return TargetPlan(targets, priorities={t: i for i, t in enumerate(targets)})


class LastFirst:
    """A custom scheduling policy: one ready op at a time, the last in plan order first."""

    def select(self, view: Context) -> Sequence[Batch]:
        return [view.batch((op,)) for op in reversed(view.ready)]


def test_planners_come_from_the_registry_and_change_only_the_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(registry, "_registered_planners", {})
    registry.register_target_planner("reverse", Reverse)
    first: dict[str, list[tuple[str, ...]]] = {}

    for name in ("identity", "reverse"):
        planner = registry.get_target_planner(name)
        target_plan = run_target_planner(planner, one_qubit("0", "1", "2", "3"))
        engine = Engine(line_device(4, mux_size=1), HardwareProfile("p"))
        engine.submit(plan_of(target_plan.selected_targets, target_plan=target_plan).ops)
        first[name] = batches(engine, 0.0)

    assert first == {
        "identity": [("0",), ("1",), ("2",), ("3",)],
        "reverse": [("3",), ("2",), ("1",), ("0",)],
    }


@pytest.mark.parametrize(
    ("policy", "expected"),
    [
        (BatchPolicy(), [("0", "1", "2", "3")]),
        (SerialPolicy(), [("0",)]),
        (LastFirst(), [("3",), ("2",), ("1",), ("0",)]),
    ],
    ids=["batch", "serial", "custom"],
)
def test_the_scheduling_policy_changes_the_batching_and_nothing_else(
    policy: Any, expected: list[tuple[str, ...]]
) -> None:
    targets = ("0", "1", "2", "3")
    engine = Engine(line_device(4, mux_size=1), HardwareProfile("p", max_batch_size=8))
    engine.submit(plan_of(targets, "CheckAmplitude").ops)

    assert batches(engine, 0.0, policy) == expected


def test_a_selection_must_be_on_candidate_qubits_and_among_candidate_targets() -> None:
    # Qubit 2 is a candidate target, but an earlier filter dropped it from the qubits.
    request = one_qubit("0", "1", "2", candidate_qids=frozenset({"0", "1"}))
    planner = Fixed(TargetPlan(("0", "2")))

    with pytest.raises(ValueError, match=r"selects \['2'\], which are not on candidate qubits"):
        run_target_planner(planner, request)


@pytest.mark.parametrize("kind", ["one_qubit", "bringup", "two_qubit"])
def test_a_request_without_candidates_lets_the_planner_select_nothing(kind: str) -> None:
    # Every qubit was filtered out upstream: no candidate targets and no candidate qubits.
    request = TargetPlanRequest("chip", kind)  # ty: ignore[invalid-argument-type]
    target = "0-1" if kind == "two_qubit" else "0"
    kinds = frozenset({kind})

    with pytest.raises(ValueError, match="the request offers none"):
        run_target_planner(Fixed(TargetPlan((target,)), kinds), request)
    assert run_target_planner(Fixed(TargetPlan(()), kinds), request).selected_targets == ()


@pytest.mark.parametrize(
    ("kind", "target", "what"),
    [
        ("two_qubit", "0", "coupling"),
        ("two_qubit", "0-1-2", "coupling"),
        ("two_qubit", "mux:0", "coupling"),
        ("one_qubit", "0-1", "qubit"),
        ("bringup", "mux:0", "qubit"),
    ],
)
def test_a_target_of_the_wrong_kind_is_refused_without_a_topology(
    kind: str, target: str, what: str
) -> None:
    # Offered as a candidate, with no topology and no candidate qubits to catch it.
    request = TargetPlanRequest("chip", kind, candidate_targets=(target,))  # ty: ignore[invalid-argument-type]

    with pytest.raises(ValueError, match=rf"which are not {what} IDs"):
        run_target_planner(Fixed(TargetPlan((target,)), frozenset({kind})), request)


def _lower_with(step_targets: dict[str, list[str]], target_plan: TargetPlan) -> CalibrationPlan:
    spec = CalibrationSpec.model_validate(
        {
            "spec_version": 3,
            "targets": {"qids": ["0", "1"]},
            "steps": [{"type": "OneQubit", "step_id": "s", "tasks": [{"name": "CheckFreq"}]}],
        }
    )
    segments = lower_logical_graph(
        spec.logical_graph(),
        step_targets=step_targets,
        step_calls={"s": step_calls(spec.steps[0])},
        task_registry=REGISTRY,
        step_execution={"s": StepExecution(target_plan=target_plan)},
    )
    [segment] = segments
    assert isinstance(segment, CalibrationSegment)
    return segment.plan


def test_an_explicitly_empty_target_list_bounds_the_plan_too() -> None:
    with pytest.raises(ValueError, match=r"'s': its target plan selects \['1'\] it lacks"):
        _lower_with({"s": []}, TargetPlan(("1",)))
    # Only a step given no targets at all takes the plan's.
    assert [op.sites for op in _lower_with({}, TargetPlan(("1",))).ops] == [("1",)]


def untyped(cls: Any, *args: Any, **kwargs: Any) -> object:
    """``cls(*args, **kwargs)`` with values as a plugin may pass them, whatever their type."""
    return cls(*args, **kwargs)


@pytest.mark.parametrize(
    ("build", "error", "message"),
    [
        (lambda: untyped(TargetPlan, "10"), TypeError, "selected_targets must be a list or tuple"),
        (lambda: untyped(TargetPlan, (0,)), TypeError, "must be a string, got 0"),
        (lambda: untyped(TargetPlan, ("0", " ")), ValueError, "must not be blank"),
        (
            lambda: untyped(TargetPlan, ("0", "1"), ordering_groups="01"),
            TypeError,
            "ordering_groups",
        ),
        (
            lambda: untyped(TargetPlan, ("0", "1"), ordering_groups=("01",)),
            TypeError,
            "ordering group",
        ),
        (lambda: untyped(TargetPlan, ("0",), batch_hints={0: "a"}), TypeError, "hinted target"),
        (lambda: untyped(TargetPlan, ("0",), excluded=("1",)), TypeError, "ExcludedTarget"),
        (lambda: untyped(ExcludedTarget, 1, "x"), TypeError, "excluded target must be a string"),
        (lambda: untyped(ExcludedTarget, "1", " "), ValueError, "must not be blank"),
        (lambda: untyped(TopologyView, qubits="01"), TypeError, "qubits must be a list or tuple"),
        (lambda: untyped(TopologyView, couplings=(("0", "1", "2"),)), ValueError, "pair"),
        (
            lambda: untyped(TargetPlanRequest, "chip", "one_qubit", candidate_targets="01"),
            TypeError,
            "candidate_targets must be a list or tuple",
        ),
        (
            lambda: untyped(TargetPlanRequest, "chip", "one_qubit", candidate_qids="01"),
            TypeError,
            "candidate_qids must be a set",
        ),
        (lambda: untyped(TargetPlanRequest, "chip", "pulse"), ValueError, "Unknown operation kind"),
    ],
    ids=[
        "string-as-targets",
        "int-target",
        "blank-target",
        "string-as-groups",
        "string-as-group",
        "int-hint-key",
        "string-exclusion",
        "int-excluded-target",
        "blank-reason",
        "string-as-qubits",
        "three-qubit-coupling",
        "string-as-candidates",
        "string-as-candidate-qids",
        "unknown-kind",
    ],
)
def test_a_malformed_planner_value_is_never_read_as_targets(
    build: Any, error: type[Exception], message: str
) -> None:
    with pytest.raises(error, match=message):
        build()


def test_planner_values_are_frozen_copies_of_what_the_caller_passed() -> None:
    targets, ranks, hints = ["0", "1"], {"0": 1}, {"1": "a"}
    groups, metadata = [["0"], ["1"]], {"scores": [1.0]}
    plan = TargetPlan(
        targets,  # ty: ignore[invalid-argument-type]
        priorities=ranks,
        ordering_groups=groups,  # ty: ignore[invalid-argument-type]
        batch_hints=hints,
        metadata=metadata,
    )
    qubits, options, qid_to_mux = ["0", "1"], {"fast": ["0-1"]}, {"0": 0}
    request = TargetPlanRequest(
        "chip",
        "one_qubit",
        candidate_targets=qubits,  # ty: ignore[invalid-argument-type]
        qid_to_mux=qid_to_mux,
        options=options,
        topology=TopologyView(qubits=qubits, coordinates={"0": [0.0, 1.0]}),  # ty: ignore[invalid-argument-type]
    )

    targets.append("2")
    ranks["1"] = 5
    hints["0"] = "b"
    groups[0].append("1")
    metadata["scores"].append(2.0)
    qubits.append("2")
    options["fast"].append("2-3")
    qid_to_mux["1"] = 0

    assert plan.selected_targets == ("0", "1") and plan.ordering_groups == (("0",), ("1",))
    assert dict(plan.priorities) == {"0": 1} and dict(plan.batch_hints) == {"1": "a"}
    assert plan.metadata["scores"] == (1.0,)
    assert request.candidate_targets == ("0", "1") and request.options["fast"] == ("0-1",)
    assert dict(request.qid_to_mux) == {"0": 0}
    assert request.topology is not None and request.topology.qubits == ("0", "1")
    assert request.topology.coordinates["0"] == (0.0, 1.0)
    with pytest.raises(TypeError):
        plan.priorities["2"] = 1  # ty: ignore[invalid-assignment]


def test_a_blocked_high_priority_op_gives_its_hint_no_place_ahead() -> None:
    targets = ("0", "1", "2")
    target_plan = TargetPlan(
        targets, priorities={"0": 100, "1": 50, "2": 1}, batch_hints={"0": "a", "1": "b", "2": "a"}
    )
    engine = Engine(line_device(4, mux_size=1), HardwareProfile("p", max_batch_size=8))
    engine.submit(plan_of(targets, "CheckAmplitude", target_plan=target_plan).ops)
    # Qubit 0's drive line is quarantined: its op cannot start.
    engine.tracker.quarantined.add("drive:0")

    # Qubit 1 (priority 50) before 2 (priority 1), though 2 shares 0's hint.
    assert batches(engine, 0.0) == [("1",), ("2",)]


def test_a_custom_request_without_candidates_lets_the_planner_select_nothing() -> None:
    request = TargetPlanRequest("chip", "custom")
    kinds = frozenset({"custom"})

    with pytest.raises(ValueError, match="the request offers none"):
        run_target_planner(Fixed(TargetPlan(("mux:0",)), kinds), request)
    assert run_target_planner(Fixed(TargetPlan(()), kinds), request).selected_targets == ()


LOOKALIKE = SimpleNamespace(selected_targets="10", excluded=(), priorities={}, batch_hints={})


def test_only_a_real_target_plan_crosses_into_core() -> None:
    request = one_qubit("1", "0")
    planner = Fixed(TargetPlan(("1",)))

    with pytest.raises(TypeError, match="must be a TargetPlan"):
        run_target_planner(untyped_planner(LOOKALIKE), request)
    with pytest.raises(TypeError, match="must be a TargetPlan"):
        validate_target_plan(planner, request, anything(LOOKALIKE))
    with pytest.raises(TypeError, match="must be a TargetPlan"):
        untyped(StepExecution, target_plan=LOOKALIKE)
    with pytest.raises(TypeError, match="must be a TargetPlanRequest"):
        run_target_planner(planner, anything(SimpleNamespace(operation_kind="one_qubit")))


def anything(value: object) -> Any:
    """``value``, passed where its type says it does not belong, as untyped code may."""
    return value


def untyped_planner(answer: object) -> Any:
    """A planner returning ``answer``, as a plugin outside the SDK's types may."""

    class Returns:
        name, supported_kinds = "lookalike", frozenset({"one_qubit"})

        def plan(self, request: TargetPlanRequest) -> Any:
            return answer

    return Returns()


def test_sets_and_wiring_metadata_are_frozen_too() -> None:
    tags, files = {"fast"}, ["wiring.yaml"]
    wiring = WiringIR(metadata={"source": {"files": files}})
    plan = TargetPlan(("0",), metadata={"tags": tags})
    request = one_qubit("0", options={"skip": {"7"}}, wiring=wiring)

    tags.add("slow")
    files.append("other.yaml")

    assert plan.metadata["tags"] == frozenset({"fast"})
    assert isinstance(request.options["skip"], frozenset)
    assert wiring.metadata["source"]["files"] == ("wiring.yaml",)


def test_a_parameter_model_in_the_calibration_state_is_never_shared() -> None:
    frequency = ParameterModel(value=5.0, unit="GHz")
    request = one_qubit("0", calibration_state={"0": {"qubit_frequency": frequency}})
    seen = request.calibration_state["0"]["qubit_frequency"]

    frequency.value = 6.0
    assert seen.value == 5.0
    seen.value = 7.0
    assert frequency.value == 6.0


def mux_pairs() -> Device:
    """Two qubits per readout MUX: 0 and 1 share one, 2 and 3 another, 4 and 5 a third."""
    return line_device(8, mux_size=2)


@pytest.mark.parametrize("batch_size", [1, 2])
def test_a_refused_high_priority_op_never_lets_a_low_one_jump_ahead(batch_size: int) -> None:
    targets = ("0", "1", "4", "2")
    target_plan = TargetPlan(
        targets,
        priorities={"0": 120, "1": 100, "4": 50, "2": 1},
        batch_hints={"0": "c", "1": "a", "4": "b", "2": "a"},
    )
    engine = Engine(mux_pairs(), HardwareProfile("p", max_batch_size=batch_size))
    engine.submit(plan_of(targets, "CheckAmplitude", target_plan=target_plan).ops)

    admitted = engine.dispatch(BatchPolicy(), 0.0, max_batches=2)

    # Qubit 1 shares 0's MUX, so the next to start is 4 (priority 50), never 2 (priority 1).
    assert [tuple(op.sites[0] for op in batch.ops) for batch in admitted] == [("0",), ("4",)]


ASTRA_TARGETS = ("0", "1", "4", "2")
ASTRA_PLAN = TargetPlan(
    ASTRA_TARGETS,
    priorities={"0": 120, "1": 100, "4": 50, "2": 1},
    batch_hints={"0": "c", "1": "a", "4": "b", "2": "a"},
)


@pytest.mark.parametrize(
    ("kind", "claims"),
    [
        ("count", (Claim("shared"), Claim("shared"))),
        ("budget", (Claim("shared", 1.0), Claim("shared", 1.0))),
        ("mode", (Claim("shared", mode="lo-a"), Claim("shared", mode="lo-b"))),
    ],
)
def test_qubits_that_conflict_through_any_resource_never_let_a_low_op_jump_ahead(
    kind: str, claims: tuple[Claim, Claim]
) -> None:
    # Qubits 0 and 1 share no line, only one resource of this kind, with room for one.
    shared = ResourceSpec("shared", kind, 1.0)  # ty: ignore[invalid-argument-type]
    device = line_device(
        8, mux_size=1, extra={"shared": shared}, drive_extra={"0": [claims[0]], "1": [claims[1]]}
    )
    engine = Engine(device, HardwareProfile("p", max_batch_size=2))
    engine.submit(plan_of(ASTRA_TARGETS, "CheckAmplitude", target_plan=ASTRA_PLAN).ops)

    admitted = engine.dispatch(BatchPolicy(), 0.0, max_batches=2)

    assert [tuple(op.sites[0] for op in batch.ops) for batch in admitted] == [("0",), ("4",)]


class TakesThenFails:
    """A policy that proposes one op at a time and fails when asked for one more."""

    def __init__(self, count: int) -> None:
        self.count = count

    def select(self, view: Context) -> Iterator[Batch]:
        for op in view.ready[: self.count]:
            yield view.batch((op,))
        raise RuntimeError("asked for a batch past the dispatch's limit")


@pytest.mark.parametrize("max_batches", [1, 2])
def test_a_dispatch_asks_its_policy_for_no_more_than_it_takes(max_batches: int) -> None:
    engine = Engine(line_device(4, mux_size=1), HardwareProfile("p"))
    engine.submit(plan_of(("0", "1", "2", "3")).ops)

    admitted = engine.dispatch(TakesThenFails(max_batches), 0.0, max_batches=max_batches)

    assert len(admitted) == max_batches
    assert engine.in_flight == max_batches


def test_ranked_proposals_end_when_read_without_a_dispatch() -> None:
    engine = Engine(mux_chip(), HardwareProfile("p", max_batch_size=2))
    engine.submit(plan_of(ASTRA_TARGETS, "CheckAmplitude", target_plan=ASTRA_PLAN).ops)

    proposals = list(BatchPolicy().select(Context(engine, 0.0)))

    # Nothing admitted in between, so each op is proposed once, grouped by hint.
    assert [tuple(op.sites[0] for op in batch.ops) for batch in proposals] == [
        ("0",),
        ("1", "2"),
        ("4",),
    ]


SPLIT_TARGETS = ("0", "2", "4", "6")
SPLIT_PLAN = TargetPlan(
    SPLIT_TARGETS,
    priorities={"0": 120, "2": 110, "4": 50, "6": 1},
    batch_hints={"0": "a", "2": "a", "4": "b", "6": "a"},
)


@pytest.mark.parametrize("serial_modes", [False, True])
@pytest.mark.parametrize(
    ("max_batches", "expected"),
    [(2, [("0", "2"), ("4",)]), (3, [("0", "2"), ("4",), ("6",)])],
)
def test_a_hint_group_too_big_for_one_call_never_carries_a_low_op_ahead(
    serial_modes: bool, max_batches: int, expected: list[tuple[str, ...]]
) -> None:
    engine = Engine(
        line_device(8, mux_size=1),
        HardwareProfile("p", max_batch_size=2),
        serial_modes=serial_modes,
    )
    engine.submit(plan_of(SPLIT_TARGETS, "CheckAmplitude", target_plan=SPLIT_PLAN).ops)

    admitted = engine.dispatch(BatchPolicy(), 0.0, max_batches=max_batches)

    # Qubit 6 (priority 1) shares 0's hint but not its call: 4 (priority 50) goes first.
    assert [tuple(op.sites[0] for op in batch.ops) for batch in admitted] == expected


@pytest.mark.parametrize(
    ("conflict", "expected"),
    [
        # 0 and 1 hold a resource with room for one: they never share a call.
        ("count", [("0", "2"), ("4",)]),
        # 0 and 1 share a readout MUX, which one call reads out for both (multiplexed);
        # 2 (priority 100) then starts before 4 (priority 50).
        ("mux", [("0", "1"), ("2",)]),
    ],
)
def test_a_hint_group_takes_the_ops_that_fit_one_call_with_its_first(
    conflict: str, expected: list[tuple[str, ...]]
) -> None:
    targets = ("0", "1", "2", "4")
    target_plan = TargetPlan(
        targets,
        priorities={"0": 120, "1": 110, "2": 100, "4": 50},
        batch_hints={"0": "a", "1": "a", "2": "a", "4": "b"},
    )
    if conflict == "count":
        device = line_device(
            8,
            mux_size=1,
            extra={"shared": ResourceSpec("shared", "count", 1.0)},
            drive_extra={"0": [Claim("shared")], "1": [Claim("shared")]},
        )
    else:
        device = mux_pairs()
    engine = Engine(device, HardwareProfile("p", max_batch_size=2))
    engine.submit(plan_of(targets, "CheckAmplitude", target_plan=target_plan).ops)

    admitted = engine.dispatch(BatchPolicy(), 0.0, max_batches=2)

    assert [tuple(op.sites[0] for op in batch.ops) for batch in admitted] == expected


def test_fitting_a_batch_changes_nothing() -> None:
    targets = ("0", "1", "2", "4")
    device = line_device(
        8,
        mux_size=1,
        extra={"shared": ResourceSpec("shared", "count", 1.0)},
        drive_extra={"0": [Claim("shared")], "1": [Claim("shared")]},
    )
    engine = Engine(device, HardwareProfile("p", max_batch_size=2))
    ops = plan_of(targets, "CheckAmplitude").ops
    engine.submit(ops)

    batch = engine.fit_batch(ops, 0.0)

    # One pass in order: 0, not 1 (it shares 0's one slot), then 2; the size is 2.
    assert batch is not None and [op.sites[0] for op in batch.ops] == ["0", "2"]
    assert engine.in_flight == 0 and {engine.status(op.op_id) for op in ops} == {"ready"}
    assert engine.fit_batch(ops, 0.0, modes=frozenset({"other"})) is None
    assert engine.fit_batch((), 0.0) is None


def test_a_target_planner_spec_is_no_v1_scheduler_plugin(monkeypatch: pytest.MonkeyPatch) -> None:
    lab = PluginSpec(
        id="lab",
        name="Lab",
        version="0.1.0",
        sdk_api_version="1.4.0",
        schedulers=(
            SchedulerSpec(name="lab-reverse", target=f"{__name__}:Reverse", kind="target_planner"),
            SchedulerSpec(
                name="lab-1q", target="qdash.plugin_sdk:ResourceConflictOneQubitScheduler"
            ),
        ),
    )
    monkeypatch.setattr(
        registry, "iter_scheduler_specs", lambda: tuple((lab, s) for s in lab.schedulers)
    )
    monkeypatch.setattr(registry, "_registered", {})
    monkeypatch.setattr(registry, "_registered_planners", {})

    # Listed without importing anything, and only where it can be used.
    assert registry.available_scheduler_plugins() == (
        "resource-conflict-1q",
        "resource-conflict-2q",
        "lab-1q",
    )
    with pytest.raises(ValueError, match="Unknown scheduler plugin 'lab-reverse'"):
        registry.get_scheduler_plugin("lab-reverse")
    assert isinstance(registry.get_target_planner("lab-reverse"), Reverse)
    assert registry.list_target_planners() == ["identity", "lab-reverse"]


def test_a_scheduler_spec_is_a_v1_plugin_unless_it_says_otherwise() -> None:
    assert SchedulerSpec(name="lab-1q", target="lab.schedulers:One").kind == "v1"
    with pytest.raises(ValueError, match="kind 'planner' is unknown"):
        SchedulerSpec(name="lab-1q", target="lab.schedulers:One", kind="planner")  # ty: ignore[invalid-argument-type]


def test_the_default_planner_too_must_plan_the_step_s_kind() -> None:
    assert registry.resolve_target_planner("one_qubit").name == "identity"
    with pytest.raises(registry.SchedulerRegistrationError, match="does not plan 'invalid'"):
        registry.resolve_target_planner("invalid")  # ty: ignore[invalid-argument-type]
