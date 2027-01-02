"""Strict authoring models: local validation and the JSON the helpers send."""

from __future__ import annotations

import json
from enum import StrEnum
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, RootModel, ValidationError
from test_sdk_session import CHIP, Server, execute_body

from qdash.sdk._generated import _authoring
from qdash.sdk.calibration_spec import (
    CalibrationSpec,
    OneQubit,
    OneQubitStep,
    QubitTargets,
    TaskCall,
)
from qdash.sdk.dashboard import Dashboard, Script


def test_unknown_fields_are_rejected_at_every_level() -> None:
    with pytest.raises(ValidationError, match="extra"):
        TaskCall(name="CheckT1", updte_calibration_parameters=False)  # ty: ignore[unknown-argument]
    with pytest.raises(ValidationError, match="extra"):
        CalibrationSpec(targets=QubitTargets(["0"]), steps=[{"type": "OneQubit", "taks": []}])
    with pytest.raises(ValidationError, match="extra"):
        CalibrationSpec(targets={"qids": ["0"], "qubits": ["1"]}, steps=[{"type": "BringUp"}])
    with pytest.raises(ValidationError, match="extra"):
        CalibrationSpec.model_validate(
            {"spec_version": 4, "targets": {"qids": ["0"]}, "steps": [], "nmae": "x"}
        )


def test_patterns_constants_and_defaults_are_kept() -> None:
    with pytest.raises(ValidationError, match="pattern"):
        CalibrationSpec(name="has space", targets=QubitTargets(["0"]), steps=[{"type": "BringUp"}])
    for version in (1, 2):
        with pytest.raises(ValidationError, match="spec_version"):
            CalibrationSpec.model_validate(
                {
                    "spec_version": version,
                    "targets": {"qids": ["0"]},
                    "steps": [{"type": "BringUp"}],
                }
            )
    with pytest.raises(ValidationError, match="tasks"):
        CalibrationSpec(targets=QubitTargets(["0"]), steps=[{"type": "OneQubit"}])
    spec = CalibrationSpec(targets=QubitTargets(["0"]), steps=[{"type": "BringUp"}])

    assert spec.spec_version == 4
    # The name is optional: unset it is left out, and a given name is sent as given.
    assert spec.name is None
    assert "name" not in spec.to_spec()
    named = CalibrationSpec(
        name="pipeline", targets=QubitTargets(["0"]), steps=[{"type": "BringUp"}]
    )
    assert named.to_spec()["name"] == "pipeline"
    # An unset step_id is left out; the server defaults it to "one_qubit".
    assert OneQubit(tasks=[TaskCall(name="CheckT1")]).to_spec() == {
        "type": "OneQubit",
        "tasks": [{"name": "CheckT1"}],
    }


def test_explicit_null_is_sent_and_unset_is_omitted() -> None:
    call = TaskCall(name="CheckT1", update_calibration_parameters=None, on_failure="stop")
    spec = CalibrationSpec(targets=QubitTargets(["0"]), steps=[OneQubit(tasks=[call])]).to_spec()

    assert spec["steps"][0]["tasks"] == [
        {"name": "CheckT1", "update_calibration_parameters": None, "on_failure": "stop"}
    ]


def test_dict_steps_become_the_discriminated_union() -> None:
    spec = CalibrationSpec(
        targets={"mux_ids": [0]},
        steps=[
            {"type": "BringUp", "scheduling_policy": "mux_first"},
            {"type": "OneQubit", "tasks": [{"name": "CheckT1"}]},
            {"type": "FilterByStatus"},
        ],
    )

    assert [type(step).__name__ for step in spec.steps] == [
        "BringUpStep",
        "OneQubitStep",
        "FilterByStatusStep",
    ]
    assert isinstance(spec.steps[1], OneQubitStep)
    assert spec.to_spec()["steps"] == [
        {"type": "BringUp", "scheduling_policy": "mux_first"},
        {"type": "OneQubit", "tasks": [{"name": "CheckT1"}]},
        {"type": "FilterByStatus"},
    ]


def test_authoring_models_are_independent_of_the_generated_responses() -> None:
    from qdash.sdk._generated.core.pydantic_utilities import UniversalBaseModel

    assert not issubclass(_authoring.CalibrationSpec, UniversalBaseModel)
    assert _authoring.TaskCall.model_config.get("extra") == "forbid"


def test_execute_sends_the_nested_spec_unchanged() -> None:
    server = Server(
        {("POST", "/calibration-runs/execute"): [httpx.Response(202, json=execute_body())]}
    )
    spec = CalibrationSpec(
        name="nested",
        targets=QubitTargets(["0", "1"]),
        steps=[
            OneQubit(
                step_id="t1",
                tasks=[TaskCall(name="CheckT1", call_id="t1_a", run={"shots": 128})],
            ),
            {"type": "FilterByStatus"},
        ],
        tags=["a"],
    )
    server.session().calibration_runs.execute(spec, chip_id=CHIP, backend_name=None)

    body = json.loads(server.requests[0].content)
    assert body == {"chip_id": CHIP, "spec": spec.to_spec()}
    assert body["spec"]["steps"][0] == {
        "type": "OneQubit",
        "step_id": "t1",
        "tasks": [{"name": "CheckT1", "call_id": "t1_a", "run": {"shots": 128}}],
    }


def test_metric_script_and_dashboard_requests_follow_their_schemas() -> None:
    # Enums and closed objects (additionalProperties: false) are enforced as the schema says.
    with pytest.raises(ValidationError):
        Script(name="s", source="x", visibility="public").create_request()  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValidationError):
        _authoring.DashboardUpdateRequest.model_validate({"name": "d", "visibility": "public"})
    with pytest.raises(ValidationError, match="extra"):
        _authoring.MetricScriptPanelConfig.model_validate(
            {"script_id": "s", "script_revision": 1, "metric_id": "m", "unknown": 1}
        )
    request = Dashboard("d", chip_id="64Qv3").update_request(expected_version=3)

    assert request.model_dump(mode="json", exclude_unset=True) == {
        "name": "d",
        "panels": [],
        "chip_id": "64Qv3",
        "expected_version": 3,
    }


def test_dashboard_create_sends_nested_panels_as_json() -> None:
    created: dict[str, Any] = {
        "dashboard_id": "d-1",
        "project_id": "p",
        "name": "d",
        "description": "",
        "visibility": "private",
        "panels": [],
        "owner_username": "alice",
        "can_edit": True,
        "version": 1,
        "created_at": "2026-11-24T00:00:00Z",
        "updated_at": "2026-11-24T00:00:00Z",
    }
    server = Server({("POST", "/dashboards"): [httpx.Response(200, json=created)]})
    dashboard = Dashboard("d")
    dashboard.add_markdown("# Notes", title="Notes")
    server.session().dashboards.create(dashboard)

    assert json.loads(server.requests[0].content) == {
        "name": "d",
        "panels": [
            {
                "panel_id": "markdown",
                "type": "markdown",
                "title": "Notes",
                "layout": {"x": 0, "y": 0, "w": 12, "h": 2},
                "config": {"content": "# Notes"},
            }
        ],
    }


SEMANTIC_ENUMS = (
    "BringUpStepExecutionMode",
    "OneQubitStepExecutionMode",
    "TwoQubitStepExecutionMode",
    "TaskCallOnFailure",
    "DashboardCreateRequestVisibility",
    "DashboardUpdateRequestVisibility",
    "DashboardPanelModelType",
    "MetricScriptCreateRequestVisibility",
    "MetricScriptUpdateRequestVisibility",
    "MetricScriptPanelConfigView",
    "MetricScriptPanelConfigDirection",
)

ALL_STEPS: list[dict[str, Any]] = [
    {
        "type": "BringUp",
        "step_id": "bring",
        "scheduling_policy": "serial",
        "tasks": [{"name": "CheckT1"}],
        "continue_on_failure": True,
    },
    {
        "type": "OneQubit",
        "step_id": "one",
        "tasks": [
            {
                "name": "CheckT1",
                "call_id": "t1_a",
                "run": {"shots": 1},
                "input": {"x": 1},
                "update_calibration_parameters": None,
                "on_failure": "stop",
            }
        ],
        "execution_mode": "manual",
        "rounds": [["0", "1"]],
    },
    {
        "type": "TwoQubit",
        "step_id": "two",
        "tasks": [{"name": "CheckZX90"}],
        "execution_mode": "manual",
        "rounds": [[["0", "1"], ["2", "3"]]],
        "max_parallel_ops": 5,
    },
    {"type": "FilterByStatus", "step": "one", "call_id": "t1_a"},
    {"type": "FilterByMetric", "step": "one", "call_id": "t1_a", "metric": "t1", "threshold": 10.5},
    {"type": "GenerateCRSchedule", "max_parallel_ops": 7, "inverse": True},
    {"type": "ConfigureAll", "step_id": "cfg", "mux_ids": [0, 1], "call": {"name": "Configure"}},
]
FULL_SPEC: dict[str, Any] = {
    "spec_version": 4,
    "name": "p_1",
    "targets": {"qids": ["0"], "exclude_qids": ["2"]},
    "steps": ALL_STEPS,
    "task_parameters": {"CheckT1": {"run": {"shots": 2}}},
    "default_run_parameters": {"shots": 3},
    "tags": ["a"],
}
_UNSET_CALL = {
    "call_id": None,
    "run": None,
    "input": None,
    "update_calibration_parameters": None,
    "on_failure": None,
}
# The complete JSON of FULL_SPEC, including defaults, as the models produced it before their
# inline types were renamed; renaming a generated type must never change the wire format.
FULL_SPEC_JSON: dict[str, Any] = {
    "spec_version": 4,
    "name": "p_1",
    "targets": {"qids": ["0"], "mux_ids": None, "pairs": None, "exclude_qids": ["2"]},
    "steps": [
        {
            "type": "BringUp",
            "step_id": "bring",
            "tasks": [{"name": "CheckT1", **_UNSET_CALL}],
            "execution_mode": "auto",
            "continue_on_failure": True,
            "max_parallel_workers": None,
            "target_planner": None,
            "target_planner_options": None,
            "scheduling_policy": "serial",
            "batch": None,
            "max_parallel_ops": None,
        },
        {
            "type": "OneQubit",
            "step_id": "one",
            "tasks": [
                {
                    "name": "CheckT1",
                    "call_id": "t1_a",
                    "run": {"shots": 1},
                    "input": {"x": 1},
                    "update_calibration_parameters": None,
                    "on_failure": "stop",
                }
            ],
            "execution_mode": "manual",
            "rounds": [["0", "1"]],
            "continue_on_failure": False,
            "max_parallel_workers": None,
            "target_planner": None,
            "target_planner_options": None,
            "scheduling_policy": None,
            "batch": None,
            "max_parallel_ops": None,
        },
        {
            "type": "TwoQubit",
            "step_id": "two",
            "tasks": [{"name": "CheckZX90", **_UNSET_CALL}],
            "execution_mode": "manual",
            "rounds": [[["0", "1"], ["2", "3"]]],
            "max_parallel_ops": 5,
            "continue_on_failure": False,
            "target_planner": None,
            "target_planner_options": None,
            "scheduling_policy": None,
            "batch": None,
            "targets_from": None,
        },
        {"step": "one", "call_id": "t1_a", "type": "FilterByStatus"},
        {
            "step": "one",
            "call_id": "t1_a",
            "type": "FilterByMetric",
            "metric": "t1",
            "threshold": 10.5,
        },
        {"type": "GenerateCRSchedule", "max_parallel_ops": 7, "inverse": True},
        {
            "type": "ConfigureAll",
            "step_id": "cfg",
            "mux_ids": [0, 1],
            "call": {"name": "Configure", **_UNSET_CALL},
        },
    ],
    "task_parameters": {
        "CheckT1": {"run": {"shots": 2}, "input": None, "update_calibration_parameters": None}
    },
    "default_run_parameters": {"shots": 3},
    "tags": ["a"],
}
PANEL: dict[str, Any] = {
    "panel_id": "p",
    "type": "markdown",
    "title": "t",
    "layout": {"x": 0, "y": 0, "w": 12, "h": 2},
    "config": {"content": "#"},
}
# (model, input, full JSON) for the dashboard and metric script request bodies.
REQUEST_WIRE_CASES: list[tuple[str, dict[str, Any], dict[str, Any]]] = [
    (
        "DashboardCreateRequest",
        {"name": "d"},
        {
            "name": "d",
            "description": "",
            "visibility": "private",
            "chip_id": None,
            "panels": None,
            "template_id": None,
        },
    ),
    (
        "DashboardCreateRequest",
        {
            "name": "d",
            "description": "x",
            "visibility": "project",
            "chip_id": "64Qv3",
            "panels": [PANEL],
            "template_id": "tmpl",
        },
        {
            "name": "d",
            "description": "x",
            "visibility": "project",
            "chip_id": "64Qv3",
            "panels": [PANEL],
            "template_id": "tmpl",
        },
    ),
    (
        "DashboardUpdateRequest",
        {"name": "d", "panels": [], "chip_id": "64Qv3", "expected_version": 3},
        {
            "name": "d",
            "description": None,
            "visibility": None,
            "chip_id": "64Qv3",
            "panels": [],
            "expected_version": 3,
        },
    ),
    (
        "MetricScriptCreateRequest",
        {"name": "s"},
        {
            "name": "s",
            "description": "",
            "visibility": "private",
            "source": None,
            "template_id": None,
        },
    ),
    (
        "MetricScriptUpdateRequest",
        {
            "name": "s",
            "description": "d",
            "visibility": "private",
            "source": "x",
            "expected_revision": 2,
        },
        {
            "name": "s",
            "description": "d",
            "visibility": "private",
            "source": "x",
            "expected_revision": 2,
        },
    ),
    (
        "MetricScriptEvaluateRequest",
        {
            "metric_id": "m",
            "chip_id": "c",
            "period": {"kind": "relative", "days": 7},
            "params": {"a": 1},
            "targets": ["0", "5>6"],
            "revision": 2,
        },
        {
            "metric_id": "m",
            "chip_id": "c",
            "period": {"kind": "relative", "days": 7},
            "params": {"a": 1},
            "targets": ["0", "5>6"],
            "revision": 2,
        },
    ),
    (
        "MetricScriptPanelConfig",
        {"script_id": "s", "script_revision": 1, "metric_id": "m"},
        {
            "script_id": "s",
            "script_revision": 1,
            "metric_id": "m",
            "period": None,
            "params": None,
            "view": "map",
            "targets": None,
            "direction": "both",
            "hops": None,
        },
    ),
]


def _spec(steps: list[dict[str, Any]], **targets: Any) -> dict[str, Any]:
    return {"spec_version": 4, "targets": targets or {"qids": ["0"]}, "steps": steps}


def _one_qubit(**fields: Any) -> dict[str, Any]:
    return {"type": "OneQubit", "tasks": [{"name": "CheckT1"}], **fields}


def _two_qubit(**fields: Any) -> dict[str, Any]:
    return {"type": "TwoQubit", "tasks": [{"name": "CheckZX90"}], **fields}


def _call(**fields: Any) -> dict[str, Any]:
    return _one_qubit(tasks=[{"name": "CheckT1", **fields}])


def _panels(count: int) -> list[dict[str, Any]]:
    return [{**PANEL, "panel_id": f"p{index}"} for index in range(count)]


EVALUATE = {"metric_id": "m", "chip_id": "c"}

# (model, payload) pairs at the edge of a constraint; each must be accepted.
CONSTRAINT_EDGES_ACCEPTED: list[tuple[str, dict[str, Any]]] = [
    ("CalibrationSpec", _spec([_one_qubit(step_id="a" + "_" * 63)])),
    ("CalibrationSpec", _spec([_call(call_id="A" + "b.-_" * 15 + "abc")])),
    ("CalibrationSpec", _spec([_two_qubit(max_parallel_ops=1)])),
    ("CalibrationSpec", _spec([_two_qubit(max_parallel_ops=100)])),
    ("CalibrationSpec", _spec([_two_qubit(rounds=[[["0", "1"]]])])),
    ("CalibrationSpec", _spec([{"type": "BringUp"}], pairs=[["0", "1"]])),
    ("CalibrationSpec", {**_spec([{"type": "BringUp"}]), "name": "N" + "-" * 63}),
    ("DashboardUpdateRequest", {"expected_version": 0, "panels": _panels(50)}),
    ("DashboardUpdateRequest", {"name": "x" * 200, "chip_id": "c" * 100, "description": ""}),
    ("DashboardCreateRequest", {"name": "d", "template_id": "t" * 100, "chip_id": "c" * 100}),
    ("MetricScriptCreateRequest", {"name": "x" * 120, "source": "x" * 262144}),
    ("MetricScriptUpdateRequest", {"expected_revision": 1, "description": "x" * 2000}),
    ("MetricScriptEvaluateRequest", {**EVALUATE, "revision": 1, "targets": ["0"] * 16}),
    ("MetricScriptEvaluateRequest", {**EVALUATE, "targets": ["x" * 32]}),
]
# (model, payload, field) pairs that break one constraint of ``field``.
CONSTRAINT_VIOLATIONS: list[tuple[str, dict[str, Any], str]] = [
    ("CalibrationSpec", _spec([_one_qubit(step_id="Bad")]), "step_id"),
    ("CalibrationSpec", _spec([_one_qubit(step_id="a" * 65)]), "step_id"),
    ("CalibrationSpec", _spec([{"type": "FilterByStatus", "step": "Bad"}]), "step"),
    ("CalibrationSpec", _spec([_call(call_id="bad id")]), "call_id"),
    ("CalibrationSpec", _spec([_call(call_id="1abc")]), "call_id"),
    ("CalibrationSpec", _spec([_two_qubit(max_parallel_ops=0)]), "max_parallel_ops"),
    ("CalibrationSpec", _spec([_two_qubit(max_parallel_ops=101)]), "max_parallel_ops"),
    ("CalibrationSpec", _spec([_two_qubit(rounds=[[["0", "1", "2"]]])]), "rounds"),
    ("CalibrationSpec", _spec([{"type": "BringUp"}], pairs=[["0"]]), "pairs"),
    ("CalibrationSpec", {**_spec([{"type": "BringUp"}]), "name": "has space"}, "name"),
    ("CalibrationSpec", {**_spec([{"type": "BringUp"}]), "name": "x" * 65}, "name"),
    ("DashboardUpdateRequest", {"expected_version": -1}, "expected_version"),
    ("DashboardUpdateRequest", {"panels": _panels(51)}, "panels"),
    ("DashboardUpdateRequest", {"name": ""}, "name"),
    ("DashboardUpdateRequest", {"name": "x" * 201}, "name"),
    ("DashboardUpdateRequest", {"chip_id": "c" * 101}, "chip_id"),
    ("DashboardUpdateRequest", {"description": "x" * 2001}, "description"),
    ("DashboardCreateRequest", {"name": ""}, "name"),
    ("DashboardCreateRequest", {"name": "d", "template_id": "t" * 101}, "template_id"),
    ("DashboardCreateRequest", {"name": "d", "chip_id": "c" * 101}, "chip_id"),
    ("DashboardCreateRequest", {"name": "d", "panels": _panels(51)}, "panels"),
    ("MetricScriptCreateRequest", {"name": ""}, "name"),
    ("MetricScriptCreateRequest", {"name": "s", "source": "x" * 262145}, "source"),
    ("MetricScriptCreateRequest", {"name": "s", "template_id": "t" * 101}, "template_id"),
    ("MetricScriptCreateRequest", {"name": "s", "description": "x" * 2001}, "description"),
    ("MetricScriptUpdateRequest", {"expected_revision": 0}, "expected_revision"),
    ("MetricScriptUpdateRequest", {"name": ""}, "name"),
    ("MetricScriptUpdateRequest", {"source": "x" * 262145}, "source"),
    ("MetricScriptEvaluateRequest", {**EVALUATE, "revision": 0}, "revision"),
    ("MetricScriptEvaluateRequest", {**EVALUATE, "targets": [""]}, "targets"),
    ("MetricScriptEvaluateRequest", {**EVALUATE, "targets": ["x" * 33]}, "targets"),
    ("MetricScriptEvaluateRequest", {**EVALUATE, "targets": ["0"] * 17}, "targets"),
    ("MetricScriptEvaluateRequest", {"metric_id": "m", "chip_id": ""}, "chip_id"),
    (
        "MetricScriptPanelConfig",
        {"script_id": "s", "script_revision": 0, "metric_id": "m"},
        "script_revision",
    ),
]


def _model(name: str) -> type[BaseModel]:
    model = getattr(_authoring, name)
    assert isinstance(model, type)
    assert issubclass(model, BaseModel)
    return model


def test_inline_types_are_named_after_their_parent() -> None:
    for name in SEMANTIC_ENUMS:
        enum_type = getattr(_authoring, name)
        assert isinstance(enum_type, type)
        assert issubclass(enum_type, StrEnum), name
    generated = [name for name, value in vars(_authoring).items() if isinstance(value, type)]
    assert not [name for name in generated if name[-1].isdigit()]
    assert not [
        name
        for name in generated
        if issubclass(getattr(_authoring, name), RootModel) and name != "RootModel"
    ]


def test_constrained_values_are_plain_python_values() -> None:
    update_req = _authoring.DashboardUpdateRequest.model_validate(
        {"expected_version": 3, "panels": [PANEL]}
    )
    spec = _authoring.CalibrationSpec.model_validate(
        _spec(
            [_call(call_id="t1_a") | {"step_id": "t1"}, _two_qubit(max_parallel_ops=5)],
            pairs=[["0", "1"]],
        )
    )
    eval_req = _authoring.MetricScriptEvaluateRequest.model_validate(
        {**EVALUATE, "revision": 2, "targets": ["0", "5>6"]}
    )
    step, two_q = spec.steps
    assert isinstance(step, _authoring.OneQubitStep)
    assert isinstance(two_q, _authoring.TwoQubitStep)
    [call] = step.tasks

    assert update_req.expected_version == 3
    assert type(update_req.expected_version) is int
    assert isinstance(update_req.panels, list)
    assert all(isinstance(panel, _authoring.DashboardPanelModel) for panel in update_req.panels)
    assert step.step_id == "t1"
    assert type(step.step_id) is str
    assert call.call_id == "t1_a"
    assert spec.targets.pairs == [["0", "1"]]
    assert two_q.max_parallel_ops == 5
    assert eval_req.revision == 2
    assert eval_req.targets == ["0", "5>6"]


@pytest.mark.parametrize(("name", "payload"), CONSTRAINT_EDGES_ACCEPTED)
def test_values_at_a_constraint_edge_are_accepted(name: str, payload: dict[str, Any]) -> None:
    model = _model(name)

    assert model.model_validate(payload).model_dump(mode="json", exclude_unset=True) == payload


@pytest.mark.parametrize(("name", "payload", "field"), CONSTRAINT_VIOLATIONS)
def test_every_constraint_is_validated_locally(
    name: str, payload: dict[str, Any], field: str
) -> None:
    with pytest.raises(ValidationError) as caught:
        _model(name).model_validate(payload)

    assert any(field in error["loc"] for error in caught.value.errors())


def test_pipeline_spec_wire_format_is_unchanged() -> None:
    spec = _authoring.CalibrationSpec.model_validate(FULL_SPEC)

    assert spec.model_dump(mode="json", exclude_unset=True) == FULL_SPEC
    assert spec.model_dump(mode="json") == FULL_SPEC_JSON
    assert json.loads(spec.model_dump_json()) == FULL_SPEC_JSON
    assert [type(step).__name__ for step in spec.steps] == [
        "BringUpStep",
        "OneQubitStep",
        "TwoQubitStep",
        "FilterByStatusStep",
        "FilterByMetricStep",
        "GenerateCRScheduleStep",
        "ConfigureAllStep",
    ]


def test_bring_up_sends_max_parallel_workers_only_when_set() -> None:
    default = _authoring.BringUpStep.model_validate(
        {"type": "BringUp", "execution_mode": "parallel_batch"}
    )
    capped = _authoring.BringUpStep.model_validate(
        {"type": "BringUp", "execution_mode": "parallel_batch", "max_parallel_workers": 3}
    )

    assert default.model_dump(mode="json", exclude_unset=True) == {
        "type": "BringUp",
        "execution_mode": "parallel_batch",
    }
    assert capped.model_dump(mode="json", exclude_unset=True) == {
        "type": "BringUp",
        "execution_mode": "parallel_batch",
        "max_parallel_workers": 3,
    }


@pytest.mark.parametrize(("name", "payload", "expected"), REQUEST_WIRE_CASES)
def test_request_wire_format_is_unchanged(
    name: str, payload: dict[str, Any], expected: dict[str, Any]
) -> None:
    request = _model(name).model_validate(payload)

    assert request.model_dump(mode="json", exclude_unset=True) == payload
    assert request.model_dump(mode="json") == expected
