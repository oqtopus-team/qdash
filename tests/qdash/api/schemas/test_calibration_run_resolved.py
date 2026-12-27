"""Tests for the typed resolved pipeline step schemas."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from qdash.api.schemas.calibration_run import (
    ResolvedCalibrationStep,
    ResolvedTaskCall,
    ResolvedTaskCallSettings,
)


def _step(**overrides: object) -> ResolvedCalibrationStep:
    return ResolvedCalibrationStep.model_validate(
        {
            "index": 1,
            "type": "FilterByStatus",
            "name": "FilterByStatus",
            "kind": "transform",
            "tasks": [],
            **overrides,
        }
    )


def test_unset_update_calibration_parameters_is_left_out() -> None:
    # Stored plans and their review digests carry the key only when a call sets it.
    settings = ResolvedTaskCallSettings.model_validate({"run": {}, "input": {}})

    assert settings.model_dump(mode="json") == {"run": {}, "input": {}}


def test_set_update_calibration_parameters_is_kept() -> None:
    raw = {"run": {"shots": {"value": 1024}}, "input": {}, "update_calibration_parameters": False}

    assert ResolvedTaskCallSettings.model_validate(raw).model_dump(mode="json") == raw


def test_stored_step_dump_round_trips() -> None:
    stored = {
        "index": 2,
        "type": "FilterByStatus",
        "name": "FilterByStatus",
        "step_id": None,
        "kind": "transform",
        "tasks": [],
        "calls": [],
        "reference": {"step": "rabi", "call_id": None},
    }

    assert ResolvedCalibrationStep.model_validate(stored).model_dump(mode="json") == stored


def test_unknown_kind_is_rejected() -> None:
    with pytest.raises(ValidationError):
        _step(kind="measurement")


def test_unknown_on_failure_is_rejected() -> None:
    with pytest.raises(ValidationError):
        ResolvedTaskCall.model_validate(
            {"call_id": "a", "name": "CheckRabi", "on_failure": "retry", "settings": {}}
        )
