"""A run's planned workflow, built from its stored spec and its executions."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from qdash.api.services.calibration_session.workflow_overview import build_workflow_overview
from qdash.datamodel.calibration_spec import CalibrationSpec
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.repository.task_result_history import TaskProgressRow

if TYPE_CHECKING:
    from qdash.api.schemas.workflow_overview import WorkflowOverviewSegment, WorkflowRunOverview

pytestmark = pytest.mark.usefixtures("init_db")


def _one_qubit(step_id: str, *tasks: str, **fields: Any) -> dict[str, Any]:
    calls = [{"name": task} for task in tasks or ("CheckRabi",)]
    return {"type": "OneQubit", "step_id": step_id, "tasks": calls, **fields}


def _two_qubit(step_id: str = "pairs", **fields: Any) -> dict[str, Any]:
    calls = [{"name": "CheckCrossResonance"}]
    return {"type": "TwoQubit", "step_id": step_id, "tasks": calls, **fields}


CONFIGURE = {
    "type": "ConfigureAll",
    "call": {"name": "ConfigureAll", "run": {"configuration_mode": "ge-ef-cr"}},
}
FILTER = {
    "type": "FilterByMetric",
    "step": "coherence",
    "call_id": "CheckT1",
    "metric": "t1",
    "threshold": 10,
}
FILTER_RABI = {"type": "FilterByStatus", "step": "rabi"}
BARRIER = {"type": "Barrier"}
SEGMENT = ("rabi", "coherence", "filter_by_t1", "late")
STEPS = [
    CONFIGURE,
    _one_qubit("rabi", "CheckRabi", "CheckT1"),
    _one_qubit("coherence", "CheckT1"),
    FILTER,
    _one_qubit("late", "CheckRamsey"),
]


def _spec(*steps: dict[str, Any]) -> dict[str, Any]:
    spec = CalibrationSpec.model_validate(
        {
            "spec_version": 4,
            "name": "night",
            "targets": {"qids": ["0", "1"]},
            "steps": list(steps or STEPS),
        }
    )
    return spec.model_dump(mode="json")


def _execution(execution_id: str, status: str, **note: Any) -> ExecutionHistoryDocument:
    return ExecutionHistoryDocument(
        project_id="p",
        username="tester",
        name="night",
        execution_id=execution_id,
        calib_data_path="/tmp",
        note=note,
        status=status,
        tags=[],
        chip_id="chip-1",
        message="",
        system_info=SystemInfoModel(),
    )


def _segment_run(execution_id: str, status: str, *keys: str, **note: Any) -> Any:
    segment = {"segment_id": "segment-1", "step_keys": list(keys)}
    return _execution(execution_id, status, step_key=keys[0], segment=segment, **note)


def _tasks(execution_id: str, **steps: str) -> dict[str, list[TaskProgressRow]]:
    """Task results of one execution: each step's statuses, one target after another."""
    return {
        execution_id: [
            TaskProgressRow(
                task_id=f"{execution_id}-{step}-{qid}",
                execution_id=execution_id,
                name="CheckRabi",
                qid=str(qid),
                status=status,
                invocation={"step_id": step, "call_id": "CheckRabi"},
            )
            for step, statuses in steps.items()
            for qid, status in enumerate(statuses.split())
        ]
    }


def _overview(spec: Any, executions: Any, tasks: Any = None, **kwargs: Any) -> WorkflowRunOverview:
    overview = build_workflow_overview(spec, executions, tasks or {}, **kwargs)
    assert overview is not None
    return overview


def _shape(segments: list[WorkflowOverviewSegment]) -> list[tuple[Any, ...]]:
    return [
        (s.segment_id, s.kind, s.barrier_reason, [step.key for step in s.steps], s.status)
        for s in segments
    ]


def test_the_plan_is_grouped_as_the_engine_lowers_it() -> None:
    overview = _overview(_spec(), [], backend_name="qubex")

    assert _shape(overview.segments) == [
        ("configure_all", "barrier", "hardware_mode", ["configure_all"], "pending"),
        (
            "segment-1",
            "calibration",
            "none",
            ["rabi", "coherence", "filter_by_t1", "late"],
            "pending",
        ),
    ]
    assert overview.spec_digest == CalibrationSpec.model_validate(_spec()).plan_digest()
    configure, segment = overview.segments
    assert configure.backend_change is not None
    assert configure.backend_change.model_dump() == {
        "backend": "qubex",
        "configuration_mode": "ge-ef-cr",
        "execution_mode": None,
    }
    assert segment.steps[0].task_names == ["CheckRabi", "CheckT1"]
    assert [step.index for step in segment.steps] == [2, 3, 4, 5]
    assert [step.kind for step in segment.steps] == [
        "calibration",
        "calibration",
        "filter",
        "calibration",
    ]
    condition = segment.steps[2].condition
    assert condition is not None
    assert condition.model_dump() == {
        "kind": "metric",
        "source_key": "coherence",
        "source_call_id": "CheckT1",
        "metric": "t1",
        "threshold": 10.0,
    }
    assert segment.steps[2].filter_result is None
    assert all(s.execution_id is None for s in overview.segments)
    assert [(e.from_key, e.to_key, e.reason, e.is_global_barrier) for e in overview.edges] == [
        ("configure_all", "rabi", "hardware_mode", True),
        ("rabi", "coherence", "order", False),
        ("coherence", "filter_by_t1", "order", False),
        ("coherence", "filter_by_t1", "conditional", False),
        ("filter_by_t1", "late", "order", False),
    ]


@pytest.mark.parametrize("mode", ["parallel_batch", "simultaneous_spectroscopy"])
def test_a_step_that_batches_the_hardware_is_a_barrier(mode: str) -> None:
    steps = (_one_qubit("a"), _one_qubit("batch", execution_mode=mode), _one_qubit("b"))
    if mode == "simultaneous_spectroscopy":
        steps = (
            _one_qubit("a"),
            _one_qubit("batch", "CheckQubitSpectroscopy", execution_mode=mode),
            _one_qubit("b"),
        )

    overview = _overview(_spec(*steps), [])

    assert [s.barrier_reason for s in overview.segments] == ["none", "hardware_mode", "none"]
    assert overview.segments[1].backend_change is not None
    assert overview.segments[1].backend_change.execution_mode == mode
    assert [(e.reason, e.is_global_barrier) for e in overview.edges] == [
        ("order", True),
        ("hardware_mode", True),
    ]


def test_started_segments_link_their_execution_and_what_it_recorded() -> None:
    selected = [str(q) for q in range(10)]
    plan = {
        "selected_targets": selected,
        "excluded": [
            {"target": "10", "reason": "no frequency"},
            {"target": "11", "reason": "no frequency"},
            {"target": "12", "reason": "bad"},
        ],
        "ordering_groups": [selected[:5], selected[5:]],
        "metadata": {"planner_name": "cr", "direction": "forward"},
    }
    executions = [
        _execution("e0", "completed", step_key="configure_all"),
        _segment_run("e1", "running", *SEGMENT, target_plan={"rabi": plan}),
    ]

    overview = _overview(_spec(), executions)

    assert [(s.execution_id, s.status) for s in overview.segments] == [
        ("e0", "completed"),
        ("e1", "running"),
    ]
    rabi, coherence, *_ = overview.segments[1].steps
    assert coherence.target_plan is None
    assert rabi.target_plan is not None
    assert rabi.target_plan.model_dump() == {
        "planner": "cr",
        "selected_count": 10,
        "sample_selected": selected[:8],
        "excluded_count": 3,
        "excluded_reasons": {"no frequency": 2, "bad": 1},
        "ordering_group_count": 2,
        "directionality": "forward",
        # The run records no batch hints: missing, not none given.
        "batch_hint_count": None,
        "sample_batch_hints": [],
    }


def _decided(
    kept: int, excluded: int, pending: int = 0, source: str = "coherence"
) -> dict[str, Any]:
    qids = [str(q) for q in range(kept + excluded + pending)]
    return {
        "condition": "metric",
        "source_step": source,
        "metric": "t1",
        "threshold": 10.0,
        "input_qids": qids,
        "eligible_qids": qids[:kept],
        "excluded": [
            {"target": q, "reason": "metric t1 = 5.0 < threshold 10.0"}
            for q in qids[kept : kept + excluded]
        ],
        "pending_qids": qids[kept + excluded :],
    }


def test_a_filter_shows_what_it_decided_and_the_segment_what_it_never_ran() -> None:
    execution = _segment_run(
        "e1",
        "completed",
        *SEGMENT,
        filter_results={"filter_by_t1": _decided(3, 10, 1)},
        runtime={
            "status_counts": {"succeeded": 20, "failed": 1, "skipped": 13},
            "excluded_ops": 11,
        },
    )

    segment = _overview(
        _spec(), [execution], _tasks("e1", rabi="completed", coherence="completed")
    ).segments[1]

    decided = segment.steps[2]
    assert (decided.kind, decided.status, decided.task_total) == ("filter", "completed", 0)
    result = decided.filter_result
    assert result is not None
    assert result.model_dump(exclude={"excluded"}) == {
        "input_count": 14,
        "eligible_count": 3,
        "excluded_count": 10,
        "pending_count": 1,
    }
    assert [entry.target for entry in result.excluded] == [str(q) for q in range(3, 11)]
    assert result.excluded[0].reason == "metric t1 = 5.0 < threshold 10.0"
    assert segment.skipped_runs is not None
    assert segment.skipped_runs.model_dump() == {"excluded": 11, "after_failure": 2}


@pytest.mark.parametrize("raw", ["text", {"filter_by_t1": "text"}, {"filter_by_t1": {}}, None])
def test_an_unreadable_filter_result_is_left_out(raw: object) -> None:
    execution = _segment_run("e1", "completed", *SEGMENT, filter_results=raw, runtime="text")

    segment = _overview(_spec(), [execution]).segments[1]

    assert segment.steps[2].filter_result is None
    assert segment.skipped_runs is None


@pytest.mark.parametrize(
    ("status", "tasks", "expected"),
    [
        ("scheduled", "", ["pending", "pending", "pending"]),
        ("running", "", ["pending", "pending", "pending"]),
        ("running", "completed running", ["running", "running", "running"]),
        ("cancelling", "completed running", ["cancelling", "cancelling", "cancelling"]),
        # Neither waits for a success, only for an end.
        ("failed", "completed failed", ["failed", "completed", "completed"]),
        ("cancelled", "completed cancelled", ["cancelled", "skipped", "skipped"]),
    ],
)
def test_filters_and_barriers_have_the_status_of_their_segment(
    status: str, tasks: str, expected: list[str]
) -> None:
    spec = _spec(_one_qubit("rabi"), BARRIER, {"type": "FilterByStatus"}, _one_qubit("late"))
    # An Execution holds its filters' decisions once its steps ended.
    decided = {"filter_by_status": _decided(1, 1, source="rabi")} if status == "failed" else {}
    execution = _segment_run(
        "e1", status, "rabi", "barrier", "filter_by_status", "late", filter_results=decided
    )

    [segment] = _overview(spec, [execution], _tasks("e1", rabi=tasks)).segments

    assert [step.status for step in segment.steps[:3]] == expected


@pytest.mark.parametrize(
    ("status", "late", "expected"),
    [
        ("completed", "completed", "completed"),
        ("failed", "failed", "completed"),
        ("running", "running", "running"),
        # Nothing shows that any target got there.
        ("completed", "skipped", "skipped"),
        ("running", "", "pending"),
    ],
)
def test_a_barrier_a_later_step_ran_after_was_passed(status: str, late: str, expected: str) -> None:
    """The filter leaves no pair to run, so the step right before the barrier ran nothing."""
    pairs = _two_qubit("pairs", rounds=[[["0", "1"]]])
    spec = _spec(_one_qubit("rabi"), FILTER_RABI, pairs, BARRIER, _one_qubit("late"))
    keys = ("rabi", "filter_by_status", "pairs", "barrier", "late")
    decided = {"filter_by_status": _decided(1, 1, source="rabi")}
    execution = _segment_run("e1", status, *keys, filter_results=decided)

    tasks = _tasks("e1", rabi="completed failed", late=late)
    [segment] = _overview(spec, [execution], tasks).segments

    *_, pair_step, barrier, _ = segment.steps
    assert pair_step.status == ("pending" if status == "running" else "skipped")
    assert barrier.status == expected


@pytest.mark.parametrize(
    ("status", "after", "expected"),
    [
        ("completed", _decided(1, 0), "completed"),
        ("completed", _decided(0, 1), "completed"),
        ("completed", _decided(1, 0, 1), "completed"),
        ("cancelled", _decided(1, 0), "completed"),
        # The run ended before the filter could decide, or left it nobody to decide on.
        ("cancelled", _decided(0, 0, 2), "skipped"),
        ("failed", _decided(0, 0, 2), "skipped"),
        ("completed", _decided(0, 0), "skipped"),
        ("cancelled", None, "skipped"),
        ("running", None, "pending"),
    ],
)
def test_a_barrier_a_later_filter_decided_after_was_passed(
    status: str, after: dict[str, Any] | None, expected: str
) -> None:
    """Nothing runs a task next to the barrier: no pair is left before it, and only a filter
    comes after it."""
    pairs = _two_qubit("pairs", target_planner="identity")
    rabi = _one_qubit("rabi", execution_mode="auto")
    spec = _spec(rabi, FILTER_RABI, pairs, BARRIER, FILTER_RABI)
    first, last = (s.key for s in _overview(spec, []).segments[0].steps if s.kind == "filter")
    decided = {first: _decided(1, 1), **({last: after} if after is not None else {})}
    execution = _segment_run(
        "e1", status, "rabi", first, "pairs", "barrier", last, filter_results=decided
    )

    [segment] = _overview(spec, [execution], _tasks("e1", rabi="completed completed")).segments

    assert {step.key: step.status for step in segment.steps}["barrier"] == expected


def test_an_explicit_barrier_makes_every_target_wait_within_a_segment() -> None:
    spec = _spec(_one_qubit("rabi"), BARRIER, {"type": "FilterByStatus"}, _one_qubit("late"))

    overview = _overview(spec, [])

    [segment] = overview.segments
    assert (segment.barrier_reason, segment.boundary) == ("none", None)
    assert [step.barrier_mode for step in segment.steps] == ["none", "explicit", "none", "none"]
    assert [(e.from_key, e.to_key, e.reason, e.is_global_barrier) for e in overview.edges] == [
        ("rabi", "barrier", "explicit_barrier", True),
        ("barrier", "filter_by_status", "explicit_barrier", True),
        ("rabi", "filter_by_status", "conditional", False),
        ("filter_by_status", "late", "order", False),
    ]


PAIRS = [_one_qubit("rabi"), {"type": "FilterByStatus"}, _two_qubit(target_planner="cr")]


def test_a_step_that_picks_its_couplings_late_starts_a_segment() -> None:
    overview = _overview(_spec(*PAIRS), [])

    assert [(s.segment_id, s.kind, s.boundary, len(s.steps)) for s in overview.segments] == [
        ("segment-1", "calibration", None, 2),
        ("segment-2", "calibration", "planning", 1),
    ]
    last = overview.edges[-1]
    assert (last.from_key, last.to_key) == ("filter_by_status", "pairs")
    assert (last.reason, last.is_global_barrier) == ("planning", True)


@pytest.mark.parametrize(
    "fields",
    [
        {"target_planner": "identity"},
        {"targets_from": "first"},
        {"execution_mode": "manual", "rounds": [[["0", "1"]]]},
    ],
)
def test_couplings_known_beforehand_start_no_segment(fields: dict[str, Any]) -> None:
    first = _one_qubit("rabi", execution_mode="auto")
    steps = [first, _two_qubit("first", target_planner="identity"), _two_qubit(**fields)]

    assert len(_overview(_spec(*steps), []).segments) == 1


@pytest.mark.parametrize(
    ("backend", "steps", "boundary"),
    [
        ("qubex", [_two_qubit()], "planning"),
        ("qubex_emulator", [_two_qubit()], None),
        ("nowhere", [_two_qubit()], None),
        ("qubex", [_two_qubit(execution_mode="manual", rounds=[[["0", "1"]]])], None),
        (
            "qubex",
            [_two_qubit("first", target_planner="identity"), _two_qubit(targets_from="first")],
            None,
        ),
    ],
)
def test_a_step_without_a_scheduler_waits_as_its_backend_s_planner_does(
    backend: str, steps: list[dict[str, Any]], boundary: str | None
) -> None:
    overview = _overview(_spec(_one_qubit("rabi"), *steps), [], backend_name=backend)

    boundaries = [segment.boundary for segment in overview.segments]
    assert boundaries == ([None] if boundary is None else [None, boundary])


def test_a_cr_schedule_before_it_leaves_an_unnamed_planner_nothing_to_pick() -> None:
    spec = _spec({"type": "GenerateCRSchedule"}, _one_qubit("rabi"), _two_qubit())

    overview = _overview(spec, [], backend_name="qubex")

    assert {segment.boundary for segment in overview.segments} == {None}


def test_the_executions_show_a_split_the_spec_could_not_tell() -> None:
    # The step names no scheduler, so whether it splits the run is its backend's choice.
    spec = _spec(_one_qubit("rabi", execution_mode="auto"), PAIRS[1], _two_qubit())

    first = _segment_run("e1", "completed", "rabi", "filter_by_status")
    split = _overview(spec, [first, _segment_run("e2", "running", "pairs")])
    whole = _overview(spec, [_segment_run("e1", "running", "rabi", "filter_by_status", "pairs")])

    assert len(_overview(spec, []).segments) == 1
    assert [(s.execution_id, s.boundary) for s in split.segments] == [
        ("e1", None),
        ("e2", "planning"),
    ]
    assert split.edges[-1].reason == "planning"
    assert [(s.execution_id, s.boundary) for s in whole.segments] == [("e1", None)]


def test_a_step_with_another_scheduling_policy_starts_a_segment() -> None:
    spec = _spec(
        {"type": "BringUp", "step_id": "up", "scheduling_policy": "mux_first"},
        _one_qubit("rabi", scheduling_policy="round"),
        {"type": "FilterByStatus"},
        _one_qubit("ramsey", execution_mode="auto", scheduling_policy="round"),
        _two_qubit(target_planner="qubex-cr"),
    )

    overview = _overview(spec, [])

    shown = [(s.boundary, s.scheduling_policy, len(s.steps)) for s in overview.segments]
    assert shown == [
        (None, "mux_first", 1),
        ("policy", "round", 3),
        ("planning", "wavefront", 1),
    ]
    assert [(e.reason, e.is_global_barrier) for e in overview.edges if e.to_key == "rabi"] == [
        ("policy", True)
    ]


def test_an_execution_says_why_it_was_split_and_what_ordered_it() -> None:
    """What a run recorded wins over what its spec says now."""
    spec = _spec(_one_qubit("rabi", scheduling_policy="round"), _two_qubit())
    first = _segment_run("e1", "completed", "rabi", scheduling_policy="round")
    second = _segment_run("e2", "running", "pairs", scheduling_policy="wavefront")

    [_, unrecorded] = _overview(spec, [first, second]).segments
    second.note["segment"]["boundary"] = "planning"
    [_, recorded] = _overview(spec, [first, second]).segments
    # Before policies had names, every step of these shared one Execution.
    [legacy] = _overview(spec, [_segment_run("e1", "completed", "rabi", "pairs")]).segments

    assert (unrecorded.boundary, unrecorded.scheduling_policy) == ("policy", "wavefront")
    assert recorded.boundary == "planning"
    assert (legacy.boundary, legacy.scheduling_policy) == (None, None)


def test_a_barrier_no_execution_names_is_passed_with_the_run() -> None:
    spec = _spec(
        CONFIGURE, BARRIER, {"type": "ConfigureAll", "step_id": "again"}, _one_qubit("rabi")
    )
    first = _execution("e0", "completed", step_key="configure_all")

    def barrier(executions: list[Any], **kwargs: Any) -> Any:
        segments = _overview(spec, executions, **kwargs).segments
        assert [s.barrier_reason for s in segments] == [
            "hardware_mode",
            "explicit",
            "hardware_mode",
            "none",
        ]
        assert segments[3].segment_id == "segment-1"
        return segments[1]

    assert (barrier([]).segment_id, barrier([]).status) == ("barrier", "pending")
    assert (barrier([first]).status, barrier([first]).execution_id) == ("completed", None)
    assert barrier([first]).steps[0].status == "completed"
    failed = _execution("e0", "failed", step_key="configure_all")
    assert barrier([failed], ended=True).status == "skipped"


def test_recorded_batch_hints_are_counted_once_each() -> None:
    plan = {"selected_targets": ["0", "1", "2"], "batch_hints": {"0": "a", "1": "a", "2": "b"}}
    execution = _segment_run("e1", "running", "rabi", target_plan={"rabi": plan})

    [segment] = _overview(_spec(_one_qubit("rabi")), [execution]).segments

    view = segment.steps[0].target_plan
    assert view is not None
    assert (view.batch_hint_count, view.sample_batch_hints) == (2, ["a", "b"])


@pytest.mark.parametrize("plan", ["text", {"selected_targets": 3}, {}, None])
def test_an_unreadable_target_plan_is_left_out(plan: object) -> None:
    execution = _segment_run("e1", "running", "rabi", target_plan={"rabi": plan})

    [segment] = _overview(_spec(_one_qubit("rabi")), [execution]).segments

    assert segment.steps[0].target_plan is None


def test_a_step_reads_only_its_own_tasks_and_never_the_segments_status() -> None:
    execution = _segment_run("e1", "running", "rabi", "coherence")

    segment = _overview(_spec(), [execution], _tasks("e1", rabi="completed failed")).segments[1]

    assert segment.status == "running"
    rabi, coherence, *_ = segment.steps
    assert (rabi.status, rabi.task_total, rabi.task_completed, rabi.task_failed) == (
        "running",
        2,
        1,
        1,
    )
    assert (coherence.status, coherence.task_total) == ("pending", 0)

    execution.status = "failed"
    segment = _overview(
        _spec(), [execution], _tasks("e1", rabi="completed completed", coherence="failed")
    ).segments[1]
    assert [step.status for step in segment.steps[:2]] == ["completed", "failed"]


@pytest.mark.parametrize(
    ("tasks", "expected"),
    [
        ("completed failed", "failed"),
        ("completed cancelled", "cancelled"),
        ("skipped skipped", "skipped"),
        ("completed running", "failed"),
    ],
)
def test_a_barrier_that_measures_reads_every_task_of_its_execution(
    tasks: str, expected: str
) -> None:
    execution = _execution("e0", "completed", step_key="configure_all")

    segment = _overview(_spec(), [execution], _tasks("e0", anything=tasks)).segments[0]

    # The Execution completed, but its step did not.
    assert segment.status == "completed"
    assert (segment.steps[0].status, segment.steps[0].task_total) == (expected, 2)


def test_an_ended_run_skipped_what_it_never_reached() -> None:
    execution = _segment_run("e1", "failed", "rabi", "filter_by_status")

    overview = _overview(_spec(*PAIRS), [execution], ended=True)

    assert [s.status for s in overview.segments] == ["failed", "skipped"]
    assert [step.status for step in overview.segments[0].steps] == ["skipped", "skipped"]
    assert overview.segments[1].steps[0].status == "skipped"


def test_the_row_created_at_dispatch_is_the_first_segments() -> None:
    dispatched = _execution("e0", "scheduled", flow_run_id="f")

    overview = _overview(_spec(), [dispatched], first_execution_id="e0")

    assert [(s.execution_id, s.status) for s in overview.segments[:2]] == [
        ("e0", "scheduled"),
        (None, "pending"),
    ]
    assert overview.segments[0].steps[0].status == "pending"


def test_a_bring_up_that_ran_outside_a_segment_is_a_barrier() -> None:
    spec = _spec({"type": "BringUp", "step_id": "up"}, _one_qubit("rabi"))

    planned = _overview(spec, [])
    started = _overview(spec, [_execution("e0", "running", step_key="up")])

    assert [s.segment_id for s in planned.segments] == ["segment-1"]
    assert _shape(started.segments) == [
        ("up", "barrier", "hardware_mode", ["up"], "running"),
        ("segment-1", "calibration", "none", ["rabi"], "pending"),
    ]


@pytest.mark.parametrize(
    "spec",
    [
        None,
        {},
        {"spec_version": 2, "steps": []},
        {**_spec(), "spec_version": 3},
        {**_spec(), "steps": [{"type": "Gone"}]},
        # Recorded by a development build, when target_planner was called scheduler.
        {**_spec(), "steps": [_two_qubit("cr", scheduler="qubex-cr")]},
    ],
    ids=["none", "empty", "older", "previous version", "unknown step", "renamed field"],
)
def test_a_run_without_a_readable_spec_has_no_overview(spec: dict[str, Any] | None) -> None:
    assert build_workflow_overview(spec, [], {}) is None


@pytest.mark.parametrize(
    "note", [{"step_key": "rabi", "step_index": 1}, {"step_index": 1}], ids=["keyed", "indexed"]
)
def test_a_run_recorded_before_segments_has_no_overview(note: dict[str, Any]) -> None:
    executions = [_execution("e1", "completed", **note)]

    assert (
        build_workflow_overview(_spec(_one_qubit("rabi")), executions, {}, first_execution_id="e1")
        is None
    )


def _call(call_id: str, spec: dict[str, Any] | None = None) -> dict[str, Any]:
    note: dict[str, Any] = {"workflow_call_id": call_id}
    return note if spec is None else {**note, "workflow_spec": spec}


def test_a_python_flows_one_call_reads_as_a_launched_run() -> None:
    recorded = [
        _execution("e0", "completed", step_key="configure_all", **_call("a", _spec())),
        _segment_run("e1", "running", "rabi", "coherence", **_call("a")),
    ]
    launched = [
        _execution("e0", "completed", step_key="configure_all"),
        _segment_run("e1", "running", "rabi", "coherence"),
    ]
    tasks = _tasks("e1", rabi="completed running")

    overview = _overview(None, recorded, tasks, backend_name="qubex")

    assert overview == _overview(_spec(), launched, tasks, backend_name="qubex")
    assert {segment.call_index for segment in overview.segments} == {None}


def test_a_stored_spec_wins_over_the_recorded_one() -> None:
    execution = _segment_run("e1", "running", "rabi", **_call("a", _spec(_one_qubit("other"))))

    overview = _overview(_spec(_one_qubit("rabi")), [execution])

    assert [step.key for segment in overview.segments for step in segment.steps] == ["rabi"]


def test_every_call_of_a_python_flow_is_shown_apart() -> None:
    first = _spec(_one_qubit("rabi"), FILTER_RABI, _two_qubit("cr", target_planner="cr"))
    second = _spec(_one_qubit("rabi"), _one_qubit("late"))
    executions = [
        _segment_run("e1", "failed", "rabi", "filter_by_status", **_call("b-first", first)),
        # The second call repeats a step key and the first segment ID.
        _segment_run("e2", "running", "rabi", "late", **_call("a-second", second)),
    ]
    tasks = {**_tasks("e1", rabi="failed"), **_tasks("e2", rabi="running")}

    overview = _overview(None, executions, tasks)

    assert [
        (s.call_index, s.segment_id, s.execution_id, [(x.key, x.status) for x in s.steps])
        for s in overview.segments
    ] == [
        (
            1,
            "call-1:segment-1",
            "e1",
            [("call-1:rabi", "failed"), ("call-1:filter_by_status", "skipped")],
        ),
        # The first call returned without reaching its last step, though the run goes on.
        (1, "call-1:segment-2", None, [("call-1:cr", "skipped")]),
        (2, "call-2:segment-1", "e2", [("call-2:rabi", "running"), ("call-2:late", "pending")]),
    ]
    condition = overview.segments[0].steps[1].condition
    assert condition is not None
    assert condition.source_key == "call-1:rabi"
    assert overview.spec_digest is None
    keys = [step.key for segment in overview.segments for step in segment.steps]
    assert len(keys) == len(set(keys))
    # No edge says how the flow's own code led from one call to the next.
    assert all(e.from_key.split(":")[0] == e.to_key.split(":")[0] for e in overview.edges)
    assert ("call-2:rabi", "call-2:late") in [(e.from_key, e.to_key) for e in overview.edges]


@pytest.mark.parametrize(
    "notes",
    [
        [{}],
        [_call("a")],
        [_call("a", {"spec_version": 2, "steps": []})],
        [_call("a", {"spec_version": 4}), {}],
    ],
    ids=["legacy", "no snapshot", "older spec", "a step of no call"],
)
def test_a_run_that_recorded_no_whole_plan_has_no_overview(notes: list[dict[str, Any]]) -> None:
    executions = [
        _segment_run(f"e{index}", "completed", "rabi", **note) for index, note in enumerate(notes)
    ]

    assert build_workflow_overview(None, executions, {}) is None
