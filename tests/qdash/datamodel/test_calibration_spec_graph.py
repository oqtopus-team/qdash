"""The logical workflow graph of a calibration spec, and the step-chain check of its validator."""

from __future__ import annotations

import re
from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

from qdash.datamodel.calibration_spec import (
    BRINGUP_TASKS,
    CalibrationSpec,
    CalibrationSpecStep,
    ControlEdge,
    FilterByStatusStep,
    LogicalStepNode,
    OneQubitStep,
    StepChainItem,
    StepCondition,
    build_logical_workflow_graph,
    check_step_chain,
    step_chain_error,
    step_chain_item,
    validate_step_chain,
)
from qdash.datamodel.step_record import step_keys
from qdash.datamodel.task_call import normalize_calls

STEPS = TypeAdapter(CalibrationSpecStep)

ONE_QUBIT = {
    "type": "OneQubit",
    "step_id": "rabi",
    "tasks": [
        {"name": "CheckRabi", "call_id": "coarse"},
        {"name": "CheckRabi", "call_id": "fine"},
    ],
}
BARRIER = {"type": "Barrier"}
TWO_QUBIT = {"type": "TwoQubit", "tasks": [{"name": "CheckCrossResonance"}]}
PIPELINE: list[dict[str, Any]] = [
    {"type": "BringUp"},
    ONE_QUBIT,
    {"type": "FilterByStatus"},
    {"type": "FilterByMetric", "step": "bringup", "metric": "qubit_frequency", "threshold": 4.0},
    TWO_QUBIT,
    {"type": "ConfigureAll"},
]


def parse(steps: list[dict[str, Any]], **fields: Any) -> CalibrationSpec:
    return CalibrationSpec.model_validate(
        {"spec_version": 4, "targets": {"qids": ["0", "1"]}, "steps": steps, **fields}
    )


def edges(spec: CalibrationSpec) -> list[tuple[str, str, str]]:
    return [(edge.from_key, edge.to_key, edge.reason) for edge in spec.logical_graph().edges]


def test_a_pipeline_becomes_nodes_with_their_barrier_modes_and_calls() -> None:
    graph = parse(PIPELINE, name="nightly").logical_graph()

    assert (graph.name, graph.spec_version) == ("nightly", 4)
    assert [(n.index, n.key, n.type, n.kind, n.barrier_mode) for n in graph.nodes] == [
        (1, "bringup", "BringUp", "calibration", "none"),
        (2, "rabi", "OneQubit", "calibration", "none"),
        (3, "filter_by_status", "FilterByStatus", "filter", "none"),
        (4, "filter_by_qubit_frequency", "FilterByMetric", "filter", "none"),
        (5, "two_qubit", "TwoQubit", "calibration", "none"),
        (6, "configure_all", "ConfigureAll", "calibration", "hardware_mode"),
    ]
    bringup, rabi, status, _, two_qubit, configure = graph.nodes
    assert bringup.call_ids == tuple(c.resolved_call_id for c in normalize_calls(BRINGUP_TASKS))
    assert rabi == LogicalStepNode(
        index=2,
        key="rabi",
        step_id="rabi",
        name="rabi",
        type="OneQubit",
        kind="calibration",
        barrier_mode="none",
        call_ids=("coarse", "fine"),
        task_names=("CheckRabi", "CheckRabi"),
    )
    assert (status.step_id, status.call_ids) == (None, ())
    assert two_qubit.task_names == ("CheckCrossResonance",)
    assert configure.task_names == ("ConfigureAll",)


def test_edges_order_every_step_and_link_each_filter_to_what_it_reads() -> None:
    assert edges(parse(PIPELINE)) == [
        ("bringup", "rabi", "order"),
        ("rabi", "filter_by_status", "order"),
        # Without step, a filter reads the latest earlier one-qubit step.
        ("rabi", "filter_by_status", "conditional"),
        ("filter_by_status", "filter_by_qubit_frequency", "order"),
        ("bringup", "filter_by_qubit_frequency", "conditional"),
        ("filter_by_qubit_frequency", "two_qubit", "order"),
        ("two_qubit", "configure_all", "order"),
    ]


def test_a_step_after_a_hardware_mode_barrier_is_ordered_by_it() -> None:
    spec = parse([{"type": "ConfigureAll"}, ONE_QUBIT, {"type": "FilterByStatus", "step": "rabi"}])

    assert edges(spec) == [
        ("configure_all", "rabi", "hardware_mode"),
        ("rabi", "filter_by_status", "order"),
        ("rabi", "filter_by_status", "conditional"),
    ]
    graph = spec.logical_graph()
    assert len(set(graph.edges)) == len(graph.edges)


def test_a_filter_node_carries_the_condition_it_checks_and_no_barrier() -> None:
    call_filter = {
        "type": "FilterByMetric",
        "call_id": "fine",
        "metric": "rabi_amplitude",
        "threshold": 0.5,
    }
    nodes = parse([*PIPELINE[:4], call_filter, TWO_QUBIT]).logical_graph().nodes

    assert [node.condition for node in nodes] == [
        None,
        None,
        StepCondition(kind="status", source_key="rabi"),
        StepCondition(kind="metric", source_key="bringup", metric="qubit_frequency", threshold=4.0),
        StepCondition(
            kind="metric",
            source_key="rabi",
            source_call_id="fine",
            metric="rabi_amplitude",
            threshold=0.5,
        ),
        None,
    ]
    assert {node.barrier_mode for node in nodes} == {"none"}


def test_barrier_and_planning_steps_name_why_they_order_their_neighbors() -> None:
    spec = parse(
        [
            BARRIER,
            ONE_QUBIT,
            {**BARRIER, "step_id": "sync"},
            {"type": "FilterByStatus"},
            BARRIER,
            {"type": "GenerateCRSchedule"},
            TWO_QUBIT,
        ]
    )
    graph = spec.logical_graph()

    assert [(n.key, n.step_id, n.kind, n.barrier_mode) for n in graph.nodes] == [
        ("barrier_1", None, "barrier", "explicit"),
        ("rabi", "rabi", "calibration", "none"),
        ("sync", "sync", "barrier", "explicit"),
        ("filter_by_status", None, "filter", "none"),
        ("barrier_5", None, "barrier", "explicit"),
        ("generate_cr_schedule", None, "transform", "planning"),
        ("two_qubit", "two_qubit", "calibration", "none"),
    ]
    assert all(not node.call_ids for node in graph.nodes if node.kind != "calibration")
    assert edges(spec) == [
        ("barrier_1", "rabi", "explicit_barrier"),
        ("rabi", "sync", "explicit_barrier"),
        ("sync", "filter_by_status", "explicit_barrier"),
        # A filter reads its step across a barrier.
        ("rabi", "filter_by_status", "conditional"),
        ("filter_by_status", "barrier_5", "explicit_barrier"),
        ("barrier_5", "generate_cr_schedule", "explicit_barrier"),
        ("generate_cr_schedule", "two_qubit", "planning"),
    ]


@pytest.mark.parametrize(
    "steps",
    [
        [BARRIER],
        [BARRIER, BARRIER],
        [BARRIER, ONE_QUBIT],
        [ONE_QUBIT, BARRIER],
        [ONE_QUBIT, BARRIER, BARRIER, BARRIER, TWO_QUBIT],
        [ONE_QUBIT, {"type": "FilterByStatus"}, BARRIER, {"type": "FilterByStatus"}],
        [{"type": "ConfigureAll"}, BARRIER, {"type": "GenerateCRSchedule"}, BARRIER, TWO_QUBIT],
    ],
    ids=["only", "only two", "leading", "terminal", "consecutive", "around filters", "boundaries"],
)
def test_a_barrier_may_stand_anywhere(steps: list[dict[str, Any]]) -> None:
    spec = parse(steps)

    check = check_step_chain([step_chain_item(step) for step in spec.steps])

    assert check.problems == ()
    graph = spec.logical_graph()
    assert len({node.key for node in graph.nodes}) == len(steps)
    assert graph.digest == spec.plan_digest() == parse(steps).plan_digest()


def test_a_barrier_never_hides_or_replaces_what_a_filter_reads() -> None:
    steps = [{"type": "BringUp"}, ONE_QUBIT, BARRIER, {"type": "FilterByStatus"}]
    models = [STEPS.validate_python(step) for step in steps]

    assert check_step_chain([step_chain_item(model) for model in models]).sources == {4: "rabi"}
    # A barrier measures nothing, so a filter cannot read it or be satisfied by it.
    with pytest.raises(ValidationError, match="a Barrier without qubit results"):
        parse(
            [ONE_QUBIT, {**BARRIER, "step_id": "sync"}, {"type": "FilterByStatus", "step": "sync"}]
        )
    with pytest.raises(ValidationError, match="but none runs before it"):
        parse([BARRIER, {"type": "FilterByStatus"}])


def test_named_barriers_share_the_step_id_namespace() -> None:
    with pytest.raises(ValidationError, match="reuses step_id 'rabi'"):
        parse([ONE_QUBIT, {**BARRIER, "step_id": "rabi"}])
    with pytest.raises(ValidationError, match="reuses step_id 'sync'"):
        parse([{**BARRIER, "step_id": "sync"}, {**BARRIER, "step_id": "sync"}])


def test_the_digest_covers_barriers() -> None:
    plain, synced = parse([ONE_QUBIT, TWO_QUBIT]), parse([ONE_QUBIT, BARRIER, TWO_QUBIT])

    assert plain.plan_digest() != synced.plan_digest()
    assert synced.plan_digest() == parse([ONE_QUBIT, BARRIER, TWO_QUBIT]).plan_digest()
    assert parse([ONE_QUBIT, {**BARRIER, "step_id": "sync"}]).plan_digest() != (
        parse([ONE_QUBIT, BARRIER]).plan_digest()
    )
    assert [step["type"] for step in synced.plan()["steps"]] == ["OneQubit", "Barrier", "TwoQubit"]


def test_node_keys_are_the_keys_api_and_worker_record() -> None:
    steps = [ONE_QUBIT, {"type": "FilterByStatus"}, {"type": "FilterByStatus"}, TWO_QUBIT]
    spec = parse(steps)

    keys = [node.key for node in spec.logical_graph().nodes]

    assert keys == ["rabi", "filter_by_status_2", "filter_by_status_3", "two_qubit"]
    assert keys == step_keys([(node.name, node.step_id) for node in spec.logical_graph().nodes])


def test_the_digest_names_the_spec_and_is_stable() -> None:
    spec = parse(PIPELINE)
    graph = spec.logical_graph()

    assert graph.digest == spec.plan_digest()
    assert parse(PIPELINE).logical_graph() == graph
    changed = parse([*PIPELINE[:-1], {"type": "ConfigureAll", "mux_ids": [0]}])
    assert changed.logical_graph().digest != graph.digest
    with pytest.raises(ValidationError):
        graph.nodes[0].key = "renamed"  # ty: ignore[invalid-assignment]


def test_continue_on_failure_follows_the_step() -> None:
    spec = parse([{**ONE_QUBIT, "continue_on_failure": True}, TWO_QUBIT])

    assert [node.continue_on_failure for node in spec.logical_graph().nodes] == [True, False]


# Each case: steps, the problem kinds of the shared check, and a phrase of the shared error.
CHAIN_CASES = {
    "duplicate step_id": (
        [ONE_QUBIT, ONE_QUBIT],
        ["duplicate_step_id"],
        "reuses step_id 'rabi'",
    ),
    "filter without an earlier one-qubit step": (
        [{"type": "FilterByStatus"}, ONE_QUBIT],
        ["no_one_qubit_source"],
        "but none runs before it",
    ),
    "filter reading an unknown step": (
        [ONE_QUBIT, {"type": "FilterByStatus", "step": "nope"}],
        ["unknown_step"],
        "references step 'nope', which is not an earlier step (rabi)",
    ),
    "filter reading a later step": (
        [{"type": "BringUp"}, {"type": "FilterByStatus", "step": "rabi"}, ONE_QUBIT],
        ["unknown_step"],
        "references step 'rabi', which is not an earlier step (bringup)",
    ),
    "filter reading a step without qubit results": (
        [ONE_QUBIT, TWO_QUBIT, {"type": "FilterByStatus", "step": "two_qubit"}],
        ["no_qubit_result"],
        "a TwoQubit without qubit results",
    ),
    "filter reading an unknown call": (
        [ONE_QUBIT, {"type": "FilterByStatus", "step": "rabi", "call_id": "other"}],
        ["unknown_call"],
        "references call 'other', which step 'rabi' does not run (coarse, fine)",
    ),
    "metric filter reading a metric the step does not derive": (
        [ONE_QUBIT, {"type": "FilterByMetric", "metric": "t1", "threshold": 1.0}],
        ["no_step_metric"],
        "whose step-level metrics are none",
    ),
}


@pytest.mark.parametrize(
    ("steps", "kinds", "expected_error"),
    CHAIN_CASES.values(),
    ids=CHAIN_CASES.keys(),
)
def test_a_broken_chain_is_rejected_with_its_reason(
    steps: list[dict[str, Any]], kinds: list[str], expected_error: str
) -> None:
    models = [STEPS.validate_python(step) for step in steps]

    check = check_step_chain([step_chain_item(model) for model in models])

    assert [p.kind for p in check.problems] == kinds
    with pytest.raises(ValidationError, match=re.escape(expected_error)):
        parse(steps)


@pytest.mark.parametrize("bad_id", ["Bad-Id", "", "rabi\n"])
def test_a_malformed_step_id_is_rejected(bad_id: str) -> None:
    with pytest.raises(ValidationError, match="step_id"):
        parse([{**ONE_QUBIT, "step_id": bad_id}])
    check = check_step_chain([StepChainItem(type="OneQubit", name="x", step_id=bad_id)])
    assert [p.kind for p in check.problems] == ["invalid_step_id"]


def test_a_step_missing_what_it_requires_is_rejected() -> None:
    needs = StepChainItem(type="T", name="t", requires=frozenset({"bringup"}))
    [problem] = check_step_chain([needs]).problems
    assert (problem.kind, problem.missing) == ("missing_requires", frozenset({"bringup"}))
    bringup = step_chain_item(STEPS.validate_python({"type": "BringUp"}))
    assert not check_step_chain([bringup, needs]).problems


def test_the_check_reports_every_problem_and_the_step_each_filter_reads() -> None:
    models = [
        STEPS.validate_python(step)
        for step in [
            {"type": "FilterByStatus"},
            {"type": "BringUp"},
            ONE_QUBIT,
            ONE_QUBIT,
            {"type": "FilterByStatus"},
            {
                "type": "FilterByMetric",
                "step": "bringup",
                "metric": "qubit_frequency",
                "threshold": 1,
            },
        ]
    ]

    check = check_step_chain([step_chain_item(model) for model in models])

    assert [(p.index, p.kind) for p in check.problems] == [
        (1, "no_one_qubit_source"),
        (4, "duplicate_step_id"),
    ]
    assert check.problems[1].first_index == 3
    # A repeated step_id keeps naming its first step.
    assert check.sources == {5: "rabi", 6: "bringup"}


def test_a_graph_edge_is_a_value() -> None:
    edge = ControlEdge(from_key="a", to_key="b", reason="order")

    assert edge == ControlEdge(from_key="a", to_key="b", reason="order")
    with pytest.raises(ValidationError):
        ControlEdge(from_key="a", to_key="b", reason="later")  # ty: ignore[invalid-argument-type]


def test_a_step_missing_several_keys_names_exactly_the_missing_ones() -> None:
    item = StepChainItem(
        type="Custom", name="custom", requires=frozenset({"zeta", "bringup", "rabi"})
    )
    rabi = StepChainItem(type="OneQubit", name="rabi", step_id="rabi", one_qubit_result=True)

    [problem] = check_step_chain([rabi, item]).problems

    assert problem.missing == frozenset({"bringup", "zeta"})
    assert step_chain_error(problem).startswith(
        "step 2 (Custom) needs bringup, zeta from an earlier step, but only "
    )


def test_a_single_missing_key_keeps_its_wording() -> None:
    [problem] = check_step_chain(
        [StepChainItem(type="Custom", name="custom", requires=frozenset({"bringup"}))]
    ).problems

    assert step_chain_error(problem) == (
        "step 1 (Custom) needs bringup from an earlier step, "
        "but only candidate_couplings, candidate_qids are available"
    )


def test_a_graph_is_never_built_from_steps_changed_after_validation() -> None:
    repeated = parse(PIPELINE)
    repeated.steps.extend([repeated.steps[1], repeated.steps[1]])
    with pytest.raises(ValueError, match="reuses step_id 'rabi' of step 2"):
        repeated.logical_graph()

    dangling = parse(PIPELINE)
    status = dangling.steps[2]
    assert isinstance(status, FilterByStatusStep)
    status.step = "nope"
    with pytest.raises(ValueError, match="references step 'nope', which is not an earlier step"):
        build_logical_workflow_graph(dangling)


def test_an_empty_step_id_set_after_validation_is_never_replaced_by_the_name() -> None:
    spec = parse(PIPELINE)
    rabi = spec.steps[1]
    assert isinstance(rabi, OneQubitStep)
    rabi.step_id = ""

    assert step_chain_item(rabi).step_id == ""
    [problem] = check_step_chain([step_chain_item(step) for step in spec.steps]).problems
    assert (problem.index, problem.kind) == (2, "invalid_step_id")
    assert validate_step_chain(spec.steps) == [step_chain_error(problem)]
    with pytest.raises(ValueError, match="step 2 \\(OneQubit\\) has step_id ''"):
        spec.logical_graph()
