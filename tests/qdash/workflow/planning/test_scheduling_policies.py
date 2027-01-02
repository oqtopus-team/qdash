"""Which scheduling policy orders each step of a spec, and how steps of several share a run."""

from __future__ import annotations

import sys
from importlib.metadata import EntryPoints
from types import ModuleType
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError

from qdash.common.mux_mapping import MuxMapping
from qdash.common.plugins import clear_plugin_registry_cache, register_plugin
from qdash.common.plugins import registry as plugin_registry
from qdash.common.scheduling_policies import BUILTIN_SCHEDULING_POLICIES, scheduling_policy_name
from qdash.datamodel.calibration_spec import CalibrationSpec
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    PluginSpec,
    SchedulingPolicySpec,
    TargetPlan,
    TopologyView,
)
from qdash.workflow.core import HardwareProfile, Scheduler
from qdash.workflow.core.policy import (
    BatchPolicy,
    MuxFirstPolicy,
    PluginPolicy,
    RoundPolicy,
    SerialPolicy,
)
from qdash.workflow.planning import registry
from qdash.workflow.planning.graph import (
    BarrierSegment,
    PlanningContext,
    lower_calibration_spec,
)
from qdash.workflow.planning.registry import (
    SchedulingPolicyRegistrationError,
    list_scheduling_policies,
    register_scheduling_policy,
    resolve_scheduling_policy,
)

from ..core.fakes import FREQ, REGISTRY, AutoBatchingBackend, FakeBackend, MuxScan
from ..core.helpers import line_device, op

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping, Sequence

    from qdash.plugin_sdk import SchedulingContext, SchedulingOp, TargetPlanRequest
    from qdash.workflow.planning.graph import CalibrationSegment

PLUGINS = "qdash_test_policy_plugins"
QUBITS = ("0", "1", "2", "3")
MUXES = MuxMapping.from_groups({0: ("0", "1"), 1: ("2", "3")})
TASKS = {**REGISTRY, MuxScan.name: MuxScan}


class Reversed:
    """The last op of the plan first."""

    name = "reversed"

    def select(self, ready: tuple[SchedulingOp, ...], context: SchedulingContext) -> Iterable[Any]:
        return reversed(ready)


class Selecting:
    """A policy that proposes what it is given."""

    name = "selecting"

    def __init__(self, *proposals: Any) -> None:
        self.proposals = proposals

    def select(self, ready: tuple[SchedulingOp, ...], context: SchedulingContext) -> Any:
        return self.proposals


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Start each test with no registrations, no plugins and a test policy module."""
    monkeypatch.setattr(registry, "_registered_policies", {})
    monkeypatch.setattr(plugin_registry, "entry_points", lambda *, group: EntryPoints(()))
    clear_plugin_registry_cache()
    module = ModuleType(PLUGINS)
    module.Reversed = Reversed  # ty: ignore[missing-attribute]
    module.reversed_policy = Reversed()  # ty: ignore[missing-attribute]
    module.Selecting = Selecting  # ty: ignore[missing-attribute]
    module.nothing = lambda: None  # ty: ignore[missing-attribute]
    monkeypatch.setitem(sys.modules, PLUGINS, module)
    yield
    clear_plugin_registry_cache()


def install(plugin_id: str, policies: Mapping[str, str]) -> None:
    register_plugin(
        PluginSpec(
            id=plugin_id,
            name=plugin_id,
            version="1",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            scheduling_policies=tuple(
                SchedulingPolicySpec(name=name, target=target) for name, target in policies.items()
            ),
        )
    )


def test_every_built_in_name_builds_its_own_policy() -> None:
    assert list_scheduling_policies() == ["wavefront", "serial", "mux_first", "round"]
    assert [type(resolve_scheduling_policy(name)) for name in BUILTIN_SCHEDULING_POLICIES] == [
        BatchPolicy,
        SerialPolicy,
        MuxFirstPolicy,
        RoundPolicy,
    ]


def test_a_plugin_s_policy_is_listed_unimported_and_built_for_each_run() -> None:
    install("my-lab", {"lab-order": f"{PLUGINS}:Reversed", "missing": "qdash_no_module:Policy"})

    assert list_scheduling_policies()[-2:] == ["lab-order", "missing"]
    assert "qdash_no_module" not in sys.modules
    first, second = (resolve_scheduling_policy("lab-order") for _ in range(2))
    assert isinstance(first, PluginPolicy) and isinstance(second, PluginPolicy)
    assert isinstance(first.policy, Reversed) and first.policy is not second.policy
    with pytest.raises(ImportError, match="'missing' could not be imported"):
        resolve_scheduling_policy("missing")


@pytest.mark.parametrize(
    ("target", "match"),
    [("nothing", "is not a scheduling policy"), ("Absent", "has no attribute 'Absent'")],
)
def test_a_plugin_s_malformed_policy_is_refused_when_it_is_used(target: str, match: str) -> None:
    install("my-lab", {"bad": f"{PLUGINS}:{target}"})

    with pytest.raises(SchedulingPolicyRegistrationError, match=match):
        resolve_scheduling_policy("bad")


def test_a_plugin_cannot_claim_a_built_in_policy_name() -> None:
    install("my-lab", {"round": f"{PLUGINS}:Reversed"})

    with pytest.raises(SchedulingPolicyRegistrationError, match=r"'round' is built in.*'my-lab'"):
        list_scheduling_policies()
    # The name still means the built-in one.
    assert isinstance(resolve_scheduling_policy("round"), RoundPolicy)


def test_two_plugins_cannot_claim_one_policy_name() -> None:
    install("lab-a", {"lab-order": f"{PLUGINS}:Reversed"})
    install("lab-b", {"lab-order": f"{PLUGINS}:Reversed"})

    with pytest.raises(SchedulingPolicyRegistrationError, match=r"'lab-a'.*'lab-b'"):
        list_scheduling_policies()


def test_scheduling_policy_registration_rules() -> None:
    install("my-lab", {"lab-order": f"{PLUGINS}:Selecting"})
    with pytest.raises(SchedulingPolicyRegistrationError, match="is built in"):
        register_scheduling_policy("wavefront", Reversed)
    with pytest.raises(SchedulingPolicyRegistrationError, match="Invalid scheduling policy name"):
        register_scheduling_policy("Bad Name", Reversed)
    with pytest.raises(SchedulingPolicyRegistrationError, match="is not a scheduling policy"):
        register_scheduling_policy("bad", object())  # ty: ignore[invalid-argument-type]

    register_scheduling_policy("lab-order", Reversed)

    # A registration replaces the plugin's policy of the same name.
    resolved = resolve_scheduling_policy("lab-order")
    assert isinstance(resolved, PluginPolicy) and isinstance(resolved.policy, Reversed)
    with pytest.raises(SchedulingPolicyRegistrationError, match="already registered"):
        register_scheduling_policy("lab-order", Reversed)
    register_scheduling_policy("lab-order", Reversed(), overwrite=True)


def test_an_unknown_policy_lists_the_known_ones() -> None:
    with pytest.raises(
        ValueError, match=r"Unknown scheduling policy 'fastest'\. Known .*'wavefront', 'serial'"
    ):
        resolve_scheduling_policy("fastest")


# --- A plugin's proposals -------------------------------------------------------------------


def dispatched(*proposals: Any, max_batch_size: int = 4) -> list[tuple[str, ...]]:
    engine = Scheduler(line_device(4, mux_size=1), HardwareProfile("p", max_batch_size))
    engine.submit([op(name, [str(i)], fusable=True) for i, name in enumerate("abcd")])
    policy = PluginPolicy(Selecting(*proposals))
    return [batch.op_ids for batch in engine.dispatch(policy, 0.0)]


def test_a_proposal_is_an_op_or_several_to_measure_together() -> None:
    assert dispatched("d", ["a", "c"]) == [("d",), ("a", "c")]
    # Already started by the proposal before it, or more than one call holds.
    assert dispatched("a", ["a", "b"]) == [("a",), ("b",)]
    assert dispatched(list("abcd"), max_batch_size=3) == [("a", "b", "c"), ("d",)]


@pytest.mark.parametrize(
    ("proposal", "error", "match"),
    [
        ("z", ValueError, "'selecting' proposed 'z', which is not in the plan"),
        ([1], TypeError, "'selecting' proposed 1, not an op or an op ID"),
    ],
)
def test_a_proposal_that_names_no_op_is_the_plugin_s_error(
    proposal: Any, error: type[Exception], match: str
) -> None:
    with pytest.raises(error, match=match):
        dispatched(proposal)


# --- The policy of each step ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "policy"),
    [
        ("auto", "wavefront"),
        ("automatic", "wavefront"),
        ("manual", "wavefront"),
        ("sequential", "serial"),
        ("parallel_by_mux", "mux_first"),
        ("parallel_by_round", "round"),
        ("simultaneous_spectroscopy", None),
        ("parallel_batch", None),
    ],
)
def test_each_execution_mode_has_a_policy(mode: str, policy: str | None) -> None:
    assert scheduling_policy_name(mode) == policy
    assert scheduling_policy_name(mode, "lab-order") == (policy and "lab-order")


def one_qubit(step_id: str, *tasks: str, **fields: Any) -> dict[str, Any]:
    calls = [{"name": task} for task in tasks or ("CheckFreq",)]
    return {"type": "OneQubit", "step_id": step_id, "tasks": calls, **fields}


def bring_up(**fields: Any) -> dict[str, Any]:
    return {**one_qubit("bringup", "MuxScan", "CheckFreq"), "type": "BringUp", **fields}


def cr(**fields: Any) -> dict[str, Any]:
    call = {"name": "CheckCR", "update_calibration_parameters": False}
    return {"type": "TwoQubit", "step_id": "cr", "tasks": [call], **fields}


def lower(*steps: dict[str, Any], backend: Any = None, **kwargs: Any) -> list[CalibrationSegment]:
    spec = CalibrationSpec.model_validate(
        {"spec_version": 4, "targets": {"qids": list(QUBITS)}, "steps": list(steps)}
    )
    targets = {
        step["step_id"]: ["0-1", "2-3"] if step["type"] == "TwoQubit" else list(QUBITS)
        for step in steps
        if "step_id" in step
    }
    planning = PlanningContext(
        chip_id="chip",
        candidate_qids=kwargs.pop("candidates", frozenset(QUBITS)),
        topology=TopologyView(qubits=QUBITS, couplings=(("0", "1"), ("2", "3"))),
        qid_to_mux=MUXES.muxes_of(QUBITS),
        mux_representatives=MUXES.representatives_of(QUBITS),
        calibration_state={qid: {FREQ: {"value": 5.0, "unit": "GHz"}} for qid in QUBITS},
        planners=kwargs.pop("planners", {}),
    )
    segments = lower_calibration_spec(
        spec,
        step_targets=targets,
        task_registry=TASKS,
        planning=planning,
        backend=backend or FakeBackend(),
        **kwargs,
    )
    return [segment for segment in segments if not isinstance(segment, BarrierSegment)]


def split(segments: Sequence[CalibrationSegment]) -> list[tuple[str, str | None, list[str]]]:
    return [(s.scheduling_policy, s.boundary, [node.key for node in s.steps]) for s in segments]


def test_steps_of_different_policies_run_in_segments_of_their_own() -> None:
    segments = lower(
        bring_up(),
        one_qubit("coarse"),
        {"type": "FilterByStatus"},
        {"type": "Barrier"},
        one_qubit("fine"),
        cr(),
    )

    assert split(segments) == [
        ("mux_first", None, ["bringup"]),
        # A filter or barrier has no op to order: it stays with the steps before it.
        ("round", "policy", ["coarse", "filter_by_status", "barrier", "fine"]),
        ("wavefront", "policy", ["cr"]),
    ]


def test_steps_that_name_one_policy_share_a_segment_whatever_their_modes() -> None:
    policy = {"scheduling_policy": "mux_first"}

    segments = lower(bring_up(), one_qubit("coarse", **policy), cr(**policy))

    assert split(segments) == [("mux_first", None, ["bringup", "coarse", "cr"])]


def test_a_filter_before_the_first_step_takes_the_policy_of_that_step() -> None:
    first = one_qubit("freq", execution_mode="parallel_batch")

    segments = lower(first, {"type": "FilterByStatus"}, one_qubit("fine"))

    assert split(segments) == [("round", None, ["filter_by_status", "fine"])]


def test_a_planned_step_names_its_planning_as_the_reason_for_its_segment() -> None:
    class Picker:
        name = "picker"
        supported_kinds = frozenset({"two_qubit"})

        def plan(self, request: TargetPlanRequest) -> TargetPlan:
            return TargetPlan(("0-1",))

    segments = lower(one_qubit("freq"), cr(scheduler="picker"), planners={"picker": Picker()})

    assert split(segments) == [("round", None, ["freq"]), ("wavefront", "planning", ["cr"])]


# --- Rounds by MUX slot ---------------------------------------------------------------------


def rounds(segment: CalibrationSegment) -> list[list[str]]:
    """The targets between the barriers of a one-call step."""
    found: list[list[str]] = [[]]
    for planned in segment.plan.ops:
        if planned.is_barrier:
            found.append([])
        else:
            found[-1].append(planned.sites[0])
    return found


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({}, [["0", "2"], ["1", "3"]]),
        ({"execution_mode": "parallel_by_round"}, [["0", "2"], ["1", "3"]]),
        ({"scheduling_policy": "round"}, [["0", "2"], ["1", "3"]]),
        # Another policy orders the qubits as it likes.
        ({"scheduling_policy": "wavefront"}, [["0", "1", "2", "3"]]),
        ({"execution_mode": "auto", "scheduling_policy": "round"}, [["0", "1", "2", "3"]]),
        ({"execution_mode": "parallel_by_mux"}, [["0", "1", "2", "3"]]),
    ],
    ids=["default", "mode", "mode-and-policy", "other-policy", "policy-alone", "by-mux"],
)
def test_rounds_take_one_qubit_of_every_mux(
    fields: dict[str, Any], expected: list[list[str]]
) -> None:
    [segment] = lower(one_qubit("freq", **fields))

    assert rounds(segment) == expected


def test_a_call_that_measures_several_qubits_is_never_split_by_the_rounds() -> None:
    [scan] = lower(bring_up(execution_mode="parallel_by_round"))
    [batched] = lower(one_qubit("amp", "CheckAmplitude"), backend=AutoBatchingBackend())
    [alone] = lower(one_qubit("amp", "CheckAmplitude", batch=False), backend=AutoBatchingBackend())

    assert scan.scheduling_policy == batched.scheduling_policy == "round"
    assert len(rounds(scan)) == len(rounds(batched)) == 1
    assert rounds(alone) == [["0", "2"], ["1", "3"]]


def test_the_order_a_planner_gave_its_groups_wins_over_the_rounds() -> None:
    groups = (("3", "0"), ("2",), ("1",))
    plan = TargetPlan(("3", "0", "2", "1"), ordering_groups=groups)

    [segment] = lower(one_qubit("freq"), plans={"freq": plan})

    assert rounds(segment) == [list(group) for group in groups]


def test_rounds_leave_out_a_qubit_a_filter_of_another_segment_dropped() -> None:
    manual = one_qubit("late", rounds=[["0", "1"], ["2"], ["3"]])
    left = frozenset({"0", "3"})

    with pytest.raises(ValueError, match=r"its manual rounds run qubits \['1', '2'\]"):
        lower(manual, candidates=left)
    [segment] = lower(manual, candidates=left, drop_from_rounds=True)
    [emptied] = lower(manual, candidates=frozenset[str](), drop_from_rounds=True)

    assert rounds(segment) == [["0"], ["3"]]
    assert emptied.plan.ops == ()


@pytest.mark.parametrize(
    ("fields", "match"),
    [
        ({"execution_mode": "parallel_batch", "scheduling_policy": "round"}, "batches by itself"),
        ({"scheduling_policy": "serial", "batch": True}, "serial"),
        ({"scheduling_policy": ""}, "scheduling_policy"),
    ],
)
def test_a_step_refuses_a_policy_its_mode_or_batching_contradicts(
    fields: dict[str, Any], match: str
) -> None:
    with pytest.raises(ValidationError, match=match):
        lower(one_qubit("freq", **fields))
