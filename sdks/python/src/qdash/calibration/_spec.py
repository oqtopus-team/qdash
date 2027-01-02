"""Serializing targets and steps to a calibration spec, version 4."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from qdash.calibration.steps import ExecutionStep
from qdash.calibration.targets import CalibrationTargets, targets_from_rounds

__all__ = ["SPEC_VERSION", "calibration_spec", "step_spec", "targets_spec"]

SPEC_VERSION = 4


def targets_spec(targets: Any) -> dict[str, Any]:
    """The ``targets`` JSON object of a target definition, a spec model or a mapping."""
    if isinstance(targets, CalibrationTargets):
        return targets.to_spec()
    if isinstance(targets, Mapping):
        return dict(targets)
    dump = getattr(targets, "model_dump", None)
    if callable(dump):
        return dict(dump(mode="json", exclude_unset=True))
    raise TypeError(
        "targets must be QubitTargets, MuxTargets, CouplingTargets or a mapping, "
        f"got {type(targets).__name__}"
    )


def step_spec(step: Any) -> dict[str, Any]:
    """The JSON object of one step: a step definition, a spec model with ``type``, or a mapping."""
    if isinstance(step, ExecutionStep):
        return step.to_spec()
    if isinstance(step, Mapping):
        return dict(step)
    dump = getattr(step, "model_dump", None)
    step_type = getattr(step, "type", None)
    if callable(dump) and isinstance(step_type, str):
        return {**dump(mode="json", exclude_unset=True), "type": step_type}
    raise TypeError(
        f"steps must be qdash.calibration step definitions or mappings, got {type(step).__name__}"
    )


def calibration_spec(
    targets: Any = None,
    steps: Sequence[Any] | None = None,
    *,
    name: str | None = None,
    default_run_parameters: Mapping[str, Any] | None = None,
    tags: Sequence[str] | None = None,
) -> dict[str, Any]:
    """The calibration spec JSON for ``targets`` and ``steps``; unset options are left out.

    Omitted ``targets`` are the ones the first step's ``rounds`` name (see
    :func:`~qdash.calibration.targets.targets_from_rounds`). Sweeps in
    ``default_run_parameters`` are written in their wire form.

    Raises:
        TypeError: ``steps`` is not a list of steps.
        ValueError: ``targets`` is omitted and the first step lists no rounds.
    """
    if steps is None or isinstance(steps, str | bytes) or not isinstance(steps, Sequence):
        raise TypeError("steps must be a list of steps")
    if targets is None:
        if not steps:
            raise ValueError("targets are omitted and there is no step to take them from")
        targets = targets_from_rounds(steps[0])
    spec: dict[str, Any] = {
        "spec_version": SPEC_VERSION,
        "targets": targets_spec(targets),
        "steps": [step_spec(step) for step in steps],
    }
    if name is not None:
        spec["name"] = name
    if default_run_parameters is not None:
        spec["default_run_parameters"] = {
            str(key): dict(value) if isinstance(value, Mapping) else value
            for key, value in default_run_parameters.items()
        }
    if tags is not None:
        spec["tags"] = list(tags)
    return spec
