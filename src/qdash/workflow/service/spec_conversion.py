"""Convert calibration specs and :mod:`qdash.calibration` definitions to runtime objects, and
plan the hardware reservation of a run's steps.

Every route into a calibration — the system calibration run flow
(``flows/calibration_run_flow.py``) and a workflow passing :mod:`qdash.calibration`
definitions to ``CalibrationSession.run`` — converts targets and steps here, so a spec
and a definition mean the same thing. A run reads its steps from the spec; only a barrier
gets a runtime step (:func:`build_barrier_step`), when it runs. Nothing in a spec can reach
code outside this mapping.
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
from qdash.common.execution_resources import (
    ExecutionResourceScope,
    merge_resource_scopes,
    resolve_execution_resource_scope,
)
from qdash.common.mux_mapping import MuxMappingError
from qdash.datamodel.calibration_spec import (
    HARDWARE_BATCH_MODES,
    BringUpStep,
    CalibrationSpec,
    CalibrationSpecStep,
    CalibrationSpecTargets,
    ConfigureAllStep,
    FilterByMetricStep,
    FilterByStatusStep,
    GenerateCRScheduleStep,
    OneQubitStep,
    step_calls,
    step_manual_rounds,
)
from qdash.datamodel.one_qubit_execution_mode import validate_one_qubit_execution_mode
from qdash.datamodel.task_call import worker_call
from qdash.workflow.backends.adapters import resource_wiring_path
from qdash.workflow.service.steps import (
    BringUp,
    ConfigureAll,
    FilterByMetric,
    FilterByStatus,
    GenerateCRSchedule,
    OneQubit,
    Step,
)
from qdash.workflow.service.targets import CouplingTargets, MuxTargets, QubitTargets, Target

if TYPE_CHECKING:
    from qdash.common.mux_mapping import MuxMapping

__all__ = [
    "build_barrier_step",
    "build_target",
    "build_targets",
    "plan_run_resources",
    "runtime_target",
    "spec_of_steps",
    "spec_targets",
    "validated_steps",
]

_STEP_ADAPTER: TypeAdapter[CalibrationSpecStep] = TypeAdapter(CalibrationSpecStep)

# -- Target conversion ----------------------------------------------------------------


def spec_targets(targets: Any) -> CalibrationSpecTargets:
    """The spec form of ``targets`` (a spec model, definition, mapping, or runtime target).

    Raises:
        TypeError: ``targets`` is not a target definition, spec mapping, or runtime target.
        ValueError: ``targets`` is a runtime target with no spec form (only qubit, MUX,
            and coupling targets have one).
    """
    if isinstance(targets, CalibrationSpecTargets):
        return targets
    if isinstance(targets, CalibrationTargets | Mapping):
        return CalibrationSpecTargets.model_validate(targets_spec(targets))
    if isinstance(targets, Target):
        if isinstance(targets, CouplingTargets):
            return CalibrationSpecTargets(pairs=[[c, t] for c, t in targets.pairs])
        if isinstance(targets, MuxTargets):
            return CalibrationSpecTargets(
                mux_ids=list(targets.mux_ids), exclude_qids=list(targets.exclude_qids)
            )
        if isinstance(targets, QubitTargets):
            return CalibrationSpecTargets(qids=list(targets.qids))
        msg = f"A calibration runs on qubit, MUX or coupling targets, not {type(targets).__name__}"
        raise ValueError(msg)
    raise TypeError(
        "targets must be QubitTargets, MuxTargets or CouplingTargets from qdash.calibration, "
        f"got {type(targets).__name__}"
    )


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


def build_targets(spec: CalibrationSpec) -> Target:
    """The Target the spec starts from."""
    return build_target(spec.targets)


def runtime_target(targets: Any) -> Target:
    """The runtime target of a definition, spec model/mapping, or a runtime target as it is."""
    if isinstance(targets, Target):
        return targets
    if isinstance(targets, CalibrationSpecTargets):
        return build_target(targets)
    if isinstance(targets, CalibrationTargets | Mapping):
        return build_target(CalibrationSpecTargets.model_validate(targets_spec(targets)))
    raise TypeError(
        "targets must be QubitTargets, MuxTargets or CouplingTargets from qdash.calibration, "
        f"got {type(targets).__name__}"
    )


# -- Step and spec conversion ---------------------------------------------------------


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


def build_barrier_step(step: CalibrationSpecStep) -> Step:
    """The runtime step of a spec step that runs as a barrier, built when it runs.

    The scheduler runs every other step straight from the spec. Task calls are passed
    through unchanged.

    Raises:
        ValueError: The scheduler runs the step itself: a ``TwoQubit``, or a ``OneQubit``
            outside the hardware modes (:data:`HARDWARE_BATCH_MODES`).
    """
    if isinstance(step, ConfigureAllStep):
        return ConfigureAll(
            mux_ids=list(step.mux_ids) if step.mux_ids is not None else None,
            call=step.call,
            step_id=step.step_id,
        )
    if isinstance(step, BringUpStep):
        return BringUp(
            tasks=step_calls(step),
            execution_mode=step.execution_mode,
            continue_on_failure=step.continue_on_failure,
            max_parallel_workers=step.max_parallel_workers,
            step_id=step.step_id,
        )
    if isinstance(step, OneQubitStep) and step.execution_mode in HARDWARE_BATCH_MODES:
        return OneQubit(
            tasks=list(step.tasks),
            execution_mode=validate_one_qubit_execution_mode(step.execution_mode),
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
    raise ValueError(f"the scheduler runs this step itself, not as a barrier: {step!r}")


def validated_steps(steps: Sequence[Any]) -> list[CalibrationSpecStep]:
    """Each definition or spec mapping of ``steps`` validated by the server's step model, once
    (an iterator in it is read once).

    Step-chain validation runs once when :func:`spec_of_steps` builds the
    :class:`CalibrationSpec`.

    Raises:
        ValueError: A step is invalid, or is a runtime ``Step`` (a custom ``Step`` subclass,
            say), which has no spec to lower.
        TypeError: A step is neither a definition nor a mapping.
    """
    runtime_only = [type(step).__name__ for step in steps if isinstance(step, Step)]
    if runtime_only:
        msg = (
            "A calibration runs only calibration spec steps (qdash.calibration definitions "
            f"or spec mappings); runtime steps {runtime_only} have no spec to lower. Custom "
            "Step subclasses are no longer supported: express the step with the built-in "
            "steps (OneQubit, TwoQubit, BringUp, filters, ConfigureAll)"
        )
        raise ValueError(msg)
    return [_validated_step(step, index) for index, step in enumerate(steps)]


def _validated_step(step: Any, index: int) -> CalibrationSpecStep:
    if not isinstance(step, ExecutionStep | Mapping):
        raise TypeError(
            f"steps[{index}] must be a step from qdash.calibration, got {type(step).__name__}"
        )
    return _spec_step(step, index)


def spec_of_steps(targets: Any, steps: Sequence[CalibrationSpecStep]) -> CalibrationSpec:
    """The calibration spec of :func:`validated_steps` on ``targets``, as planning lowers it.

    Resolves ``targets`` directly to :class:`CalibrationSpecTargets` without round-tripping
    through a runtime :class:`Target`.

    Raises:
        TypeError: ``targets`` is not a recognized target type.
        ValueError: The targets have no spec form, or the step chain is invalid.
    """
    return CalibrationSpec.model_validate(
        {
            "spec_version": 3,
            "targets": spec_targets(targets),
            "steps": list(steps),
        }
    )


# -- Hardware resource reservation planning -------------------------------------------


def plan_run_resources(
    chip_id: str,
    targets: Target,
    spec: CalibrationSpec,
    *,
    mux_mapping: MuxMapping | None = None,
    backend_name: str | None = None,
) -> ExecutionResourceScope:
    """The hardware a run of ``spec`` on ``targets`` reserves for all of its steps.

    The run's targets, plus what a step names itself: the MUXes of a ``ConfigureAll`` and
    the qubits of manual rounds. Every other step runs on the run's targets or fewer.

    ``mux_mapping`` is the chip's MUX membership; without it the legacy
    ``qid // 4`` mapping applies. Targets outside the mapping reserve the chip.
    ``backend_name`` selects the wiring file MUX targets resolve through; the
    default backend if None.
    """
    wiring_path = resource_wiring_path(chip_id, backend_name)

    def scope_of(parameters: dict[str, Any]) -> ExecutionResourceScope:
        return resolve_execution_resource_scope(
            chip_id, parameters, wiring_path=wiring_path, mux_mapping=mux_mapping
        )

    try:
        qids = targets.to_qids(chip_id, mux_mapping=mux_mapping, backend_name=backend_name)
    except MuxMappingError:
        return ExecutionResourceScope(chip_id, exclusive=True)
    scope = scope_of({"qids": qids})
    for step in spec.steps:
        if isinstance(step, ConfigureAllStep) and step.mux_ids is not None:
            scope = merge_resource_scopes(scope, scope_of({"mux_ids": step.mux_ids}))
        manual = step_manual_rounds(step)
        if manual is not None:
            named = [
                qid
                for round_ in manual[1]
                for target in round_
                for qid in ((target,) if isinstance(target, str) else target)
            ]
            scope = merge_resource_scopes(scope, scope_of({"qids": named}))
    return scope
