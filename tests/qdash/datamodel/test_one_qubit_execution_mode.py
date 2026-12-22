"""One-qubit execution mode values and their validation in pipeline specs."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from qdash.datamodel.calibration_pipeline import (
    CalibrationPipelineSpec,
    OneQubitStep,
    pipeline_warnings,
)
from qdash.datamodel.one_qubit_execution_mode import (
    ONE_QUBIT_EXECUTION_MODES,
    ONE_QUBIT_STEP_EXECUTION_MODES,
    validate_max_parallel_workers,
    validate_one_qubit_execution_mode,
)

# Names used before the rename; they are no longer accepted anywhere.
REMOVED = ["synchronized", "scheduled", "serial"]


def test_execution_modes_are_the_canonical_names() -> None:
    assert set(ONE_QUBIT_EXECUTION_MODES) == {
        "parallel_by_round",
        "parallel_by_mux",
        "sequential",
        "simultaneous_spectroscopy",
        "parallel_batch",
    }


@pytest.mark.parametrize("mode", ONE_QUBIT_EXECUTION_MODES)
def test_validate_accepts_every_canonical_mode(mode: str) -> None:
    assert validate_one_qubit_execution_mode(mode) == mode


def test_scheduled_modes_exclude_manual_which_only_steps_accept() -> None:
    # Templates and BringUp take the scheduled modes; manual needs rounds on a step.
    assert "manual" not in ONE_QUBIT_EXECUTION_MODES
    assert (*ONE_QUBIT_EXECUTION_MODES, "manual") == ONE_QUBIT_STEP_EXECUTION_MODES
    with pytest.raises(ValueError, match="Unknown execution_mode 'manual'"):
        validate_one_qubit_execution_mode("manual")


@pytest.mark.parametrize("value", [*REMOVED, "fast", None, 1])
def test_validate_rejects_removed_and_unknown_values(value: object) -> None:
    with pytest.raises(ValueError, match=r"Unknown execution_mode .*Valid execution modes"):
        validate_one_qubit_execution_mode(value)


@pytest.mark.parametrize("mode", [m for m in ONE_QUBIT_EXECUTION_MODES if m != "parallel_batch"])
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
    return {"spec_version": 3, "targets": {"qids": ["0", "1"]}, "steps": list(steps)}


def _one_qubit(**fields: Any) -> dict[str, Any]:
    return {"type": "OneQubit", "tasks": [{"name": "CheckRabi"}], **fields}


def test_spec_default_execution_mode_is_parallel_by_round() -> None:
    parsed = CalibrationPipelineSpec.model_validate(_spec(_one_qubit()))
    step = parsed.steps[0]
    assert isinstance(step, OneQubitStep)
    assert step.execution_mode == "parallel_by_round"
    assert pipeline_warnings(parsed) == []


def test_spec_keeps_a_parallel_batch_worker_cap_and_omits_an_unset_one() -> None:
    capped = CalibrationPipelineSpec.model_validate(
        _spec(_one_qubit(execution_mode="parallel_batch", max_parallel_workers=3))
    )
    unset = CalibrationPipelineSpec.model_validate(
        _spec(_one_qubit(execution_mode="parallel_batch"))
    )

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
        CalibrationPipelineSpec.model_validate(
            _spec(_one_qubit(execution_mode=mode, max_parallel_workers=2, **rounds))
        )


@pytest.mark.parametrize("value", [0, True, "3"])
def test_spec_refuses_a_worker_cap_that_is_not_a_positive_integer(value: object) -> None:
    with pytest.raises(ValidationError):
        CalibrationPipelineSpec.model_validate(
            _spec(_one_qubit(execution_mode="parallel_batch", max_parallel_workers=value))
        )


@pytest.mark.parametrize("mode", ONE_QUBIT_EXECUTION_MODES)
def test_spec_accepts_canonical_modes_and_round_trips(mode: str) -> None:
    parsed = CalibrationPipelineSpec.model_validate(_spec(_one_qubit(execution_mode=mode)))
    step = parsed.steps[0]
    assert isinstance(step, OneQubitStep)
    assert step.execution_mode == mode
    again = CalibrationPipelineSpec.model_validate(parsed.model_dump(mode="json"))
    assert again.model_dump(mode="json") == parsed.model_dump(mode="json")
    assert pipeline_warnings(parsed) == []


@pytest.mark.parametrize("old", REMOVED)
def test_spec_rejects_removed_mode_names(old: str) -> None:
    with pytest.raises(ValidationError, match="execution_mode"):
        CalibrationPipelineSpec.model_validate(_spec(_one_qubit(execution_mode=old)))


@pytest.mark.parametrize("value", [*REMOVED, "parallel_by_mux"])
def test_spec_rejects_the_removed_mode_key(value: str) -> None:
    # A saved spec that still uses ``mode`` fails instead of silently running the default.
    with pytest.raises(ValidationError, match="mode\n  Extra inputs are not permitted"):
        CalibrationPipelineSpec.model_validate(_spec(_one_qubit(mode=value)))


def test_schema_documents_execution_mode_only() -> None:
    schema = CalibrationPipelineSpec.model_json_schema()
    properties = schema["$defs"]["OneQubitStep"]["properties"]
    assert "mode" not in properties
    assert properties["execution_mode"]["default"] == "parallel_by_round"
    assert set(properties["execution_mode"]["enum"]) == set(ONE_QUBIT_STEP_EXECUTION_MODES)
    assert "manual" in properties["execution_mode"]["enum"]
    assert "rounds" in properties
    description = properties["execution_mode"]["description"]
    assert "rounds" in description and "deprecated" not in description
