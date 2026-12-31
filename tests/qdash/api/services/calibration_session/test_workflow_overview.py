"""A run's planned workflow, built from its stored spec and its executions."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from qdash.api.schemas.execution import RunProgress, RunStepProgress
from qdash.api.services.calibration_session.workflow_overview import build_workflow_overview
from qdash.datamodel.calibration_spec import CalibrationSpec
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument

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


def _overview(*args: Any, **kwargs: Any) -> WorkflowRunOverview:
    overview = build_workflow_overview(*args, **kwargs)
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


def test_steps_keep_their_own_status_within_a_segment() -> None:
    steps = [
        RunStepProgress(index=2, name="rabi", key="rabi", status="completed", execution_id="e1"),
        RunStepProgress(
            index=3, name="coherence", key="coherence", status="pending", execution_id="e1"
        ),
    ]
    progress = RunProgress(
        name="night", flow_run_id="f", root_execution_id="e1", status="running", steps=steps
    )
    execution = _segment_run("e1", "running", "rabi", "coherence")

    overview = _overview(_spec(), [execution], run_progress=progress)

    assert [step.status for step in overview.segments[1].steps] == ["completed", "pending"]


def test_progress_read_from_another_execution_is_ignored() -> None:
    steps = [
        RunStepProgress(
            index=2, name="rabi", key="rabi", status="completed", execution_id="another-runs"
        )
    ]
    progress = RunProgress(
        name="night", flow_run_id="f", root_execution_id="e1", status="running", steps=steps
    )
    execution = _segment_run("e1", "running", "rabi", "coherence")

    overview = _overview(_spec(), [execution], run_progress=progress)

    assert overview.segments[1].steps[0].status == "running"


def test_an_ended_run_skipped_what_it_never_reached() -> None:
    execution = _segment_run("e1", "failed", "rabi", "coherence")

    overview = _overview(_spec(), [execution], ended=True)

    assert [s.status for s in overview.segments] == ["skipped", "failed", "skipped", "skipped"]
    assert overview.segments[3].steps[0].status == "skipped"


def test_the_row_created_at_dispatch_is_the_first_segments() -> None:
    dispatched = _execution("e0", "scheduled", flow_run_id="f")

    overview = _overview(_spec(), [dispatched], first_execution_id="e0")

    assert [(s.execution_id, s.status) for s in overview.segments[:2]] == [
        ("e0", "scheduled"),
        (None, "pending"),
    ]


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
    assert build_workflow_overview(spec, []) is None


@pytest.mark.parametrize(
    "note", [{"step_key": "rabi", "step_index": 1}, {"step_index": 1}], ids=["keyed", "indexed"]
)
def test_a_run_recorded_before_segments_has_no_overview(note: dict[str, Any]) -> None:
    executions = [_execution("e1", "completed", **note)]

    assert (
        build_workflow_overview(_spec(_one_qubit("rabi")), executions, first_execution_id="e1")
        is None
    )
