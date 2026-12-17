"""The Qubex session run policy: one ``readout_duration`` shared by every task of a session."""

from __future__ import annotations

from typing import Any

import pytest
from qdash_qubex_emulator.manifest import MANIFEST as EMULATOR_MANIFEST

from qdash.api.services.calibration_pipeline_preflight import (
    build_preflight_context,
    run_parameter_problems,
)
from qdash.datamodel.calibration_pipeline import CalibrationPipelineSpec
from qdash.plugin_sdk import PreflightProblem, PreflightTaskInfo
from qdash_qubex.config.constants import DEFAULT_READOUT_DURATION
from qdash_qubex.config.preflight import (
    QUBEX_SESSION_RUN_POLICY,
    RABI_NORMALIZATION_PARAMETERS,
    build_qubex_session_run_parameters,
    session_readout_duration,
    validate_qubex_preflight,
)
from qdash_qubex.manifest import MANIFEST

RABI_INPUTS = {
    name: {"resolution": "database_required", "parameter_name": name, "qid_role": "self"}
    for name in sorted(RABI_NORMALIZATION_PARAMETERS)
}
COMMON_RUN = {
    "readout_duration": {"value_type": "float", "value": DEFAULT_READOUT_DURATION},
    "shots": {"value_type": "int", "value": 1024},
}
TASKS = {
    "CheckRabi": PreflightTaskInfo(
        name="CheckRabi",
        input_parameters={},
        run_parameters=COMMON_RUN,
        output_parameters=tuple(RABI_INPUTS),
    ),
    "CheckT1": PreflightTaskInfo(
        name="CheckT1",
        input_parameters=RABI_INPUTS,
        run_parameters=COMMON_RUN,
        output_parameters=("t1",),
    ),
    "CheckResonator": PreflightTaskInfo(
        name="CheckResonator",
        input_parameters={},
        run_parameters={"shots": {"value_type": "int", "value": 1024}},
        output_parameters=(),
    ),
}
CALIBRATED = {name: {"value": 1.0, "task_id": "rabi-task"} for name in RABI_INPUTS}


def spec(steps: list[dict[str, Any]], **extra: Any) -> CalibrationPipelineSpec:
    return CalibrationPipelineSpec.model_validate(
        {"spec_version": 3, "targets": {"qids": ["0", "1"]}, "steps": steps, **extra}
    )


def custom(*tasks: str | dict[str, Any]) -> dict[str, Any]:
    calls = [{"name": task} if isinstance(task, str) else task for task in tasks]
    return {"type": "OneQubit", "step_id": "custom", "tasks": calls}


def calibrated(**per_qid: dict[str, Any]) -> Any:
    def lookup(qid: str) -> dict[str, Any]:
        return per_qid.get(qid, CALIBRATED)

    return lookup


def sources(**by_task: dict[str, Any] | None) -> Any:
    def lookup(task_id: str) -> dict[str, Any] | None:
        return by_task.get(task_id)

    return lookup


def problems(
    pipeline: CalibrationPipelineSpec,
    qubit_data: Any = None,
    source_run_parameters: Any = None,
) -> dict[str, str]:
    context = build_preflight_context(
        pipeline, TASKS, ["0", "1"], qubit_data, source_run_parameters
    )
    return {problem.path: problem.message for problem in validate_qubex_preflight(context)}


RECORDED = sources(**{"rabi-task": {"readout_duration": {"value": 1024.0}}})
STALE = sources(**{"rabi-task": {"readout_duration": {"value": 384.0, "value_type": "float"}}})


def test_both_qubex_manifests_publish_the_policy() -> None:
    assert MANIFEST.session_run_policy is QUBEX_SESSION_RUN_POLICY
    assert EMULATOR_MANIFEST.session_run_policy is QUBEX_SESSION_RUN_POLICY


def test_a_catalog_run_opens_the_session_at_the_task_duration() -> None:
    assert build_qubex_session_run_parameters(COMMON_RUN, {}) == {
        "readout_duration": {"value": DEFAULT_READOUT_DURATION, "value_type": "float"}
    }
    overridden = build_qubex_session_run_parameters(
        COMMON_RUN, {"readout_duration": {"value": 512, "value_type": "float"}}
    )
    assert overridden == {"readout_duration": {"value": 512, "value_type": "float"}}
    assert build_qubex_session_run_parameters({"shots": {}}, {"readout_duration": 512}) == {}


def test_the_session_duration_defaults_to_the_task_default() -> None:
    assert session_readout_duration({}) == float(DEFAULT_READOUT_DURATION)
    assert session_readout_duration({"readout_duration": {"value": None}}) == 1024.0
    assert session_readout_duration({"readout_duration": 384}) == 384.0
    assert session_readout_duration({"readout_duration": 0}) is None


@pytest.mark.parametrize("value", [-1, 0, {"value": -5}])
def test_a_shared_duration_must_be_positive(value: object) -> None:
    found = problems(spec([custom("CheckT1")], default_run_parameters={"readout_duration": value}))

    assert found == {
        "default_run_parameters.readout_duration": (
            "readout_duration must be a finite positive number"
        )
    }


def test_per_task_readout_duration_must_match_the_session() -> None:
    mismatched = spec(
        [custom("CheckT1", {"name": "CheckRabi", "run": {"readout_duration": 512}})],
        task_parameters={"CheckT1": {"run": {"readout_duration": 2048}}},
    )
    found = problems(mismatched)

    message = found["task_parameters.CheckT1.run.readout_duration"]
    assert "session-scoped" in message
    assert "2048 ns" in message
    assert f"{DEFAULT_READOUT_DURATION} ns" in message
    assert "512 ns" in found["steps[0].tasks[1].run.readout_duration"]

    aligned = spec(
        [custom("CheckT1")],
        task_parameters={"CheckT1": {"run": {"readout_duration": 2048}}},
        default_run_parameters={"readout_duration": 2048},
    )
    assert problems(aligned) == {}


def test_a_per_task_duration_must_be_positive() -> None:
    found = problems(
        spec([custom("CheckT1")], task_parameters={"CheckT1": {"run": {"readout_duration": -1}}})
    )

    assert found == {
        "task_parameters.CheckT1.run.readout_duration": (
            "readout_duration must be a finite positive number"
        )
    }


def test_values_qdash_already_rejects_are_left_to_its_report() -> None:
    pipeline = spec(
        [custom("CheckT1", "CheckResonator", "Mystery")],
        task_parameters={
            "CheckT1": {"run": {"readout_duration": "long"}},
            "CheckResonator": {"run": {"readout_duration": 2048}},
            "Mystery": {"run": {"readout_duration": 2048}},
        },
    )

    assert problems(pipeline) == {}


def test_restored_rabi_parameters_must_match_the_session_readout_duration() -> None:
    found = problems(spec([custom("CheckT1")]), calibrated(), STALE)

    message = found["steps[0].tasks[0]"]
    assert "384 ns" in message
    assert f"{DEFAULT_READOUT_DURATION} ns" in message
    assert "qubit(s) 0, 1" in message
    assert "default_run_parameters.readout_duration to 384" in message

    aligned = spec([custom("CheckT1")], default_run_parameters={"readout_duration": 384})
    assert problems(aligned, calibrated(), STALE) == {}
    assert problems(spec([custom("CheckT1")]), calibrated(), RECORDED) == {}


def test_rabi_parameters_without_a_recorded_source_are_a_problem() -> None:
    no_task_id = {**CALIBRATED, "rabi_amplitude": {"value": 1.0}}
    # Qubit 1 points at a task the history does not have.
    found = problems(spec([custom("CheckT1")]), calibrated(**{"0": no_task_id}), sources())

    assert list(found) == ["steps[0].tasks[0]"]
    assert "source readout_duration is not recorded" in found["steps[0].tasks[0]"]
    assert "qubit(s) 0, 1" in found["steps[0].tasks[0]"]


def test_rabi_source_is_not_checked_for_qubits_missing_it() -> None:
    no_rabi = {name: entry for name, entry in CALIBRATED.items() if name != "rabi_amplitude"}

    assert (
        problems(spec([custom("CheckT1")]), calibrated(**{"0": no_rabi, "1": no_rabi}), STALE) == {}
    )


def test_rabi_check_is_skipped_when_check_rabi_persists_earlier() -> None:
    assert problems(spec([custom("CheckRabi", "CheckT1")]), calibrated(), STALE) == {}


def test_history_only_check_rabi_keeps_the_persisted_rabi_provenance_check() -> None:
    pipeline = spec(
        [custom({"name": "CheckRabi", "update_calibration_parameters": False}, "CheckT1")]
    )
    found = problems(pipeline, calibrated(), STALE)

    assert list(found) == ["steps[0].tasks[1]"]
    assert "384 ns" in found["steps[0].tasks[1]"]


def test_rabi_source_check_needs_the_lookups() -> None:
    assert problems(spec([custom("CheckT1")]), calibrated(), None) == {}
    assert problems(spec([custom("CheckT1")]), None, STALE) == {}


def test_validator_returns_sdk_problems() -> None:
    context = build_preflight_context(
        spec([custom("CheckT1")], default_run_parameters={"readout_duration": 0}), TASKS, []
    )

    assert validate_qubex_preflight(context) == [
        PreflightProblem(
            "default_run_parameters.readout_duration",
            "readout_duration must be a finite positive number",
        )
    ]


def all_problems(pipeline: CalibrationPipelineSpec) -> list[tuple[str, str]]:
    """What ``/validate`` reports: QDash's run-value checks, then the Qubex validator."""
    context = build_preflight_context(pipeline, TASKS, ["0", "1"])
    found = [(p.path, p.message) for p in run_parameter_problems(pipeline, TASKS)]
    found.extend((p.path, p.message) for p in validate_qubex_preflight(context))
    return found


SHARED_PATH = "default_run_parameters.readout_duration"


@pytest.mark.parametrize(
    "value",
    ["long", True, {"value": [0, 10, 2], "value_type": "np.linspace"}, float("nan"), float("inf")],
)
def test_a_mistyped_shared_duration_is_reported_once(value: object) -> None:
    pipeline = spec([custom("CheckT1")], default_run_parameters={"readout_duration": value})

    found = [message for path, message in all_problems(pipeline) if path == SHARED_PATH]

    assert len(found) == 1
    assert "finite positive" not in found[0]
    assert "CheckT1" in found[0]


@pytest.mark.parametrize("value", [-10, 0, {"value": -10, "value_type": "float"}])
def test_a_non_positive_shared_duration_is_reported_once(value: object) -> None:
    pipeline = spec([custom("CheckT1")], default_run_parameters={"readout_duration": value})

    assert [p for p in all_problems(pipeline) if p[0] == SHARED_PATH] == [
        (SHARED_PATH, "readout_duration must be a finite positive number")
    ]


def test_a_shared_duration_no_pipeline_task_declares_is_still_checked() -> None:
    pipeline = spec([custom("CheckResonator")], default_run_parameters={"readout_duration": "x"})

    found = problems(pipeline)

    assert found == {SHARED_PATH: "readout_duration must be a finite positive number"}
