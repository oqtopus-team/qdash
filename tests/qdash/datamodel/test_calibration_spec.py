"""Tests for the declarative calibration pipeline spec (version 4)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from qdash.datamodel import sweep
from qdash.datamodel.calibration_spec import (
    REMOVED_STEP_TYPES,
    SPEC_FIELD_CHANGES,
    SPEC_V3_CHANGES,
    SPEC_V4_CHANGES,
    STEP_CATALOG,
    BringUpStep,
    CalibrationSpec,
    CalibrationSpecTargets,
    OneQubitStep,
    TwoQubitStep,
    UnsupportedCalibrationSpecError,
    calibration_spec_json_schema,
    calibration_spec_warnings,
    check_spec_version,
    legacy_spec_problems,
    spec_changes,
    step_calls,
    step_id,
    step_tasks,
)
from qdash.datamodel.task_call import TaskCall, normalize_calls

ONE_QUBIT_CALLS = [
    TaskCall(name="CheckRabi"),
    TaskCall(name="CreateHPIPulse"),
    TaskCall(name="CreatePIPulse"),
]
TWO_QUBIT_CALLS = [
    TaskCall(name="CheckCrossResonance"),
    TaskCall(name="CreateZX90"),
    TaskCall(name="CheckZX90"),
]


def one_qubit(*task_names: str, **fields: object) -> dict[str, object]:
    tasks = [{"name": name} for name in task_names or ("CheckRabi",)]
    return {"type": "OneQubit", "tasks": tasks, **fields}


def two_qubit(**fields: object) -> dict[str, object]:
    return {"type": "TwoQubit", "tasks": [{"name": "CheckCrossResonance"}], **fields}


def spec(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "spec_version": 4,
        "targets": {"qids": ["0", "1"]},
        "steps": [one_qubit()],
    }
    base.update(overrides)
    return base


def parse(**overrides: object) -> CalibrationSpec:
    return CalibrationSpec.model_validate(spec(**overrides))


def names(calls: list[TaskCall]) -> list[str]:
    return [call.name for call in calls]


def as_json(calls: list[TaskCall]) -> list[dict[str, Any]]:
    return [call.model_dump(mode="json", exclude_none=True) for call in calls]


def test_one_and_two_qubit_steps_run_exactly_the_tasks_they_list() -> None:
    parsed = parse(
        steps=[
            {"type": "OneQubit", "tasks": as_json(ONE_QUBIT_CALLS)},
            {"type": "TwoQubit", "tasks": as_json(TWO_QUBIT_CALLS)},
        ]
    )
    assert isinstance(parsed.steps[0], OneQubitStep)
    assert isinstance(parsed.steps[1], TwoQubitStep)
    assert step_tasks(parsed.steps[0]) == names(ONE_QUBIT_CALLS)
    assert step_tasks(parsed.steps[1]) == names(TWO_QUBIT_CALLS)
    assert [call.call_id for call in step_calls(parsed.steps[0])] == names(ONE_QUBIT_CALLS)
    assert [step_id(step) for step in parsed.steps] == ["one_qubit", "two_qubit"]
    assert parsed.name is None
    assert parsed.all_tasks() == names(ONE_QUBIT_CALLS) + names(TWO_QUBIT_CALLS)


@pytest.mark.parametrize("step_type", ["OneQubit", "TwoQubit"])
def test_one_and_two_qubit_steps_have_no_default_tasks(step_type: str) -> None:
    with pytest.raises(ValidationError, match="tasks\n  Field required"):
        parse(steps=[one_qubit(), {"type": step_type}])
    with pytest.raises(ValidationError, match="at least 1 item"):
        parse(steps=[one_qubit(), {"type": step_type, "tasks": []}])
    assert STEP_CATALOG[step_type].default_tasks == ()
    assert STEP_CATALOG[step_type].step_metrics == ()


def test_name_is_optional_and_left_out_of_dumps_when_omitted() -> None:
    """An unnamed spec stays unnamed through a dump; a given name, even 'pipeline', stays."""
    unnamed = parse()
    assert "name" not in unnamed.model_dump(mode="json")
    assert "name" not in unnamed.model_dump(mode="json", exclude_none=True)
    assert CalibrationSpec.model_validate(unnamed.model_dump(mode="json")).name is None

    named = parse(name="pipeline")
    assert named.model_dump(mode="json")["name"] == "pipeline"
    assert named.plan()["name"] == "pipeline"


def test_default_lists_are_valid_call_lists() -> None:
    for entry in STEP_CATALOG.values():
        normalize_calls(entry.default_tasks)


def test_spec_version_is_required() -> None:
    with pytest.raises(ValidationError, match="spec_version 1 is no longer accepted"):
        CalibrationSpec.model_validate({"targets": {"qids": ["0"]}, "steps": [one_qubit()]})


def test_targets_need_exactly_one_kind() -> None:
    with pytest.raises(ValidationError, match="exactly one of qids, mux_ids or pairs"):
        parse(targets={})
    with pytest.raises(ValidationError, match="exactly one of qids, mux_ids or pairs"):
        parse(targets={"qids": ["0"], "mux_ids": [0]})
    with pytest.raises(ValidationError, match="exclude_qids only applies"):
        parse(targets={"qids": ["0"], "exclude_qids": ["1"]})
    parsed = parse(targets={"mux_ids": [0, 1], "exclude_qids": ["5"]})
    assert parsed.targets.mux_ids == [0, 1]
    # The empty selector is rejected too, as the published descriptions state.
    with pytest.raises(ValidationError, match="exactly one of qids, mux_ids or pairs"):
        parse(targets={"qids": []})
    targets = CalibrationSpec.model_json_schema()["$defs"]["CalibrationSpecTargets"]
    assert "exactly one of qids, mux_ids and pairs" in targets["properties"]["qids"]["description"]
    assert "Must be empty with qids" in targets["properties"]["exclude_qids"]["description"]


def test_pair_targets_keep_their_direction_and_leave_old_digests_alone() -> None:
    parsed = parse(targets={"pairs": [["1", "0"], ["4", "5"]]})
    assert parsed.targets.pairs == [["1", "0"], ["4", "5"]]
    assert parsed.targets.pair_qids() == ["0", "1", "4", "5"]
    with pytest.raises(ValidationError, match="exactly one of qids, mux_ids or pairs"):
        parse(targets={"pairs": [["0", "1"]], "qids": ["0"]})
    with pytest.raises(ValidationError, match="exclude_qids only applies"):
        parse(targets={"pairs": [["0", "1"]], "exclude_qids": ["0"]})
    with pytest.raises(ValidationError, match="duplicates"):
        parse(targets={"pairs": [["0", "1"], ["0", "1"]]})
    with pytest.raises(ValidationError, match="couples a qubit with itself"):
        parse(targets={"pairs": [["0", "0"]]})
    # A spec without pairs dumps as before, so its plan digest is unchanged.
    assert "pairs" not in parse(targets={"qids": ["0"]}).model_dump(mode="json")["targets"]


def test_bring_up_mode_defaults_to_auto_and_is_written_only_when_it_says_more() -> None:
    default = parse(steps=[{"type": "BringUp"}])
    assert isinstance(default.steps[0], BringUpStep)
    assert default.steps[0].execution_mode == "auto"
    assert "execution_mode" not in default.model_dump(mode="json")["steps"][0]
    chosen = parse(steps=[{"type": "BringUp", "execution_mode": "parallel_batch"}])
    assert chosen.model_dump(mode="json")["steps"][0]["execution_mode"] == "parallel_batch"
    with pytest.raises(ValidationError, match="execution_mode"):
        parse(steps=[{"type": "BringUp", "execution_mode": "manual"}])


def test_bring_up_continue_on_failure_defaults_off_and_keeps_old_digests() -> None:
    default = parse(steps=[{"type": "BringUp"}])
    assert isinstance(default.steps[0], BringUpStep)
    assert default.steps[0].continue_on_failure is False
    assert "continue_on_failure" not in default.model_dump(mode="json")["steps"][0]
    explicit_off = parse(steps=[{"type": "BringUp", "continue_on_failure": False}])
    assert explicit_off.plan_digest() == default.plan_digest()
    best_effort = parse(steps=[{"type": "BringUp", "continue_on_failure": True}])
    assert best_effort.model_dump(mode="json")["steps"][0]["continue_on_failure"] is True
    assert best_effort.plan_digest() != default.plan_digest()


@pytest.mark.parametrize(
    "field",
    ["tags", "default_run_parameters", "task_parameters", "targets.exclude_qids"],
)
def test_optional_collections_reject_null_and_publish_their_default(field: str) -> None:
    # Omission is allowed and null is not, so the schema gives a default and no null type;
    # generated clients then reject None instead of sending it.
    *parents, name = field.split(".")
    payload = spec(targets={"mux_ids": [0]})
    container: Any = payload
    for parent in parents:
        container = container[parent]
    container[name] = None
    with pytest.raises(ValidationError, match=name):
        CalibrationSpec.model_validate(payload)

    schema = CalibrationSpec.model_json_schema()
    model = schema["$defs"]["CalibrationSpecTargets"] if parents else schema
    published = model["properties"][name]
    assert published["default"] in ([], {})
    assert "anyOf" not in published


@pytest.mark.parametrize("step_fields", [{}, {"step_id": "cr"}])
def test_two_qubit_cap_is_unset_until_given(step_fields: dict[str, Any]) -> None:
    step = two_qubit(**step_fields)

    def dump(**fields: object) -> dict[str, Any]:
        parsed = parse(steps=[one_qubit(), {**step, **fields}])
        dumped: dict[str, Any] = parsed.model_dump(mode="json")["steps"][1]
        # Every dump validates again.
        CalibrationSpec.model_validate(parsed.model_dump(mode="json"))
        return dumped

    manual = {"execution_mode": "manual", "rounds": [[["0", "1"]]]}
    # A manual step may leave the cap out or send null, as a client dumping every field does.
    assert "max_parallel_ops" not in dump(**manual)
    assert "max_parallel_ops" not in dump(**manual, max_parallel_ops=None)
    with pytest.raises(ValidationError, match="max_parallel_ops only caps automatic"):
        dump(**manual, max_parallel_ops=10)
    # An automatic step dumps the cap it runs with, so an unset cap and 10 share a digest.
    assert dump()["max_parallel_ops"] == 10
    assert dump(max_parallel_ops=None)["max_parallel_ops"] == 10
    assert dump(max_parallel_ops=4)["max_parallel_ops"] == 4
    with_default = parse(steps=[one_qubit(), {**step, "max_parallel_ops": 10}])
    assert parse(steps=[one_qubit(), step]).plan_digest() == with_default.plan_digest()


def test_filters_need_a_one_qubit_or_bringup_step_before_them() -> None:
    with pytest.raises(ValidationError, match="reads the latest earlier OneQubit or BringUp"):
        parse(steps=[{"type": "FilterByStatus"}])
    with pytest.raises(ValidationError, match="reads the latest earlier OneQubit or BringUp"):
        parse(steps=[{"type": "FilterByStatus"}, one_qubit()])
    # A TwoQubit step has no per-qubit result, so it does not count.
    with pytest.raises(ValidationError, match="reads the latest earlier OneQubit or BringUp"):
        parse(
            targets={"pairs": [["0", "1"]]},
            steps=[two_qubit(), {"type": "FilterByStatus", "call_id": "CheckCrossResonance"}],
        )
    parse(steps=[{"type": "BringUp"}, {"type": "FilterByStatus"}])
    parse(
        steps=[
            one_qubit("CheckT1"),
            {"type": "FilterByMetric", "call_id": "CheckT1", "metric": "t1", "threshold": 30},
            {"type": "GenerateCRSchedule"},
            two_qubit(),
        ]
    )


def test_unknown_step_types_and_fields_are_rejected() -> None:
    with pytest.raises(ValidationError, match="does not match any of the expected tags"):
        parse(steps=[{"type": "RunShell"}])
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        parse(steps=[one_qubit(command="rm -rf /")])
    with pytest.raises(ValidationError):
        parse(steps=[one_qubit(execution_mode="parallel")])
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        parse(
            steps=[{"type": "OneQubit", "tasks": [{"name": "CheckT1", "parameters": {"shots": 1}}]}]
        )


@pytest.mark.parametrize("field", ["step_name", "configure"])
def test_steps_reject_the_removed_fields(field: str) -> None:
    value = "coh" if field == "step_name" else True
    with pytest.raises(ValidationError, match=f"{field}\n  Extra inputs are not permitted"):
        parse(steps=[one_qubit(**{field: value})])


def test_step_ids_default_to_the_step_type_and_must_be_unique() -> None:
    with pytest.raises(ValidationError, match="reuses step_id 'a'"):
        parse(steps=[one_qubit("CheckT1", step_id="a"), one_qubit("CheckT2Echo", step_id="a")])
    with pytest.raises(ValidationError, match="reuses step_id 'one_qubit'"):
        parse(steps=[one_qubit(), one_qubit()])
    parsed = parse(steps=[one_qubit("CheckT1", step_id="coh"), one_qubit("CheckRamsey")])
    assert [step_id(step) for step in parsed.steps] == ["coh", "one_qubit"]
    assert [step["step_id"] for step in parsed.plan()["steps"]] == ["coh", "one_qubit"]


def test_task_names_are_not_calls() -> None:
    with pytest.raises(ValidationError, match=r"is the task name 'CheckT1'.*TaskCall"):
        parse(steps=[{"type": "OneQubit", "tasks": ["CheckT1"]}])


# ---------------------------------------------------------------- task calls


def test_the_same_task_runs_twice_in_one_step_with_its_own_settings() -> None:
    parsed = parse(
        steps=[
            {
                "type": "OneQubit",
                "step_id": "ramsey",
                "tasks": [
                    {"name": "CheckRamsey", "call_id": "coarse", "run": {"detuning": 0.001}},
                    {"name": "CheckRamsey", "call_id": "fine", "run": {"detuning": 0.0002}},
                ],
            }
        ]
    )
    calls = step_calls(parsed.steps[0])
    assert [(call.call_id, call.run) for call in calls] == [
        ("coarse", {"detuning": {"value": 0.001}}),
        ("fine", {"detuning": {"value": 0.0002}}),
    ]
    assert parsed.all_tasks() == ["CheckRamsey", "CheckRamsey"]


@pytest.mark.parametrize(
    ("tasks", "message"),
    [
        (
            [{"name": "CheckRamsey"}, {"name": "CheckRamsey", "call_id": "fine"}],
            (
                r"runs 2 times in this step; give every occurrence its own call_id "
                r"\(missing at tasks\[0\]\)"
            ),
        ),
        (
            [{"name": "CheckT1", "call_id": "x"}, {"name": "CheckT2Echo", "call_id": "x"}],
            r"tasks\[1\] reuses call_id 'x'",
        ),
        # A default id may not collide with an explicit one.
        (
            [{"name": "CheckT1"}, {"name": "CheckT2Echo", "call_id": "CheckT1"}],
            r"reuses call_id 'CheckT1'",
        ),
        ([{"name": "CheckT1", "call_id": "1st"}], "String should match pattern"),
        ([{"name": "check t1"}], "String should match pattern"),
    ],
)
def test_call_id_rules(tasks: list[dict[str, Any]], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        parse(steps=[{"type": "OneQubit", "tasks": tasks}])


def test_call_ids_accept_task_style_names() -> None:
    [call] = normalize_calls([TaskCall(name="CheckRamsey")])
    assert call.call_id == "CheckRamsey"
    assert TaskCall(name="CheckRamsey", call_id="Ramsey.fine-2").call_id == "Ramsey.fine-2"


def test_absent_call_settings_inherit_instead_of_resetting() -> None:
    defaults = {
        "CheckRabi": {
            "run": {"shots": {"value": 512}},
            "input": {},
            "update_calibration_parameters": False,
        }
    }
    inherit = TaskCall(name="CheckRabi", run={"interval": 1})
    assert "update_calibration_parameters" not in inherit.settings()
    effective = inherit.effective_settings(defaults)
    assert effective["update_calibration_parameters"] is False
    assert effective["run"] == {"shots": {"value": 512}, "interval": {"value": 1}}
    override = TaskCall(name="CheckRabi", run={"shots": 2048}, update_calibration_parameters=True)
    effective = override.effective_settings(defaults)
    assert effective["run"]["shots"] == {"value": 2048}
    assert effective["update_calibration_parameters"] is True


@pytest.mark.parametrize(
    "value",
    [
        sweep.linspace(0, 1, 5),
        sweep.logspace(2, 6, 51),
        sweep.arange(0, 50_001, 500),
        sweep.range(0, 10, 2),
        sweep.values(0, 4, 16),
        {"value": [0, 10, 2], "value_type": "np.arange"},
        3,
        [1, 2, 3],
        {"value": 0.25, "unit": "a.u."},
    ],
)
def test_calls_round_trip_through_json(value: Any) -> None:
    call = TaskCall(name="CheckRamsey", call_id="ramsey_fine", run={"time_range": value})
    encoded = json.loads(call.model_dump_json())
    decoded = TaskCall.model_validate(encoded)
    assert decoded.model_dump(mode="json") == call.model_dump(mode="json")
    # The JSON form is already canonical: decoding it again changes nothing.
    assert TaskCall.model_validate(decoded.model_dump(mode="json")) == decoded


def test_input_overrides_reject_sweeps_and_missing_values() -> None:
    with pytest.raises(ValidationError, match="uses a sweep"):
        TaskCall(name="CheckRabi", input={"control_amplitude": sweep.linspace(0, 1, 3)})
    with pytest.raises(ValidationError, match="needs a value"):
        TaskCall(name="CheckRabi", input={"control_amplitude": None})
    assert TaskCall(name="CheckRabi", input={"control_amplitude": {"value": 0.1}}).input == {
        "control_amplitude": 0.1
    }


def test_task_parameters_are_typed_per_task_defaults() -> None:
    parsed = parse(
        task_parameters={
            "CheckRabi": {"run": {"shots": 512}, "update_calibration_parameters": False}
        }
    )
    assert parsed.canonical_task_parameters() == {
        "CheckRabi": {
            "run": {"shots": {"value": 512}},
            "input": {},
            "update_calibration_parameters": False,
        }
    }
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        parse(task_parameters={"CheckRabi": {"shots": 512}})
    with pytest.raises(ValidationError, match="task_run_parameters"):
        parse(task_run_parameters={"CheckRabi": {"shots": 512}})


# ---------------------------------------------------------------- references

RAMSEY: dict[str, Any] = {
    "type": "OneQubit",
    "step_id": "ramsey",
    "tasks": [
        {"name": "CheckRamsey", "call_id": "coarse"},
        {"name": "CheckRamsey", "call_id": "fine"},
    ],
}


def test_filters_can_reference_a_steps_call() -> None:
    parsed = parse(
        steps=[
            one_qubit(step_id="check"),
            RAMSEY,
            {"type": "FilterByStatus", "step": "ramsey", "call_id": "fine"},
            {
                "type": "FilterByMetric",
                "step": "ramsey",
                "call_id": "fine",
                "metric": "t2_star",
                "threshold": 5.0,
            },
            {"type": "FilterByStatus", "step": "check", "call_id": "CheckRabi"},
        ]
    )
    assert parsed.plan()["steps"][2]["type"] == "FilterByStatus"


def test_filter_without_step_reads_the_latest_earlier_one_qubit_or_bringup_step() -> None:
    # The latest one-qubit step is ramsey, so its calls resolve and check's do not.
    parse(steps=[one_qubit(step_id="check"), RAMSEY, {"type": "FilterByStatus", "call_id": "fine"}])
    with pytest.raises(
        ValidationError,
        match="references call 'CheckRabi', which the latest earlier one-qubit step 'ramsey'",
    ):
        parse(
            steps=[
                one_qubit(step_id="check"),
                RAMSEY,
                {"type": "FilterByStatus", "call_id": "CheckRabi"},
            ]
        )
    # BringUp counts as a one-qubit step, and its step-level metrics need no call_id.
    parsed = parse(
        steps=[
            RAMSEY,
            {"type": "BringUp"},
            {"type": "FilterByMetric", "metric": "qubit_frequency", "threshold": 0.0},
        ]
    )
    assert calibration_spec_warnings(parsed) == []
    with pytest.raises(ValidationError, match="references call 'fine'"):
        parse(steps=[RAMSEY, {"type": "BringUp"}, {"type": "FilterByStatus", "call_id": "fine"}])


@pytest.mark.parametrize(
    ("filter_step", "message"),
    [
        ({"type": "FilterByStatus", "step": "later"}, "references step 'later', which is not an"),
        (
            {"type": "FilterByStatus", "call_id": "medium"},
            "references call 'medium', which the latest earlier one-qubit step 'ramsey' does not",
        ),
        (
            {"type": "FilterByStatus", "step": "ramsey", "call_id": "medium"},
            "references call 'medium', which step 'ramsey' does not run",
        ),
        (
            {"type": "FilterByMetric", "step": "ramsey", "metric": "t2_star", "threshold": 1},
            "set call_id to read an output parameter",
        ),
        (
            {"type": "FilterByStatus", "step": "two_qubit"},
            "without qubit results",
        ),
    ],
)
def test_bad_filter_references_are_rejected(filter_step: dict[str, Any], message: str) -> None:
    steps: list[dict[str, Any]] = [
        RAMSEY,
        {"type": "GenerateCRSchedule"},
        two_qubit(),
        filter_step,
        one_qubit("CheckT1", step_id="later"),
    ]
    with pytest.raises(ValidationError, match=message):
        parse(steps=steps)


@pytest.mark.parametrize(
    ("metric", "hint"),
    [
        (
            "x90_fidelity",
            "call_id 'X90InterleavedRandomizedBenchmarking' with metric 'x90_gate_fidelity'",
        ),
        ("t1_average", "call_id 'CheckT1Average' with metric 't1_average'"),
        ("t2_star", "X90InterleavedRandomizedBenchmarking"),
    ],
)
def test_filter_by_metric_on_one_qubit_needs_call_id(metric: str, hint: str) -> None:
    with pytest.raises(ValidationError, match="set call_id") as caught:
        parse(
            steps=[
                one_qubit("X90InterleavedRandomizedBenchmarking"),
                {"type": "FilterByMetric", "metric": metric, "threshold": 0.9},
            ]
        )
    assert hint in str(caught.value)
    parse(
        steps=[
            one_qubit("X90InterleavedRandomizedBenchmarking"),
            {
                "type": "FilterByMetric",
                "call_id": "X90InterleavedRandomizedBenchmarking",
                "metric": "x90_gate_fidelity",
                "threshold": 0.9,
            },
        ]
    )


def test_bringup_step_metric_is_read_from_the_step() -> None:
    parse(
        steps=[
            {"type": "BringUp", "step_id": "bring"},
            {
                "type": "FilterByMetric",
                "step": "bring",
                "metric": "qubit_frequency",
                "threshold": 0,
            },
        ]
    )


def test_deprecated_task_parameters_is_reported_but_still_applied() -> None:
    parsed = parse(
        steps=[
            {
                "type": "OneQubit",
                "tasks": [
                    {"name": "CheckRamsey", "call_id": "coarse"},
                    {
                        "name": "CheckRamsey",
                        "call_id": "fine",
                        "run": {"detuning": 0.0002},
                        "update_calibration_parameters": True,
                    },
                ],
            }
        ],
        task_parameters={
            "CheckRamsey": {
                "run": {"shots": 1024, "detuning": 0.001},
                "input": {"control_amplitude": 0.05},
                "update_calibration_parameters": False,
            }
        },
    )

    [(path, message)] = calibration_spec_warnings(parsed)
    assert path == "task_parameters"
    assert "deprecated" in message
    assert "CheckRamsey" in message
    defaults = parsed.canonical_task_parameters()
    coarse, fine = (call for _, call in parsed.all_calls())
    assert coarse.effective_settings(defaults) == {
        "run": {"shots": {"value": 1024}, "detuning": {"value": 0.001}},
        "input": {"control_amplitude": 0.05},
        "update_calibration_parameters": False,
    }
    assert fine.effective_settings(defaults) == {
        "run": {"shots": {"value": 1024}, "detuning": {"value": 0.0002}},
        "input": {"control_amplitude": 0.05},
        "update_calibration_parameters": True,
    }


def test_task_call_settings_without_task_parameters_do_not_warn() -> None:
    parsed = parse(
        steps=[
            {
                "type": "OneQubit",
                "tasks": [{"name": "CheckRamsey", "run": {"shots": 1024}}],
            }
        ],
    )

    assert calibration_spec_warnings(parsed) == []


# ---------------------------------------------------------------- plan and older versions


def test_plan_lists_resolved_calls_and_digest_is_stable() -> None:
    configured = one_qubit("Configure", "CheckRabi")
    parsed = parse(steps=[configured])
    plan = parsed.plan()
    assert plan["spec_version"] == 4
    assert plan["steps"][0]["calls"][0] == {"name": "Configure", "call_id": "Configure"}
    assert parsed.plan_digest() == parse(steps=[configured]).plan_digest()
    assert parsed.plan_digest() != parse(steps=[one_qubit("CheckRabi")]).plan_digest()


@pytest.mark.parametrize("version", [None, 1, 2, 3, 5])
def test_other_spec_versions_are_rejected_not_converted(version: int | None) -> None:
    raw = spec()
    if version is None:
        del raw["spec_version"]
    else:
        raw["spec_version"] = version
    stated = 1 if version is None else version
    [(path, message)] = legacy_spec_problems(raw)
    assert path == "spec_version"
    assert f"spec_version {stated} is no longer accepted" in message
    with pytest.raises(UnsupportedCalibrationSpecError) as caught:
        check_spec_version(raw)
    assert caught.value.problems == [(path, message)]
    # A version 3 spec is told only what changed since; an older one, everything.
    assert caught.value.args[0].endswith(SPEC_V4_CHANGES) is (version == 3)
    assert (SPEC_V3_CHANGES in str(caught.value)) is (version != 3)
    assert '"type": "Barrier"' in str(caught.value)
    # The rejection is a ValueError, so callers that only catch that still stop.
    assert isinstance(caught.value, ValueError)
    with pytest.raises(ValidationError, match=f"spec_version {stated} is no longer accepted"):
        CalibrationSpec.model_validate(raw)


MALFORMED_STEPS = [
    {"type": []},
    {"type": {}},
    {"type": 3},
    {"type": "FilterByMetric", "metric": [], "threshold": 0.9},
    {"type": "FilterByMetric", "metric": {}, "threshold": 0.9},
]


@pytest.mark.parametrize("version", [3, 4])
@pytest.mark.parametrize("step", MALFORMED_STEPS)
def test_malformed_step_values_are_validation_errors_not_crashes(
    version: int, step: dict[str, Any]
) -> None:
    raw = spec(spec_version=version, steps=[one_qubit(), step])
    paths = [path for path, _ in legacy_spec_problems(raw)]
    assert paths == (["spec_version"] if version == 3 else [])
    with pytest.raises(ValidationError):
        CalibrationSpec.model_validate(raw)


def test_current_spec_has_no_legacy_problems() -> None:
    assert legacy_spec_problems(spec()) == []
    check_spec_version(spec())


@pytest.mark.parametrize(
    ("step", "replacement"),
    [
        ({"type": "OneQubitCheck"}, "OneQubit"),
        ({"type": "OneQubitFineTune"}, "OneQubit"),
        ({"type": "CustomOneQubit", "tasks": [{"name": "CheckT1"}]}, "OneQubit"),
        ({"type": "TwoQubitCalibration"}, "TwoQubit"),
        ({"type": "CustomTwoQubit", "tasks": [{"name": "CreateZX90"}]}, "TwoQubit"),
    ],
)
def test_every_removed_step_type_is_rejected_with_its_replacement(
    step: dict[str, Any], replacement: str
) -> None:
    assert step["type"] in REMOVED_STEP_TYPES
    # Rejected even in a spec that states the current version.
    raw = spec(steps=[one_qubit(), step])
    [(path, message)] = legacy_spec_problems(raw)
    assert path == "steps[1]"
    assert f"step type {step['type']!r} was removed in spec_version 3" in message
    assert f"with {replacement!r}" in message
    with pytest.raises(ValidationError, match=f"step type '{step['type']}' was removed"):
        CalibrationSpec.model_validate(raw)


@pytest.mark.parametrize("step_type", ["BringUp", "OneQubit", "TwoQubit"])
def test_a_renamed_step_field_is_rejected_with_its_current_name(step_type: str) -> None:
    step = {
        "type": step_type,
        "step_id": "renamed",
        "tasks": [{"name": "CheckT1"}],
        "scheduler": "qubex-cr",
        "scheduler_options": {"inverse": True},
    }
    raw = spec(steps=[one_qubit(), step])

    assert legacy_spec_problems(raw) == [
        ("steps[1].scheduler", "scheduler was renamed; use target_planner"),
        ("steps[1].scheduler_options", "scheduler_options was renamed; use target_planner_options"),
    ]
    # Only the rename, not the changes of a version the spec already states.
    assert spec_changes(raw) == SPEC_FIELD_CHANGES
    with pytest.raises(UnsupportedCalibrationSpecError, match="use target_planner_options"):
        check_spec_version(raw)
    with pytest.raises(ValidationError, match="scheduler was renamed; use target_planner"):
        CalibrationSpec.model_validate(raw)


def test_removed_step_problems_name_each_change_the_step_needs() -> None:
    raw = {
        "spec_version": 2,
        "targets": {"qids": ["0"]},
        "steps": [
            {"type": "OneQubitCheck", "configure": True},
            {"type": "FilterByMetric", "metric": "x90_fidelity", "threshold": 0.9},
            {"type": "CustomOneQubit", "step_name": "coh", "tasks": [{"name": "CheckT1"}]},
        ],
    }
    problems = dict(legacy_spec_problems(raw))
    assert list(problems) == ["spec_version", "steps[0]", "steps[1]", "steps[2]"]
    assert "spec_version 2 is no longer accepted" in problems["spec_version"]
    check = problems["steps[0]"]
    assert "set step_id 'one_qubit_check'" in check
    assert "list explicit tasks, since 'OneQubit' has no default tasks" in check
    assert 'replace configure=true with a {"name": "Configure"} call first in tasks' in check
    assert "call_id 'X90InterleavedRandomizedBenchmarking'" in problems["steps[1]"]
    assert "'x90_gate_fidelity'" in problems["steps[1]"]
    assert "rename step_name to step_id ('coh')" in problems["steps[2]"]
    with pytest.raises(UnsupportedCalibrationSpecError) as caught:
        check_spec_version(raw)
    assert [path for path, _ in caught.value.problems] == list(problems)
    with pytest.raises(ValidationError) as invalid:
        CalibrationSpec.model_validate(raw)
    assert "spec_version 2 is no longer accepted" in str(invalid.value)
    assert "step type 'OneQubitCheck' was removed in spec_version 3" in str(invalid.value)


def test_json_schema_lists_every_step_type_and_task_call() -> None:
    schema = calibration_spec_json_schema()
    defs = schema["$defs"]
    for step_type in STEP_CATALOG:
        assert f"{step_type}Step" in defs, step_type
    assert "TaskCall" in defs
    assert defs["TaskCall"]["additionalProperties"] is False
    assert schema["required"] == ["spec_version", "targets", "steps"]
    # task_parameters is deprecated in the schema but stays optional and accepted.
    assert schema["properties"]["task_parameters"]["deprecated"] is True
    assert schema["properties"]["task_parameters"]["description"].startswith("Deprecated")


def test_configure_all_step_runs_the_default_call_without_changing_its_digest() -> None:
    parsed = parse(targets={"mux_ids": [0]}, steps=[{"type": "ConfigureAll"}])
    assert step_calls(parsed.steps[0]) == [TaskCall(name="ConfigureAll", call_id="ConfigureAll")]
    assert parsed.all_tasks() == ["ConfigureAll"]
    assert parsed.plan()["steps"][0]["calls"] == [
        {"name": "ConfigureAll", "call_id": "ConfigureAll"}
    ]
    # An unset call is left out of the dump, so existing specs keep their plan digest.
    assert "call" not in parsed.model_dump(mode="json")["steps"][0]


def test_configure_all_step_call_carries_configuration_mode() -> None:
    call = {"name": "ConfigureAll", "run": {"configuration_mode": "ge-ef-cr"}}
    default = parse(targets={"mux_ids": [0]}, steps=[{"type": "ConfigureAll"}])
    parsed = parse(targets={"mux_ids": [0]}, steps=[{"type": "ConfigureAll", "call": call}])
    assert step_calls(parsed.steps[0]) == [
        TaskCall(
            name="ConfigureAll",
            call_id="ConfigureAll",
            run={"configuration_mode": "ge-ef-cr"},
        )
    ]
    assert parsed.plan()["steps"][0]["calls"] == [
        {
            "name": "ConfigureAll",
            "call_id": "ConfigureAll",
            "run": {"configuration_mode": {"value": "ge-ef-cr"}},
        }
    ]
    assert parsed.plan_digest() != default.plan_digest()
    assert calibration_spec_warnings(parsed) == []


@pytest.mark.parametrize(
    ("call", "message"),
    [
        ({"name": "Configure"}, "must name ConfigureAll, got 'Configure'"),
        ({"name": "ConfigureAll", "nonsense": 1}, "Extra inputs are not permitted"),
        ("ConfigureAll", "valid dictionary or instance of TaskCall"),
    ],
)
def test_configure_all_step_rejects_invalid_calls(call: Any, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        parse(targets={"mux_ids": [0]}, steps=[{"type": "ConfigureAll", "call": call}])


def test_configure_all_mux_ids_settings_warn_that_the_step_replaces_them() -> None:
    parsed = parse(
        targets={"mux_ids": [0]},
        steps=[{"type": "ConfigureAll", "call": {"name": "ConfigureAll", "run": {"mux_ids": [5]}}}],
        task_parameters={"ConfigureAll": {"run": {"mux_ids": [6]}}},
    )
    warned = dict(calibration_spec_warnings(parsed))
    assert "replaces this value" in warned["steps[0].call.run.mux_ids"]
    assert "replaces this value" in warned["task_parameters.ConfigureAll.run.mux_ids"]


@pytest.mark.parametrize(
    ("raw", "kind", "canonical"),
    [
        ({"qids": ["1", "0"], "mux_ids": [], "pairs": []}, "qids", {"qids": ["1", "0"]}),
        (
            {"mux_ids": [2, 0], "exclude_qids": ["8", "1"], "qids": []},
            "mux_ids",
            {"mux_ids": [2, 0], "exclude_qids": ["8", "1"]},
        ),
        ({"mux_ids": [0]}, "mux_ids", {"mux_ids": [0], "exclude_qids": []}),
        ({"pairs": [("1", "0"), ["4", "5"]]}, "pairs", {"pairs": [["1", "0"], ["4", "5"]]}),
    ],
)
def test_targets_have_one_canonical_form_of_the_kind_in_use(
    raw: dict[str, Any], kind: str, canonical: dict[str, Any]
) -> None:
    targets = CalibrationSpecTargets.model_validate(raw)

    assert targets.kind == kind
    assert targets.canonical_dict() == canonical
    assert CalibrationSpecTargets.model_validate(canonical).canonical_dict() == canonical


def test_target_pairs_keep_their_order_and_direction() -> None:
    targets = CalibrationSpecTargets(pairs=[["4", "5"], ["1", "0"]])

    assert targets.directed_pairs() == [("4", "5"), ("1", "0")]
    assert targets.pair_qids() == ["0", "1", "4", "5"]
    assert CalibrationSpecTargets(qids=["0"]).directed_pairs() == []
