"""One-qubit execution mode values and their validation in pipeline specs."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from qdash.datamodel.calibration_spec import (
    CalibrationSpec,
    OneQubitStep,
    calibration_spec_warnings,
)
from qdash.datamodel.one_qubit_execution_mode import (
    ONE_QUBIT_STEP_EXECUTION_MODES,
    validate_hardware_batch_mode,
    validate_max_parallel_workers,
)

# Names of earlier releases; a scheduling policy replaced the last three.
REMOVED = [
    "synchronized",
    "scheduled",
    "serial",
    "parallel_by_round",
    "parallel_by_mux",
    "sequential",
]


def test_execution_modes_say_who_runs_the_step_and_not_in_which_order() -> None:
    assert ONE_QUBIT_STEP_EXECUTION_MODES == (
        "auto",
        "manual",
        "parallel_batch",
        "simultaneous_spectroscopy",
    )


@pytest.mark.parametrize("mode", ["auto", "manual", *REMOVED])
def test_only_the_modes_that_batch_by_themselves_are_hardware_modes(mode: str) -> None:
    assert validate_hardware_batch_mode("parallel_batch") == "parallel_batch"
    with pytest.raises(ValueError, match=f"Unknown hardware batch mode '{mode}'"):
        validate_hardware_batch_mode(mode)


@pytest.mark.parametrize(
    "mode", [m for m in ONE_QUBIT_STEP_EXECUTION_MODES if m != "parallel_batch"]
)
def test_max_parallel_workers_is_refused_outside_parallel_batch(mode: str) -> None:
    with pytest.raises(ValueError, match="applies only to execution_mode 'parallel_batch'"):
        validate_max_parallel_workers(mode, 4, step="bringup")
    assert validate_max_parallel_workers(mode, None, step="bringup") is None


@pytest.mark.parametrize("value", [0, -1, True, 1.5, "3"])
def test_max_parallel_workers_must_be_a_positive_integer(value: object) -> None:
    with pytest.raises(ValueError, match="at least 1"):
        validate_max_parallel_workers("parallel_batch", value, step="bringup")
    assert validate_max_parallel_workers("parallel_batch", 7, step="bringup") == 7


# ---------------------------------------------------------------------------
# Pipeline spec
# ---------------------------------------------------------------------------


def _spec(*steps: dict[str, Any]) -> dict[str, Any]:
    return {"spec_version": 4, "targets": {"qids": ["0", "1"]}, "steps": list(steps)}


def _one_qubit(**fields: Any) -> dict[str, Any]:
    return {"type": "OneQubit", "tasks": [{"name": "CheckRabi"}], **fields}


def test_spec_default_execution_mode_is_auto() -> None:
    parsed = CalibrationSpec.model_validate(_spec(_one_qubit()))
    step = parsed.steps[0]
    assert isinstance(step, OneQubitStep)
    assert step.execution_mode == "auto"
    assert calibration_spec_warnings(parsed) == []


def test_spec_keeps_a_parallel_batch_worker_cap_and_omits_an_unset_one() -> None:
    capped = CalibrationSpec.model_validate(
        _spec(_one_qubit(execution_mode="parallel_batch", max_parallel_workers=3))
    )
    unset = CalibrationSpec.model_validate(_spec(_one_qubit(execution_mode="parallel_batch")))

    step = capped.steps[0]
    assert isinstance(step, OneQubitStep)
    assert step.max_parallel_workers == 3
    assert capped.model_dump(mode="json")["steps"][0]["max_parallel_workers"] == 3
    assert "max_parallel_workers" not in unset.model_dump(mode="json")["steps"][0]


@pytest.mark.parametrize(
    "mode", [m for m in ONE_QUBIT_STEP_EXECUTION_MODES if m != "parallel_batch"]
)
def test_spec_refuses_a_worker_cap_outside_parallel_batch(mode: str) -> None:
    rounds = {"rounds": [["0"]]} if mode == "manual" else {}
    with pytest.raises(ValidationError, match="applies only to execution_mode 'parallel_batch'"):
        CalibrationSpec.model_validate(
            _spec(_one_qubit(execution_mode=mode, max_parallel_workers=2, **rounds))
        )


@pytest.mark.parametrize("value", [0, True, "3"])
def test_spec_refuses_a_worker_cap_that_is_not_a_positive_integer(value: object) -> None:
    with pytest.raises(ValidationError):
        CalibrationSpec.model_validate(
            _spec(_one_qubit(execution_mode="parallel_batch", max_parallel_workers=value))
        )


@pytest.mark.parametrize("mode", ["auto", "parallel_batch", "simultaneous_spectroscopy"])
def test_spec_accepts_canonical_modes_and_round_trips(mode: str) -> None:
    parsed = CalibrationSpec.model_validate(_spec(_one_qubit(execution_mode=mode)))
    step = parsed.steps[0]
    assert isinstance(step, OneQubitStep)
    assert step.execution_mode == mode
    again = CalibrationSpec.model_validate(parsed.model_dump(mode="json"))
    assert again.model_dump(mode="json") == parsed.model_dump(mode="json")
    assert calibration_spec_warnings(parsed) == []


@pytest.mark.parametrize("old", REMOVED)
def test_spec_rejects_removed_mode_names(old: str) -> None:
    with pytest.raises(ValidationError, match="execution_mode"):
        CalibrationSpec.model_validate(_spec(_one_qubit(execution_mode=old)))


@pytest.mark.parametrize("value", REMOVED)
def test_spec_rejects_the_removed_mode_key(value: str) -> None:
    # A saved spec that still uses ``mode`` fails instead of silently running the default.
    with pytest.raises(ValidationError, match="mode\n  Extra inputs are not permitted"):
        CalibrationSpec.model_validate(_spec(_one_qubit(mode=value)))


def test_schema_documents_execution_mode_only() -> None:
    schema = CalibrationSpec.model_json_schema()
    properties = schema["$defs"]["OneQubitStep"]["properties"]
    assert "mode" not in properties
    assert properties["execution_mode"]["default"] == "auto"
    assert set(properties["execution_mode"]["enum"]) == set(ONE_QUBIT_STEP_EXECUTION_MODES)
    assert "manual" in properties["execution_mode"]["enum"]
    assert "rounds" in properties
    description = properties["execution_mode"]["description"]
    assert "rounds" in description and "deprecated" not in description
