"""Tests for the plan-time preflight checks of a calibration pipeline spec."""

from __future__ import annotations

from typing import Any

from qdash.api.lib.task_catalog import load_bundled_task_catalog
from qdash.api.schemas.task_file import TaskInfo
from qdash.api.services.calibration_pipeline_preflight import (
    batch_input_problems,
    build_preflight_context,
    calibration_call_infos,
    input_parameter_problems,
    preflight_task_from_info,
    prerequisite_problems,
    run_parameter_problems,
)
from qdash.datamodel.calibration_pipeline import CalibrationPipelineSpec
from qdash.plugin_sdk import PreflightCallInfo, PreflightTaskInfo

DEFAULT_READOUT_DURATION = 1024

RABI_INPUTS = {
    name: {"resolution": "database_required", "parameter_name": name, "qid_role": "self"}
    for name in (
        "rabi_amplitude",
        "maximum_rabi_frequency",
        "control_amplitude",
        "rabi_phase",
        "rabi_offset",
        "rabi_angle",
        "rabi_noise",
        "rabi_distance",
        "rabi_reference_phase",
        "rabi_r2",
    )
}
RABI_OUTPUTS = tuple(RABI_INPUTS)
COMMON_RUN = {
    "readout_duration": {"value_type": "float", "value": DEFAULT_READOUT_DURATION},
    "shots": {"value_type": "int", "value": 1024},
    "interval": {"value_type": "int", "value": 153600},
}

TASKS = {
    "CheckRabi": PreflightTaskInfo(
        name="CheckRabi",
        input_parameters={
            "control_frequency": {
                "resolution": "database_required",
                "fallback_parameter_names": ["qubit_frequency"],
            },
            "readout_frequency": {
                "resolution": "database_required",
                "fallback_parameter_names": ["resonator_frequency"],
            },
            "readout_amplitude": {"resolution": "database_or_default", "default_value": 0.01},
        },
        run_parameters={**COMMON_RUN, "time_range": {"value_type": "range", "value": [0, 201, 4]}},
        output_parameters=RABI_OUTPUTS,
    ),
    "CreateHPIPulse": PreflightTaskInfo(
        name="CreateHPIPulse",
        input_parameters=RABI_INPUTS,
        run_parameters=COMMON_RUN,
        output_parameters=("hpi_amplitude", "hpi_duration"),
    ),
    "CreatePIPulse": PreflightTaskInfo(
        name="CreatePIPulse",
        input_parameters=RABI_INPUTS,
        run_parameters=COMMON_RUN,
        output_parameters=("pi_amplitude", "pi_duration"),
    ),
    "CheckT1": PreflightTaskInfo(
        name="CheckT1",
        input_parameters={
            **RABI_INPUTS,
            "hpi_amplitude": {"resolution": "database_required"},
            "readout_amplitude": {"resolution": "database_required"},
        },
        run_parameters={
            **COMMON_RUN,
            "time_range": {"value_type": "np.logspace", "value": [3, 5, 51]},
        },
        output_parameters=("t1",),
    ),
    "CheckCrossResonance": PreflightTaskInfo(
        name="CheckCrossResonance",
        input_parameters={
            "control_rabi_amplitude": {
                "resolution": "database_required",
                "parameter_name": "rabi_amplitude",
                "qid_role": "control",
            },
        },
        run_parameters=COMMON_RUN,
        output_parameters=("cr_amplitude",),
    ),
}

CALIBRATED = {
    "qubit_frequency": {"value": 7.5},
    "resonator_frequency": {"value": 10.1},
    "readout_amplitude": {"value": 0.02},
    "hpi_amplitude": {"value": 0.3},
    **{name: {"value": 1.0, "task_id": "rabi-task"} for name in RABI_INPUTS},
}


def spec(
    steps: list[dict[str, Any]],
    *,
    qids: tuple[str, ...] = ("0", "1"),
    **extra: Any,
) -> CalibrationPipelineSpec:
    return CalibrationPipelineSpec.model_validate(
        {"spec_version": 3, "targets": {"qids": list(qids)}, "steps": steps, **extra}
    )


def one_qubit_check(**fields: Any) -> dict[str, Any]:
    """The former OneQubitCheck: a OneQubit step with the coarse Rabi and pulse tasks."""
    return {
        "type": "OneQubit",
        "step_id": "one_qubit_check",
        "tasks": [{"name": "CheckRabi"}, {"name": "CreateHPIPulse"}, {"name": "CreatePIPulse"}],
        **fields,
    }


def custom(*tasks: str | dict[str, Any], step_id: str = "custom") -> dict[str, Any]:
    calls = [{"name": task} if isinstance(task, str) else task for task in tasks]
    return {"type": "OneQubit", "step_id": step_id, "tasks": calls}


def paths(problems: list[Any]) -> dict[str, str]:
    return {problem.path: problem.message for problem in problems}


# --------------------------------------------------------------------- run parameters


def test_valid_run_parameters_have_no_problems() -> None:
    valid = spec(
        [one_qubit_check(), custom("CheckT1")],
        task_parameters={
            "CheckT1": {
                "run": {
                    "shots": 2048,
                    "time_range": {"value": [0, 500, 26], "value_type": "np.linspace"},
                    "readout_duration": DEFAULT_READOUT_DURATION,
                }
            }
        },
        default_run_parameters={"shots": 512, "readout_duration": {"value": None}},
    )
    assert run_parameter_problems(valid, TASKS) == []


def test_undeclared_and_mistyped_task_run_parameters_are_problems() -> None:
    bad = spec(
        [custom("CheckT1")],
        task_parameters={
            "CheckT1": {"run": {"n_shots": 10, "shots": "many", "time_range": 5}},
            "NoSuchTask": {"run": {"shots": 1}},
        },
    )
    problems = paths(run_parameter_problems(bad, TASKS))
    assert (
        "does not declare run parameter 'n_shots'"
        in problems["task_parameters.CheckT1.run.n_shots"]
    )
    assert "must be int" in problems["task_parameters.CheckT1.run.shots"]
    assert "must be np.logspace" in problems["task_parameters.CheckT1.run.time_range"]
    # An unknown task is reported by the task check, not here.
    assert "task_parameters.NoSuchTask.run.shots" not in problems


def test_call_run_values_are_checked_with_paths_into_the_call() -> None:
    bad = spec(
        [
            custom(
                {"name": "CheckT1", "call_id": "t1_short", "run": {"shots": 512}},
                {"name": "CheckT1", "call_id": "t1_long", "run": {"shots": "many"}},
                {"name": "CheckRabi", "run": {"readout_amplitude": 0.1}},
            )
        ]
    )
    problems = paths(run_parameter_problems(bad, TASKS))
    assert set(problems) == {
        "steps[0].tasks[1].run.shots",
        "steps[0].tasks[2].run.readout_amplitude",
    }
    assert "must be int" in problems["steps[0].tasks[1].run.shots"]
    assert "set it under input" in problems["steps[0].tasks[2].run.readout_amplitude"]


def test_call_and_default_input_names_must_be_declared() -> None:
    bad = spec(
        [
            custom(
                {"name": "CheckRabi", "input": {"readout_amplitude": 0.05, "shots": 3}},
                {"name": "CheckT1", "input": {"nonsense": 1.0}},
            )
        ],
        task_parameters={"CheckRabi": {"input": {"control_frequency": 7.0}}},
    )
    problems = paths(input_parameter_problems(bad, TASKS))
    assert set(problems) == {
        "steps[0].tasks[0].input.shots",
        "steps[0].tasks[1].input.nonsense",
    }
    assert "run parameter" in problems["steps[0].tasks[0].input.shots"]


def test_batch_mode_rejects_input_overrides_before_dispatch() -> None:
    batch = spec(
        [
            {
                "type": "OneQubit",
                "step_id": "spectroscopy",
                "execution_mode": "simultaneous_spectroscopy",
                "tasks": [
                    {"name": "CheckRabi", "call_id": "first"},
                    {"name": "CheckRabi", "call_id": "second", "input": {"readout_amplitude": 1}},
                ],
            }
        ],
    )
    problems = paths(batch_input_problems(batch))
    assert list(problems) == ["steps[0].tasks[1]"]
    assert "simultaneous_spectroscopy" in problems["steps[0].tasks[1]"]
    defaults = spec(
        [one_qubit_check(execution_mode="simultaneous_spectroscopy")],
        task_parameters={"CheckRabi": {"input": {"readout_amplitude": 1}}},
    )
    assert list(paths(batch_input_problems(defaults))) == ["steps[0].tasks[0]"]
    # BringUp's own default task list has no call paths, so the step is named.
    bring_up = spec(
        [{"type": "BringUp", "execution_mode": "simultaneous_spectroscopy"}],
        task_parameters={"CheckQubitSpectroscopy": {"input": {"readout_amplitude": 1}}},
    )
    assert list(paths(batch_input_problems(bring_up))) == ["steps[0]"]
    serial = spec(
        [one_qubit_check(execution_mode="sequential")],
        task_parameters={"CheckRabi": {"input": {"readout_amplitude": 1}}},
    )
    assert batch_input_problems(serial) == []


def test_shared_run_parameters_are_checked_against_every_declaring_task() -> None:
    bad = spec(
        [one_qubit_check(), custom("CheckT1")],
        default_run_parameters={
            "shots": {"value": [1, 2, 3], "value_type": "np.linspace"},
            "n_shots": 100,
        },
    )
    problems = run_parameter_problems(bad, TASKS)
    by_path: dict[str, list[str]] = {}
    for problem in problems:
        by_path.setdefault(problem.path, []).append(problem.message)
    # CheckRabi, CreateHPIPulse, CreatePIPulse, CheckT1
    assert len(by_path["default_run_parameters.shots"]) == 4
    assert all("cannot take np.linspace" in m for m in by_path["default_run_parameters.shots"])
    assert "would be ignored" in by_path["default_run_parameters.n_shots"][0]


def test_shared_parameter_unknown_to_some_task_is_fine() -> None:
    # Only CheckRabi declares time_range as a range; CheckT1 declares a logspace.
    mixed = spec(
        [one_qubit_check(), custom("CheckT1")],
        default_run_parameters={"time_range": {"value": [0, 201, 4], "value_type": "range"}},
    )
    problems = paths(run_parameter_problems(mixed, TASKS))
    assert problems == {}


def test_per_task_run_values_are_free_of_backend_session_rules() -> None:
    # Session-scoped values are the backend's preflight_validator to judge.
    per_task = spec(
        [custom("CheckT1")],
        task_parameters={"CheckT1": {"run": {"readout_duration": 2048}}},
        default_run_parameters={"readout_duration": 384},
    )
    assert run_parameter_problems(per_task, TASKS) == []


def test_tasks_without_metadata_are_skipped() -> None:
    unknown = spec(
        [custom("CheckT1", "Mystery")],
        task_parameters={"Mystery": {"run": {"anything": 1}}},
        default_run_parameters={"shots": 1},
    )
    assert run_parameter_problems(unknown, TASKS) == []


# ---------------------------------------------------------------------- prerequisites


def calibrated_lookup(**per_qid: dict[str, Any]) -> Any:
    def lookup(qid: str) -> dict[str, Any]:
        return per_qid.get(qid, CALIBRATED)

    return lookup


def test_calibrated_chip_has_no_prerequisite_problems() -> None:
    pipeline = spec([one_qubit_check(), custom("CheckT1")])
    assert prerequisite_problems(pipeline, ["0", "1"], TASKS, calibrated_lookup()) == []


def test_missing_required_inputs_name_the_parameter_and_qubits() -> None:
    pipeline = spec([custom("CheckT1")])
    problems = prerequisite_problems(
        pipeline,
        ["0", "1", "2"],
        TASKS,
        calibrated_lookup(**{"1": {}, "2": {"readout_amplitude": {"value": 0.01}}}),
    )
    messages = [p.message for p in problems]
    assert all(p.path == "steps[0].tasks[0]" for p in problems)
    rabi = next(m for m in messages if "'rabi_amplitude'" in m)
    assert "qubit(s) 1, 2" in rabi
    amplitude = next(m for m in messages if "'readout_amplitude'" in m)
    assert "qubit(s) 1" in amplitude
    assert "no earlier task in this pipeline writes it" in amplitude


def test_inputs_written_earlier_in_the_pipeline_are_satisfied() -> None:
    # CheckRabi writes the Rabi set and CreateHPIPulse writes hpi_amplitude, so an
    # uncalibrated qubit only lacks what no task in the pipeline produces.
    pipeline = spec([one_qubit_check(), custom("CheckT1")])
    bare = {"qubit_frequency": {"value": 7.5}, "resonator_frequency": {"value": 10.1}}
    problems = prerequisite_problems(pipeline, ["0"], TASKS, calibrated_lookup(**{"0": bare}))
    assert [p.path for p in problems] == ["steps[1].tasks[0]"]
    assert "'readout_amplitude'" in problems[0].message


def test_fallback_names_satisfy_a_required_input() -> None:
    pipeline = spec([custom("CheckRabi")])
    data = {"control_frequency": {"value": 7.5}, "readout_frequency": {"value": 10.1}}
    assert prerequisite_problems(pipeline, ["0"], TASKS, calibrated_lookup(**{"0": data})) == []
    entry_without_value = {
        "qubit_frequency": {"unit": "GHz"},
        "resonator_frequency": {"value": 10.1},
    }
    problems = prerequisite_problems(
        pipeline, ["0"], TASKS, calibrated_lookup(**{"0": entry_without_value})
    )
    assert len(problems) == 1
    assert "'control_frequency'" in problems[0].message


def test_coupling_steps_and_unknown_tasks_are_not_checked() -> None:
    pipeline = spec(
        [
            custom("Mystery"),
            {
                "type": "TwoQubit",
                "step_id": "cr",
                "tasks": [{"name": "CheckCrossResonance"}],
            },
        ]
    )
    assert prerequisite_problems(pipeline, ["0"], TASKS, calibrated_lookup(**{"0": {}})) == []


def test_no_target_qubits_means_no_prerequisite_problems() -> None:
    assert prerequisite_problems(spec([custom("CheckT1")]), [], TASKS, calibrated_lookup()) == []


# ------------------------------------------------- persistence policy of earlier calls


def catalog_tasks(*names: str) -> dict[str, PreflightTaskInfo]:
    """Task metadata as the API serves it, from the built-in qubex catalog."""
    infos = {task["name"]: task for task in load_bundled_task_catalog()["backends"]["qubex"]}
    return {name: preflight_task_from_info(TaskInfo.model_validate(infos[name])) for name in names}


# A qubit that has spectroscopy results but has never had CheckRabi persisted.
NO_RABI = {
    "qubit_frequency": {"value": 7.5},
    "resonator_frequency": {"value": 10.1},
    "readout_amplitude": {"value": 0.02},
}


def rabi_problems(steps: list[dict[str, Any]], **extra: Any) -> list[Any]:
    return prerequisite_problems(
        spec(steps, qids=("0",), **extra),
        ["0"],
        catalog_tasks("CheckRabi", "CreateHPIPulse"),
        calibrated_lookup(**{"0": NO_RABI}),
    )


def missing_parameters(problems: list[Any]) -> set[str]:
    return {
        problem.message.split("'")[3]
        for problem in problems
        if "needs calibrated" in problem.message
    }


def test_history_only_call_does_not_satisfy_later_inputs() -> None:
    omitted = rabi_problems([custom("CreateHPIPulse")])
    history_only = rabi_problems(
        [custom({"name": "CheckRabi", "update_calibration_parameters": False}, "CreateHPIPulse")]
    )
    assert "rabi_amplitude" in missing_parameters(omitted)
    assert missing_parameters(history_only) == missing_parameters(omitted)
    assert {problem.path for problem in history_only} == {"steps[0].tasks[1]"}

    persisted = rabi_problems([custom("CheckRabi", "CreateHPIPulse")])
    assert persisted == []


def test_call_persistence_setting_overrides_the_task_default() -> None:
    no_update = {"CheckRabi": {"update_calibration_parameters": False}}
    defaulted = rabi_problems([custom("CheckRabi", "CreateHPIPulse")], task_parameters=no_update)
    assert "rabi_amplitude" in missing_parameters(defaulted)

    forced = rabi_problems(
        [custom({"name": "CheckRabi", "update_calibration_parameters": True}, "CreateHPIPulse")],
        task_parameters=no_update,
    )
    assert forced == []


def test_repeated_calls_count_only_the_persisting_one() -> None:
    steps = [
        custom(
            {"name": "CheckRabi", "call_id": "rabi_probe", "update_calibration_parameters": False},
            {"name": "CreateHPIPulse", "call_id": "hpi_early"},
            {"name": "CheckRabi", "call_id": "rabi"},
            {"name": "CreateHPIPulse", "call_id": "hpi"},
        )
    ]
    problems = rabi_problems(steps)
    assert {problem.path for problem in problems} == {"steps[0].tasks[1]"}


def test_input_overrides_do_not_satisfy_database_required_inputs() -> None:
    # The task loads database-required inputs before it applies overrides.
    problems = rabi_problems([custom({"name": "CreateHPIPulse", "input": {"rabi_amplitude": 0.1}})])
    assert "rabi_amplitude" in missing_parameters(problems)


def test_problem_paths_count_an_explicit_configure_call() -> None:
    pipeline = spec([custom("Configure", "CheckT1")])
    problems = prerequisite_problems(pipeline, ["0"], TASKS, calibrated_lookup(**{"0": {}}))
    assert problems
    assert {problem.path for problem in problems} == {"steps[0].tasks[1]"}


CONFIGURE_ALL_TASKS = {
    **TASKS,
    "ConfigureAll": PreflightTaskInfo(
        name="ConfigureAll",
        input_parameters={},
        run_parameters={
            "configuration_mode": {"value_type": "str", "value": "ge-cr-cr"},
            "mux_ids": {"value_type": "list", "value": []},
        },
        output_parameters=(),
    ),
}


def test_configure_all_call_settings_are_checked_with_paths_into_the_call() -> None:
    pipeline = spec(
        [
            {
                "type": "ConfigureAll",
                "call": {
                    "name": "ConfigureAll",
                    "run": {"configuration_mode": 3, "shots": 10},
                    "input": {"control_frequency": 7.0},
                },
            },
            custom({"name": "CheckT1", "run": {"shots": "many"}}),
        ]
    )
    run_problems = paths(run_parameter_problems(pipeline, CONFIGURE_ALL_TASKS))
    assert set(run_problems) == {
        "steps[0].call.run.configuration_mode",
        "steps[0].call.run.shots",
        "steps[1].tasks[0].run.shots",
    }
    assert "must be str" in run_problems["steps[0].call.run.configuration_mode"]
    input_problems = paths(input_parameter_problems(pipeline, CONFIGURE_ALL_TASKS))
    assert set(input_problems) == {"steps[0].call.input.control_frequency"}


def test_valid_configure_all_call_has_no_problems() -> None:
    pipeline = spec(
        [
            {
                "type": "ConfigureAll",
                "call": {"name": "ConfigureAll", "run": {"configuration_mode": "ge-ef-cr"}},
            },
            {"type": "ConfigureAll", "step_id": "configure_all_default"},
        ]
    )
    assert run_parameter_problems(pipeline, CONFIGURE_ALL_TASKS) == []
    assert input_parameter_problems(pipeline, CONFIGURE_ALL_TASKS) == []
    assert batch_input_problems(pipeline) == []
    assert prerequisite_problems(pipeline, ["0"], CONFIGURE_ALL_TASKS, lambda _qid: {}) == []


def test_calibration_calls_record_what_earlier_calls_persist() -> None:
    pipeline = spec(
        [custom({"name": "CheckRabi", "update_calibration_parameters": False}, "CheckT1")]
    )
    no_rabi = {name: entry for name, entry in CALIBRATED.items() if name != "rabi_amplitude"}
    calls = calibration_call_infos(pipeline, ["0", "1"], TASKS, calibrated_lookup(**{"1": no_rabi}))

    assert [(call.path, call.task_name, call.persists_outputs) for call in calls] == [
        ("steps[0].tasks[0]", "CheckRabi", False),
        ("steps[0].tasks[1]", "CheckT1", True),
    ]
    assert calls[1].produced_before == frozenset()
    assert calls[1].missing_inputs == {"rabi_amplitude": ("1",)}
    persisted = calibration_call_infos(
        spec([one_qubit_check(), custom("CheckT1")]), ["0"], TASKS, calibrated_lookup()
    )
    assert set(RABI_OUTPUTS) <= persisted[-1].produced_before


def test_preflight_context_carries_the_spec_run_values_and_lookups() -> None:
    pipeline = spec(
        [custom({"name": "CheckT1", "run": {"shots": 512}})],
        task_parameters={"CheckT1": {"run": {"readout_duration": 2048}}},
        default_run_parameters={"readout_duration": 384},
    )
    reads: list[str] = []

    def lookup(qid: str) -> dict[str, Any]:
        reads.append(qid)
        return CALIBRATED

    context = build_preflight_context(pipeline, TASKS, ["0", "0", "1"], lookup, lambda _id: None)

    assert context.default_run_parameters == {"readout_duration": 384}
    assert context.task_run_overrides == {"CheckT1": {"readout_duration": {"value": 2048}}}
    assert context.explicit_calls == (
        PreflightCallInfo(
            path="steps[0].tasks[0]", task_name="CheckT1", run={"shots": {"value": 512}}
        ),
    )
    assert context.target_qids == ("0", "1")
    assert [call.task_name for call in context.calibration_calls] == ["CheckT1"]
    assert context.qubit_data is not None
    context.qubit_data("0")
    assert reads == ["0", "1"]
    assert context.source_run_parameters is not None


def test_preflight_context_without_qubit_data_has_no_calibration_calls() -> None:
    context = build_preflight_context(spec([custom("CheckT1")]), TASKS, ["0"])

    assert context.calibration_calls == ()
    assert context.qubit_data is None
    assert context.source_run_parameters is None
