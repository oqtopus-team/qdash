"""Turning :mod:`qdash.calibration` definitions into the worker's runtime targets and steps.

A definition is serialized to the calibration spec's JSON, validated with the server's spec
model and built by :func:`~qdash.workflow.service._internal.spec_builder.build_step`, exactly as a
spec the SDK sent is, so a definition means the same thing in a script and in a workflow.

Runtime targets and steps (``qdash.workflow.service.targets``, ``qdash.workflow.service.steps``,
and custom ``Step`` subclasses) pass through unchanged: that is the worker-only path for
custom steps and for saved flows written before the shared definitions.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from pydantic import TypeAdapter

from qdash.calibration import (
    CalibrationTargets,
    ExecutionStep,
    TaskCall,
    step_spec,
    targets_spec,
)
from qdash.datamodel.calibration_spec import (
    CalibrationSpecStep,
    CalibrationSpecTargets,
    StepChainItem,
)
from qdash.datamodel.task_call import worker_call

if TYPE_CHECKING:
    from qdash.workflow.service.steps.base import Step
    from qdash.workflow.service.targets import Target

__all__ = [
    "built_steps",
    "check_definition_chain",
    "runtime_steps",
    "runtime_target",
    "validated_steps",
]

_STEP_ADAPTER: TypeAdapter[CalibrationSpecStep] = TypeAdapter(CalibrationSpecStep)


def runtime_target(targets: Any) -> Target:
    """The runtime target of a definition, a spec mapping, or a runtime target as it is."""
    from qdash.workflow.service._internal.spec_builder import build_target
    from qdash.workflow.service.targets import Target

    if isinstance(targets, Target):
        return targets
    if isinstance(targets, CalibrationTargets | Mapping):
        return build_target(CalibrationSpecTargets.model_validate(targets_spec(targets)))
    raise TypeError(
        "targets must be QubitTargets, MuxTargets or CouplingTargets from qdash.calibration, "
        f"got {type(targets).__name__}"
    )


def _worker_value(value: Any) -> Any:
    if isinstance(value, TaskCall):
        return worker_call(value)
    if isinstance(value, list):
        return [_worker_value(item) for item in value]
    return value


def _spec_step(step: ExecutionStep | Mapping[str, Any], index: int) -> CalibrationSpecStep:
    """One definition or spec mapping, validated by the server's step model."""
    # The fields that were set, as written: calls become the worker's validated calls with
    # their sweeps, as a runtime step receives them; the fields and defaults are those of
    # the JSON the SDK sends.
    data = (
        {
            "type": step.type,
            **{name: _worker_value(getattr(step, name)) for name in step.model_fields_set},
        }
        if isinstance(step, ExecutionStep)
        else step_spec(step)
    )
    try:
        return _STEP_ADAPTER.validate_python(data)
    except ValueError as exc:
        raise ValueError(f"steps[{index}]: {exc}") from exc


def runtime_step(step: Any, index: int) -> Step:
    """The runtime step of one definition or spec mapping; a runtime step as it is."""
    from qdash.workflow.service._internal.spec_builder import build_step
    from qdash.workflow.service.steps.base import Step

    if isinstance(step, Step):
        return step
    if isinstance(step, ExecutionStep | Mapping):
        return build_step(_spec_step(step, index))
    raise TypeError(
        f"steps[{index}] must be a step from qdash.calibration, got {type(step).__name__}"
    )


def validated_steps(steps: Sequence[Any]) -> list[Step | CalibrationSpecStep]:
    """Each definition or spec mapping of ``steps`` validated by the server's step model, once
    (an iterator in it is read once), and each runtime step as it is; the list checked with
    the spec's step-chain rules when it holds a definition (see
    :func:`check_definition_chain`). :func:`built_steps` builds the runtime steps from it.

    Raises:
        ValueError: A step is invalid, or the chain breaks a rule.
        TypeError: A step is neither a definition, a mapping nor a runtime step.
    """
    from qdash.datamodel.calibration_spec import (
        check_step_chain,
        step_chain_error,
        step_chain_item,
    )
    from qdash.workflow.service.steps.base import Step
    from qdash.workflow.service.steps.sequence import chain_item

    validated: list[Step | CalibrationSpecStep] = []
    for index, step in enumerate(steps):
        if isinstance(step, Step):
            validated.append(step)
        elif isinstance(step, ExecutionStep | Mapping):
            validated.append(_spec_step(step, index))
        else:
            raise TypeError(
                f"steps[{index}] must be a step from qdash.calibration, got {type(step).__name__}"
            )
    if all(isinstance(step, Step) for step in validated):
        return validated
    items: list[StepChainItem] = [
        chain_item(step) if isinstance(step, Step) else step_chain_item(step) for step in validated
    ]
    problems = check_step_chain(items).problems
    if problems:
        raise ValueError("; ".join(step_chain_error(problem) for problem in problems))
    return validated


def built_steps(validated: Sequence[Step | CalibrationSpecStep]) -> list[Step]:
    """The runtime steps of :func:`validated_steps`, built without validating anything
    again."""
    from qdash.workflow.service._internal.spec_builder import build_step
    from qdash.workflow.service.steps.base import Step

    return [step if isinstance(step, Step) else build_step(step) for step in validated]


def check_definition_chain(steps: Sequence[Any]) -> None:
    """Check a list holding definitions or spec mappings with the spec's step-chain rules, as
    the server checks a spec: among them, that a step's ``targets_from`` names an earlier
    two-qubit step that plans its couplings, which runtime steps carry no trace of. Runtime
    steps in the list take part as the runtime check sees them, so a definition may name one
    (and is refused when it runs manual rounds); a list of runtime steps alone is left to
    the runtime steps' own check.

    Raises:
        ValueError: A step is invalid, or the chain breaks a rule.
        TypeError: A step is neither a definition, a mapping nor a runtime step.
    """
    validated_steps(steps)


def runtime_steps(steps: Sequence[Any]) -> list[Step]:
    """The runtime steps of a list of definitions, spec mappings and runtime steps."""
    if isinstance(steps, str | bytes) or not isinstance(steps, Sequence):
        raise TypeError("steps must be a list of steps")
    return [runtime_step(step, index) for index, step in enumerate(steps)]
