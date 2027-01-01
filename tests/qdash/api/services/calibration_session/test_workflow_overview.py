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
            "spec_version": 3,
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
        ("segment-1", "calibration", "none", ["rabi", "coherence"], "pending"),
        ("filter_by_t1", "barrier", "transform", ["filter_by_t1"], "pending"),
        ("segment-2", "calibration", "none", ["late"], "pending"),
    ]
    assert overview.spec_digest == CalibrationSpec.model_validate(_spec()).plan_digest()
    configure, segment = overview.segments[:2]
    assert configure.backend_change is not None
    assert configure.backend_change.model_dump() == {
        "backend": "qubex",
        "configuration_mode": "ge-ef-cr",
        "execution_mode": None,
    }
    assert segment.steps[0].task_names == ["CheckRabi", "CheckT1"]
    assert [step.index for step in segment.steps] == [2, 3]
    assert all(s.execution_id is None for s in overview.segments)
    assert [(e.from_key, e.to_key, e.reason, e.is_global_barrier) for e in overview.edges] == [
        ("configure_all", "rabi", "hardware_mode", True),
        ("rabi", "coherence", "order", False),
        ("coherence", "filter_by_t1", "order", True),
        ("coherence", "filter_by_t1", "transform_input", True),
        ("filter_by_t1", "late", "order", True),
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
        _segment_run("e1", "completed", "rabi", "coherence", target_plan={"rabi": plan}),
        _execution(
            "e2",
            "completed",
            step_key="filter_by_t1",
            transform_result={
                "kind": "filter",
                "input_qids": ["0", "1", "2"],
                "output_qids": ["1"],
                "criteria": "t1 >= 10",
            },
        ),
        _segment_run("e3", "running", "late"),
    ]

    overview = _overview(_spec(), executions)

    assert [(s.execution_id, s.status) for s in overview.segments] == [
        ("e0", "completed"),
        ("e1", "completed"),
        ("e2", "completed"),
        ("e3", "running"),
    ]
    rabi, coherence = overview.segments[1].steps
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
    delta = overview.segments[2].filter_delta
    assert delta is not None
    assert delta.model_dump() == {
        "before_count": 3,
        "after_count": 1,
        "removed_count": 2,
        "summary": "t1 >= 10",
    }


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
    rabi, coherence = segment.steps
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
    assert [step.status for step in segment.steps] == ["completed", "failed"]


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
    execution = _segment_run("e1", "failed", "rabi", "coherence")

    overview = _overview(_spec(), [execution], ended=True)

    assert [s.status for s in overview.segments] == ["skipped", "failed", "skipped", "skipped"]
    assert [step.status for step in overview.segments[1].steps] == ["skipped", "skipped"]
    assert overview.segments[3].steps[0].status == "skipped"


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
        {**_spec(), "steps": [{"type": "Gone"}]},
    ],
    ids=["none", "empty", "older", "unknown step"],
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
    first = _spec(_one_qubit("rabi"), _one_qubit("coherence", "CheckT1"), FILTER)
    second = _spec(_one_qubit("rabi"), _one_qubit("late"))
    executions = [
        _segment_run("e1", "failed", "rabi", "coherence", **_call("b-first", first)),
        # The second call repeats a step key and the first segment ID.
        _segment_run("e2", "running", "rabi", "late", **_call("a-second", second)),
    ]
    tasks = {**_tasks("e1", rabi="completed", coherence="failed"), **_tasks("e2", rabi="running")}

    overview = _overview(None, executions, tasks)

    assert [
        (s.call_index, s.segment_id, s.execution_id, [(x.key, x.status) for x in s.steps])
        for s in overview.segments
    ] == [
        (
            1,
            "call-1:segment-1",
            "e1",
            [("call-1:rabi", "completed"), ("call-1:coherence", "failed")],
        ),
        # The first call returned without reaching its filter, though the run goes on.
        (1, "call-1:filter_by_t1", None, [("call-1:filter_by_t1", "skipped")]),
        (2, "call-2:segment-1", "e2", [("call-2:rabi", "running"), ("call-2:late", "pending")]),
    ]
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
        [_call("a", {"spec_version": 3}), {}],
    ],
    ids=["legacy", "no snapshot", "older spec", "a step of no call"],
)
def test_a_run_that_recorded_no_whole_plan_has_no_overview(notes: list[dict[str, Any]]) -> None:
    executions = [
        _segment_run(f"e{index}", "completed", "rabi", **note) for index, note in enumerate(notes)
    ]

    assert build_workflow_overview(None, executions, {}) is None
