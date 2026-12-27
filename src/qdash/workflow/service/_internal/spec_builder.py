"""Mapping of a calibration spec onto the worker's runtime targets and steps.

The system calibration run flow (``_internal/flows/calibration_run_flow.py``) and the
:mod:`qdash.calibration` definitions a workflow passes to ``CalibrationSession.run``
(``_internal/definitions.py``) both build their Step objects here, so a spec and a
definition mean the same thing. Nothing in a spec can reach code outside this mapping.
"""

from __future__ import annotations

from typing import Any

from qdash.datamodel.calibration_spec import (
    BringUpStep,
    CalibrationSpec,
    CalibrationSpecStep,
    CalibrationSpecTargets,
    ConfigureAllStep,
    FilterByMetricStep,
    FilterByStatusStep,
    GenerateCRScheduleStep,
    OneQubitStep,
    TwoQubitStep,
)
from qdash.workflow.service.steps import (
    BringUp,
    ConfigureAll,
    FilterByMetric,
    FilterByStatus,
    GenerateCRSchedule,
    OneQubit,
    Step,
    TwoQubit,
)
from qdash.workflow.service.targets import CouplingTargets, MuxTargets, QubitTargets, Target

__all__ = ["build_step", "build_steps", "build_target", "build_targets"]


def build_targets(spec: CalibrationSpec) -> Target:
    """The Target the spec starts from."""
    return build_target(spec.targets)


def build_target(targets: CalibrationSpecTargets) -> Target:
    """The runtime Target of a spec's ``targets``; pairs keep their direction."""
    if targets.mux_ids is not None and len(targets.mux_ids) > 0:
        return MuxTargets(mux_ids=list(targets.mux_ids), exclude_qids=list(targets.exclude_qids))
    if targets.pairs is not None and len(targets.pairs) > 0:
        return CouplingTargets(pairs=[(control, target) for control, target in targets.pairs])
    # the spec validator guarantees exactly one kind
    if targets.qids is None:
        raise RuntimeError("targets.qids is not set")
    return QubitTargets(qids=list(targets.qids))


def _qubit_rounds(rounds: list[list[str]] | None) -> list[list[str]] | None:
    return [list(round_) for round_ in rounds] if rounds is not None else None


def _two_qubit_mode(step: TwoQubitStep) -> dict[str, Any]:
    """Mode arguments: manual rounds as tuples, or the automatic group cap."""
    if step.execution_mode == "manual":
        rounds = [[(pair[0], pair[1]) for pair in round_] for round_ in step.rounds or []]
        return {"execution_mode": "manual", "rounds": rounds}
    return {"execution_mode": "automatic", "max_parallel_ops": step.max_parallel_ops}


def build_step(step: CalibrationSpecStep) -> Step:
    """The Step object for one spec entry.

    Task calls are passed through unchanged; the Step classes apply the same
    defaults and call id rules as the spec.
    """
    if isinstance(step, ConfigureAllStep):
        return ConfigureAll(
            mux_ids=list(step.mux_ids) if step.mux_ids is not None else None,
            call=step.call,
            step_id=step.step_id,
        )
    if isinstance(step, BringUpStep):
        if step.tasks is not None:
            return BringUp(
                tasks=list(step.tasks),
                execution_mode=step.execution_mode,
                continue_on_failure=step.continue_on_failure,
                max_parallel_workers=step.max_parallel_workers,
                step_id=step.step_id,
            )
        return BringUp(
            execution_mode=step.execution_mode,
            continue_on_failure=step.continue_on_failure,
            max_parallel_workers=step.max_parallel_workers,
            step_id=step.step_id,
        )
    if isinstance(step, OneQubitStep):
        return OneQubit(
            tasks=list(step.tasks),
            execution_mode=step.execution_mode,
            rounds=_qubit_rounds(step.rounds),
            continue_on_failure=step.continue_on_failure,
            max_parallel_workers=step.max_parallel_workers,
            step_id=step.step_id,
        )
    if isinstance(step, FilterByStatusStep):
        return FilterByStatus(step=step.step, call_id=step.call_id)
    if isinstance(step, FilterByMetricStep):
        return FilterByMetric(
            metric=step.metric,
            threshold=step.threshold,
            step=step.step,
            call_id=step.call_id,
        )
    if isinstance(step, GenerateCRScheduleStep):
        return GenerateCRSchedule(max_parallel_ops=step.max_parallel_ops, inverse=step.inverse)
    if isinstance(step, TwoQubitStep):
        return TwoQubit(
            tasks=list(step.tasks),
            **_two_qubit_mode(step),
            continue_on_failure=step.continue_on_failure,
            step_id=step.step_id,
        )
    raise ValueError(f"unsupported calibration spec step: {step!r}")


def build_steps(spec: CalibrationSpec) -> list[Step]:
    """Step objects for the whole spec, in order."""
    return [build_step(step) for step in spec.steps]
