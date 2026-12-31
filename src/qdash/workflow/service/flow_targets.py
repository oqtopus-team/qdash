"""Read explicit UI target overrides without changing workflow source or signatures."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.common.manual_rounds import MANUAL_TARGET_OVERRIDE_REASON
from qdash.datamodel.calibration_spec import (
    CalibrationSpecTargets,
    TwoQubitStep,
    step_manual_rounds,
    step_name,
)
from qdash.datamodel.flow_targets import TARGET_CONTEXT_KEY, FlowTargetOverride

if TYPE_CHECKING:
    from qdash.datamodel.calibration_spec import CalibrationSpec


def read_target_override() -> FlowTargetOverride | None:
    """Read only the current flow's override; isolated child tasks keep their subsets."""
    try:
        from prefect.context import FlowRunContext
    except ImportError:
        return None

    context = FlowRunContext.get()
    if context is None or context.flow_run is None:
        return None
    value = context.flow_run.context.get(TARGET_CONTEXT_KEY)
    return FlowTargetOverride.model_validate(value) if value is not None else None


def override_target(
    target: CalibrationSpecTargets, override: FlowTargetOverride | None
) -> CalibrationSpecTargets:
    """Replace the run's initial targets only, preserving later filtering steps."""
    if override is None:
        return target
    if override.coupling_pairs is not None:
        if target.kind != "pairs":
            raise ValueError("Coupling pair overrides require CouplingTargets")
    elif target.kind == "pairs":
        raise ValueError("Execution target overrides require MuxTargets or QubitTargets")
    return targets_from_override(override)


def targets_from_override(override: FlowTargetOverride) -> CalibrationSpecTargets:
    """Build fresh targets so caller mutation cannot alter the run context."""
    if override.mux_ids is not None:
        return CalibrationSpecTargets(
            mux_ids=list(override.mux_ids), exclude_qids=list(override.exclude_qids)
        )
    if override.coupling_pairs is not None:
        return CalibrationSpecTargets(pairs=[list(pair) for pair in override.coupling_pairs])
    return CalibrationSpecTargets(qids=list(override.qids or []))


def override_run(spec: CalibrationSpec, override: FlowTargetOverride | None) -> CalibrationSpec:
    """``spec`` on the override's targets; its steps never change, nor does ``spec`` itself.

    A run with a ``manual`` step rejects every override: its rounds name
    their own targets and are never regrouped.

    A coupling override replaces the initial ``CouplingTargets``. Automatic
    two-qubit steps and ``GenerateCRSchedule`` then group exactly the selected
    directed pairs, so the run needs at least one two-qubit step.
    """
    if override is None:
        return spec
    manual = [step_name(step) for step in spec.steps if step_manual_rounds(step) is not None]
    if manual:
        # Never replace written rounds with other targets or generated groups.
        raise ValueError(f"{MANUAL_TARGET_OVERRIDE_REASON} Manual steps: {', '.join(manual)}")
    targets = override_target(spec.targets, override)
    if override.coupling_pairs is not None and not any(
        isinstance(step, TwoQubitStep) for step in spec.steps
    ):
        raise ValueError("Coupling pair overrides require a TwoQubit step")
    return spec.model_copy(update={"targets": targets})
