"""Tests for the calibration-pipeline system flow builder."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from qdash.datamodel.calibration_spec import (
    STEP_CATALOG,
    CalibrationSpec,
    CalibrationSpecStep,
    UnsupportedCalibrationSpecError,
    step_calls,
    step_continue_on_failure,
    step_id,
    step_name,
)
from qdash.datamodel.task_call import TaskCall
from qdash.workflow.service.flows import calibration_run_flow
from qdash.workflow.service.flows.calibration_run_flow import (
    parse_dispatched_spec,
    spec_note,
)
from qdash.workflow.service.spec_conversion import build_barrier_step, build_targets
from qdash.workflow.service.spec_runner import calibration_plan
from qdash.workflow.service.steps import (
    BringUp,
    CalibrationStep,
    ConfigureAll,
    FilterByMetric,
    FilterByStatus,
    GenerateCRSchedule,
    OneQubit,
)
from qdash.workflow.service.targets import MuxTargets, QubitTargets

# One instance of every step type the spec allows, with explicit fields.
EVERY_STEP: list[dict[str, object]] = [
    {
        "type": "ConfigureAll",
        "mux_ids": [0],
        "call": {"name": "ConfigureAll", "run": {"configuration_mode": "ge-ef-cr"}},
    },
    {
        "type": "BringUp",
        "tasks": [{"name": "CheckResonatorSpectroscopy"}],
        "continue_on_failure": True,
    },
    {
        "type": "OneQubit",
        "step_id": "check",
        "execution_mode": "parallel_by_mux",
        "tasks": [{"name": "Configure"}, {"name": "CheckT1"}],
    },
    {"type": "FilterByStatus"},
    {"type": "FilterByMetric", "call_id": "CheckT1", "metric": "t1", "threshold": 30.0},
    {
        "type": "OneQubit",
        "step_id": "coh",
        "tasks": [
            {"name": "CheckRamsey", "call_id": "ramsey_coarse", "run": {"detuning": 0.001}},
            {"name": "CheckRamsey", "call_id": "ramsey_fine", "run": {"detuning": 0.0002}},
        ],
        "execution_mode": "sequential",
        "continue_on_failure": True,
    },
    {"type": "GenerateCRSchedule", "max_parallel_ops": 4, "inverse": True},
    {"type": "TwoQubit", "tasks": [{"name": "CheckCrossResonance"}], "max_parallel_ops": 2},
    {
        "type": "TwoQubit",
        "step_id": "zx",
        "tasks": [{"name": "CreateZX90"}],
        "max_parallel_ops": 3,
    },
]


def spec(steps: list[dict[str, Any]], **fields: Any) -> CalibrationSpec:
    return CalibrationSpec.model_validate(
        {"spec_version": 3, "targets": {"qids": ["0"]}, "steps": steps, **fields}
    )


def test_every_catalog_entry_has_a_spec_example() -> None:
    assert {step["type"] for step in EVERY_STEP} == set(STEP_CATALOG)


def test_a_barrier_step_runs_the_calls_and_identity_of_its_spec_step() -> None:
    """The run records the spec's names and calls; the barrier's runtime step must run them."""
    parsed = spec([{**step, **_hardware_mode(step)} for step in EVERY_STEP])
    built = [(step, build_barrier_step(step)) for step in parsed.steps if step.type != "TwoQubit"]
    assert {type(runtime).__name__ for _, runtime in built} == set(STEP_CATALOG) - {"TwoQubit"}
    for step, runtime in built:
        assert type(runtime).__name__ == step.type
        assert runtime.name == step_name(step)
        if isinstance(runtime, CalibrationStep):
            assert STEP_CATALOG[step.type].kind == "calibration"
            assert runtime.resolved_step_id == step_id(step)
            assert list(runtime.calls()) == step_calls(step)
            assert runtime.continue_on_failure is step_continue_on_failure(step)
        else:
            assert STEP_CATALOG[step.type].kind == "transform"


def _hardware_mode(step: dict[str, object]) -> dict[str, object]:
    return {"execution_mode": "parallel_batch"} if step["type"] == "OneQubit" else {}


def test_fields_reach_the_barrier_steps() -> None:
    parsed = spec(
        [
            {"type": "BringUp", "continue_on_failure": True, "execution_mode": "auto"},
            {
                "type": "OneQubit",
                "step_id": "coh",
                "tasks": [
                    {"name": "CheckRamsey", "call_id": "coarse", "run": {"detuning": 0.001}},
                    {"name": "CheckRamsey", "call_id": "fine", "run": {"detuning": 0.0002}},
                ],
                "execution_mode": "parallel_batch",
                "max_parallel_workers": 3,
                "continue_on_failure": True,
            },
            {"type": "FilterByStatus", "step": "coh"},
            {
                "type": "FilterByMetric",
                "step": "coh",
                "call_id": "fine",
                "metric": "t2_star",
                "threshold": 10.0,
            },
            {"type": "GenerateCRSchedule", "max_parallel_ops": 4, "inverse": True},
        ]
    )
    bringup, batch, status, metric, schedule = map(build_barrier_step, parsed.steps)
    assert isinstance(bringup, BringUp)
    # The step runtime runs "auto" as the step's default mode.
    assert (bringup.continue_on_failure, bringup.execution_mode) == (True, "parallel_by_mux")
    # The step policy reaches the plan the workers run.
    assert bringup.step_calls(MagicMock(plan_digest=None)).continue_on_failure
    assert isinstance(batch, OneQubit)
    assert (batch.step_id, batch.execution_mode, batch.max_parallel_workers) == (
        "coh",
        "parallel_batch",
        3,
    )
    assert batch.continue_on_failure is True
    assert [(call.call_id, call.run) for call in batch.tasks] == [
        ("coarse", {"detuning": {"value": 0.001}}),
        ("fine", {"detuning": {"value": 0.0002}}),
    ]
    assert isinstance(status, FilterByStatus)
    assert (status.step, status.call_id) == ("coh", None)
    assert isinstance(metric, FilterByMetric)
    assert (metric.step, metric.call_id, metric.metric, metric.threshold) == (
        "coh",
        "fine",
        "t2_star",
        10.0,
    )
    assert isinstance(schedule, GenerateCRSchedule)
    assert (schedule.max_parallel_ops, schedule.inverse) == (4, True)


@pytest.mark.parametrize(
    "step",
    [
        {"type": "TwoQubit", "tasks": [{"name": "CheckCrossResonance"}]},
        {"type": "OneQubit", "tasks": [{"name": "CheckRabi"}]},
        {"type": "OneQubit", "tasks": [{"name": "CheckRabi"}], "rounds": [["0"]]},
    ],
    ids=["two_qubit", "one_qubit", "manual_one_qubit"],
)
def test_a_step_the_scheduler_runs_has_no_runtime_step(step: dict[str, Any]) -> None:
    [parsed] = spec([step]).steps
    with pytest.raises(ValueError, match="the scheduler runs this step itself"):
        build_barrier_step(parsed)


def test_filter_without_step_needs_an_earlier_one_qubit_or_bringup_step() -> None:
    rabi = {"type": "OneQubit", "tasks": [{"name": "CheckRabi"}]}
    with pytest.raises(ValueError, match="none runs before it"):
        spec([{"type": "FilterByStatus"}, rabi])
    with pytest.raises(ValueError, match="set call_id"):
        spec([rabi, {"type": "FilterByMetric", "metric": "x90_fidelity", "threshold": 0.9}])
    # BringUp derives step-level metrics, so a filter after it may read one without call_id.
    spec(
        [
            {"type": "BringUp"},
            {"type": "FilterByMetric", "metric": "qubit_frequency", "threshold": 0.0},
        ]
    )


def test_one_qubit_and_two_qubit_steps_need_tasks() -> None:
    for kind in ("OneQubit", "TwoQubit"):
        with pytest.raises(ValueError, match="at least 1 item"):
            spec([{"type": kind, "tasks": []}])
    with pytest.raises(ValueError, match="at least one TaskCall"):
        OneQubit(tasks=[])


@pytest.mark.parametrize(
    "raw_spec",
    [
        {
            "targets": {"qids": ["0"]},
            "steps": [{"type": "CustomOneQubit", "tasks": ["CheckRabi", "CheckRabi"]}],
        },
        {"spec_version": 2, "targets": {"qids": ["0"]}, "steps": [{"type": "OneQubitCheck"}]},
        {
            "spec_version": 3,
            "targets": {"qids": ["0"]},
            "steps": [{"type": "TwoQubitCalibration"}],
        },
    ],
)
def test_queued_older_spec_is_refused_at_the_flow_boundary(raw_spec: dict[str, Any]) -> None:
    logger = MagicMock()
    with pytest.raises(UnsupportedCalibrationSpecError, match="QDash does not convert older specs"):
        parse_dispatched_spec(raw_spec, logger)
    logger.warning.assert_called_once()


def test_version_3_spec_is_parsed_as_given() -> None:
    logger = MagicMock()
    raw = {
        "spec_version": 3,
        "targets": {"qids": ["0"]},
        "steps": [{"type": "OneQubit", "tasks": [{"name": "CheckRabi"}]}],
    }
    parsed = parse_dispatched_spec(raw, logger)
    assert parsed.spec_version == 3
    assert [call.call_id for call in step_calls(parsed.steps[0])] == ["CheckRabi"]
    logger.warning.assert_not_called()


def test_configure_all_call_reaches_the_plan_and_the_task(monkeypatch: Any) -> None:
    """A spec ConfigureAll call runs with its settings; the targets' MUXes replace run.mux_ids."""
    from qdash.workflow.service.steps import StepContext

    call = {"name": "ConfigureAll", "run": {"configuration_mode": "ge-ef-cr", "mux_ids": [9]}}
    parsed = CalibrationSpec.model_validate(
        {
            "spec_version": 3,
            "targets": {"mux_ids": [2, 3]},
            "steps": [{"type": "ConfigureAll", "call": call}],
        }
    )
    built = build_barrier_step(parsed.steps[0])
    assert isinstance(built, ConfigureAll)
    assert list(built.calls()) == step_calls(parsed.steps[0])

    session = MagicMock()
    session._initialized = True
    session.task_parameters = {}
    session.default_run_parameters = {}
    plan = calibration_plan(session, parsed)
    assert plan["steps"][0]["calls"] == [
        {
            "name": "ConfigureAll",
            "call_id": "ConfigureAll",
            "run": {"configuration_mode": {"value": "ge-ef-cr"}, "mux_ids": {"value": [9]}},
        }
    ]
    session.plan_digest = plan["digest"]

    monkeypatch.setattr("qdash.workflow.service.steps.box_setup.get_run_logger", MagicMock)
    built.execute(session, build_targets(parsed), StepContext())
    _, kwargs = session.execute_task.call_args
    assert kwargs["parameters"]["run"] == {
        "configuration_mode": {"value": "ge-ef-cr"},
        "mux_ids": {"value": [2, 3]},
    }
    invocation = kwargs["invocation"]
    assert (invocation.step_id, invocation.call_id, invocation.plan_digest) == (
        "configure_all",
        "ConfigureAll",
        plan["digest"],
    )


def test_configure_all_without_call_builds_the_default_call() -> None:
    parsed = spec([{"type": "ConfigureAll", "mux_ids": [1]}])
    built = build_barrier_step(parsed.steps[0])
    assert isinstance(built, ConfigureAll)
    assert (built.mux_ids, built.call) == ([1], None)
    assert built.calls() == (TaskCall(name="ConfigureAll", call_id="ConfigureAll"),)


def test_targets_map_to_target_classes() -> None:
    one_qubit = {"type": "OneQubit", "tasks": [{"name": "CheckRabi"}]}
    qubits = CalibrationSpec.model_validate(
        {"spec_version": 3, "targets": {"qids": ["0", "1"]}, "steps": [one_qubit]}
    )
    assert build_targets(qubits) == QubitTargets(qids=["0", "1"])
    muxes = CalibrationSpec.model_validate(
        {
            "spec_version": 3,
            "targets": {"mux_ids": [0, 1], "exclude_qids": ["5"]},
            "steps": [one_qubit],
        }
    )
    assert build_targets(muxes) == MuxTargets(mux_ids=[0, 1], exclude_qids=["5"])


def test_unknown_step_object_is_refused() -> None:
    class Rogue:
        type = "Rogue"

    with pytest.raises(ValueError, match="Rogue"):
        build_barrier_step(Rogue())  # ty: ignore[invalid-argument-type]


def test_spec_step_type_alias_is_the_union() -> None:
    # Guard against the union silently dropping a member.
    assert len(CalibrationSpecStep.__args__[0].__args__) == len(STEP_CATALOG)


def test_pipeline_note_lists_the_plan_with_step_kinds() -> None:
    parsed = spec(
        [
            {"type": "OneQubit", "step_id": "one_qubit_check", "tasks": [{"name": "CheckRabi"}]},
            {"type": "FilterByStatus"},
            {"type": "OneQubit", "step_id": "coherence", "tasks": [{"name": "CheckT1"}]},
        ],
        name="coarse-then-coherence",
    )
    note = spec_note(parsed)
    assert note == {
        "pipeline": {
            "name": "coarse-then-coherence",
            "spec_version": 3,
            "spec_digest": parsed.plan_digest(),
            "records_transform_steps": True,
            "steps": [
                {
                    "index": 1,
                    "name": "one_qubit_check",
                    "step_id": "one_qubit_check",
                    "type": "OneQubit",
                    "kind": "calibration",
                },
                {
                    "index": 2,
                    "name": "filter_by_status",
                    "step_id": None,
                    "type": "FilterByStatus",
                    "kind": "transform",
                },
                {
                    "index": 3,
                    "name": "coherence",
                    "step_id": "coherence",
                    "type": "OneQubit",
                    "kind": "calibration",
                },
            ],
        }
    }


def _run_flow(
    monkeypatch: pytest.MonkeyPatch, raw_spec: dict[str, Any], **kwargs: Any
) -> dict[str, Any]:
    """Run the pipeline flow body with its context, settings and run captured."""
    captured: dict[str, Any] = {}
    monkeypatch.setattr(calibration_run_flow, "get_run_logger", MagicMock)
    monkeypatch.setattr(calibration_run_flow, "resolve_calib_context", MagicMock())

    def settings(context: Any, **fields: Any) -> dict[str, Any]:
        captured.update(fields)
        return fields

    monkeypatch.setattr(calibration_run_flow, "workflow_settings", settings)
    monkeypatch.setattr(
        calibration_run_flow,
        "run_spec_calibration_with_runtime",
        MagicMock(return_value=({}, None)),
    )
    # The test suite stubs Prefect's decorator; ``fn`` is the body under real Prefect.
    body = getattr(calibration_run_flow.calibration_run, "fn", calibration_run_flow.calibration_run)
    body(username="alice", chip_id="chip-1", spec=raw_spec, **kwargs)
    return captured


def _raw_spec(**fields: Any) -> dict[str, Any]:
    return {
        "spec_version": 3,
        "targets": {"qids": ["0"]},
        "steps": [{"type": "OneQubit", "step_id": "t1", "tasks": [{"name": "CheckT1"}]}],
        **fields,
    }


def test_unnamed_flow_run_stays_unnamed_and_adds_no_pipeline_tag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a name each step's execution is named after the step alone."""
    captured = _run_flow(monkeypatch, _raw_spec())
    assert captured["flow_name"] is None
    assert captured["tags"] == []
    assert captured["note"]["pipeline"]["name"] is None


def test_named_flow_run_keeps_the_name_and_the_callers_tags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A given name, even 'pipeline', and the caller's own tags are passed on as given."""
    captured = _run_flow(
        monkeypatch,
        _raw_spec(name="pipeline", tags=["nightly"]),
        flow_name="pipeline",
        tags=["pipeline"],
    )
    assert captured["flow_name"] == "pipeline"
    assert captured["tags"] == ["nightly", "pipeline"]


def test_queued_spec_with_the_former_default_name_keeps_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A run queued before names became optional carries name 'pipeline' explicitly."""
    captured = _run_flow(
        monkeypatch, _raw_spec(name="pipeline"), flow_name="pipeline", tags=["pipeline"]
    )
    assert captured["flow_name"] == "pipeline"
    assert captured["tags"] == ["pipeline"]
