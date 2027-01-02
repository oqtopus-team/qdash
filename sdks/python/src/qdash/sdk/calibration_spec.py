"""Calibration spec definitions, version 4.

:class:`CalibrationSpec` and the step models re-exported here (``OneQubitStep`` and the others)
are strict models generated from the API's OpenAPI document into
``qdash.sdk._generated._authoring`` (unknown fields, patterns, constants and defaults are
enforced locally); :class:`CalibrationSpec` fixes ``spec_version``. :class:`TaskCall`,
:class:`QubitTargets`, :class:`MuxTargets` and :class:`OneQubit` are the shared
definitions of :mod:`qdash.calibration`. Building them checks only the structure
the schema describes, such as required fields, ID patterns and literal values. Whether a
spec can run, including task names, call ID uniqueness, step order and calibration data,
is decided by the server's validate and execute routes.

Defining a spec has no effects: no request is sent and nothing runs until
``Chip.validate_calibration``, ``Chip.calibrate``, ``QDash.calibration_runs.validate`` or
``QDash.calibration_runs.execute`` is called.

This module is the wire-level layer. Write calibrations with the shared definitions of
:mod:`qdash.calibration` (re-exported by :mod:`qdash.sdk.calibration`) and run them with
:class:`qdash.sdk.CalibrationSession`; :class:`CalibrationSpec` accepts those definitions too.

Any other step type can be passed as its generated model, re-exported here (for example
``TwoQubitStep(type="TwoQubit", tasks=[...])``), or as a plain dictionary in the spec's JSON form.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal

from pydantic import model_validator

from qdash.calibration import (
    CalibrationTargets,
    ExecutionStep,
    MuxTargets,
    OneQubit,
    QubitTargets,
    TaskCall,
)
from qdash.calibration.steps import OneQubitStepExecutionMode as OneQubitExecutionMode
from qdash.sdk import sweep
from qdash.sdk._generated._authoring import (
    BarrierStep,
    BringUpStep,
    CalibrationSpecTargets,
    ConfigureAllStep,
    FilterByMetricStep,
    FilterByStatusStep,
    GenerateCRScheduleStep,
    OneQubitStep,
    TaskSettings,
    TwoQubitStep,
)
from qdash.sdk._generated._authoring import CalibrationSpec as GeneratedCalibrationSpec

if TYPE_CHECKING:
    from pydantic import BaseModel

__all__ = [
    "BarrierStep",
    "BringUpStep",
    "CalibrationSpec",
    "CalibrationSpecInput",
    "CalibrationSpecTargets",
    "ConfigureAllStep",
    "FilterByMetricStep",
    "FilterByStatusStep",
    "GenerateCRScheduleStep",
    "MuxTargets",
    "OnFailure",
    "OneQubit",
    "OneQubitExecutionMode",
    "OneQubitStep",
    "QubitTargets",
    "Qubits",
    "TaskCall",
    "TaskSettings",
    "TwoQubitStep",
    "sweep",
    "to_spec",
]

OnFailure = Literal["continue", "stop"]


Qubits = QubitTargets
"""The earlier name of :class:`QubitTargets`; the same class."""


class CalibrationSpec(GeneratedCalibrationSpec):
    """A calibration spec, version 4.

    Targets and steps may also be the shared definitions of :mod:`qdash.calibration`; they
    are written in their spec JSON, with only the fields that were set.
    """

    spec_version: Literal[4] = 4

    @model_validator(mode="before")
    @classmethod
    def _shared_definitions(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        converted = dict(data)
        for key in ("targets", "steps"):
            if key in converted:
                converted[key] = _plain(converted[key])
        return converted

    if TYPE_CHECKING:

        def __init__(
            self,
            *,
            targets: CalibrationSpecTargets | CalibrationTargets | Mapping[str, Any],
            steps: Sequence[BaseModel | Mapping[str, Any]],
            name: str = ...,
            default_run_parameters: Mapping[str, Any] = ...,
            tags: Sequence[str] = ...,
            spec_version: Literal[4] = 4,
        ) -> None: ...

    def to_spec(self) -> dict[str, Any]:
        """The spec as the JSON object the validate and execute routes accept."""
        return to_spec(self)


def _plain(value: Any) -> Any:
    """Shared definitions anywhere in ``value`` as their spec JSON; anything else as it is."""
    if isinstance(value, CalibrationTargets | ExecutionStep | TaskCall):
        return value.to_spec()
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    return value


CalibrationSpecInput = GeneratedCalibrationSpec | Mapping[str, Any]
"""A :class:`CalibrationSpec` (or its generated base model), or a spec as a mapping."""


def to_spec(spec: CalibrationSpecInput) -> dict[str, Any]:
    """Serialize a calibration spec to the JSON object the API accepts.

    A model is written with only the fields that were set, plus ``spec_version`` and each
    step's ``type``, so server defaults apply to everything left out. A mapping is copied
    unchanged and is not checked locally; the server reports its problems, including the
    changes an older spec version needs.
    """
    if not isinstance(spec, GeneratedCalibrationSpec):
        if not isinstance(spec, Mapping):
            raise TypeError(
                f"spec must be a CalibrationSpec or a mapping, got {type(spec).__name__}"
            )
        return dict(spec)
    payload: dict[str, Any] = {
        "spec_version": spec.spec_version,
        **spec.model_dump(mode="json", exclude_unset=True),
    }
    for step_json, step in zip(payload["steps"], spec.steps, strict=True):
        step_json["type"] = step.type
    return payload
