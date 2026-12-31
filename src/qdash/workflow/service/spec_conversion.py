"""Convert calibration specs and :mod:`qdash.calibration` definitions to runtime objects, and
plan the hardware reservation of a run's steps.

Every route into a calibration — the system calibration run flow
(``flows/calibration_run_flow.py``) and a workflow passing :mod:`qdash.calibration`
definitions to ``CalibrationSession.run`` — converts targets and steps here, so a spec
and a definition mean the same thing. Nothing in a spec can reach code outside this
mapping.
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
    check_step_chain,
    step_chain_error,
    step_chain_item,
)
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
    TwoQubit,
)
from qdash.workflow.service.steps.sequence import chain_item
from qdash.workflow.service.targets import CouplingTargets, MuxTargets, QubitTargets, Target

if TYPE_CHECKING:
    from qdash.common.mux_mapping import MuxMapping

__all__ = [
    "build_step",
    "build_steps",
    "build_target",
    "build_targets",
    "built_steps",
    "plan_run_resources",
    "runtime_step",
    "runtime_steps",
    "runtime_target",
    "spec_of_steps",
    "spec_targets",
    "validated_steps",
]

_STEP_ADAPTER: TypeAdapter[CalibrationSpecStep] = TypeAdapter(CalibrationSpecStep)

_TARGET_SCOPED_STEPS: frozenset[type[Step]] = frozenset(
    {
        BringUp,
        OneQubit,
        TwoQubit,
        FilterByMetric,
        FilterByStatus,
        GenerateCRSchedule,
    }
)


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


def runtime_step(step: Any, index: int) -> Step:
    """The runtime step of one definition or spec mapping; a runtime step as it is."""
    if isinstance(step, Step):
        return step
    if isinstance(step, ExecutionStep | Mapping):
        return build_step(_spec_step(step, index))
    raise TypeError(
        f"steps[{index}] must be a step from qdash.calibration, got {type(step).__name__}"
    )


def runtime_steps(steps: Sequence[Any]) -> list[Step]:
    """The runtime steps of a list of definitions, spec mappings and runtime steps."""
    if isinstance(steps, str | bytes) or not isinstance(steps, Sequence):
        raise TypeError("steps must be a list of steps")
    return [runtime_step(step, index) for index, step in enumerate(steps)]


def validated_steps(steps: Sequence[Any]) -> list[Step | CalibrationSpecStep]:
    """Each definition or spec mapping of ``steps`` validated by the server's step model, once
    (an iterator in it is read once), and each runtime step passed through.

    Step-chain validation runs once when :func:`spec_of_steps` builds the
    :class:`CalibrationSpec`.

    Raises:
        ValueError: A step is invalid.
        TypeError: A step is neither a definition, a mapping nor a runtime step.
    """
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
    # Normal definition-only lists are checked once when CalibrationSpec is built; only a
    # mixed list of runtime steps and definitions needs the cross-type check here so a
    # broken targets_from reference is reported before runtime steps are rejected.
    if any(isinstance(step, Step) for step in validated) and any(
        not isinstance(step, Step) for step in validated
    ):
        items = [
            chain_item(step) if isinstance(step, Step) else step_chain_item(step)
            for step in validated
        ]
        problems = check_step_chain(items).problems
        if problems:
            raise ValueError("; ".join(step_chain_error(problem) for problem in problems))
    return validated


def built_steps(validated: Sequence[Step | CalibrationSpecStep]) -> list[Step]:
    """The runtime steps of :func:`validated_steps`, built without validating anything again."""
    return [step if isinstance(step, Step) else build_step(step) for step in validated]


def spec_of_steps(targets: Any, steps: Sequence[Any]) -> CalibrationSpec:
    """The calibration spec of validated spec ``steps`` on ``targets``, as planning lowers it.

    Resolves ``targets`` directly to :class:`CalibrationSpecTargets` without round-tripping
    through a runtime :class:`Target`.

    Raises:
        TypeError: ``targets`` is not a recognized target type.
        ValueError: A step is a runtime ``Step`` (a custom ``Step`` subclass, say), which has
            no spec to lower, the targets have no spec form, or the step chain is invalid.
    """
    resolved_targets = spec_targets(targets)
    runtime_only = [type(step).__name__ for step in steps if isinstance(step, Step)]
    if runtime_only:
        msg = (
            "A calibration runs only calibration spec steps (qdash.calibration definitions "
            f"or spec mappings); runtime steps {runtime_only} have no spec to lower. Custom "
            "Step subclasses are no longer supported: express the step with the built-in "
            "steps (OneQubit, TwoQubit, BringUp, filters, ConfigureAll)"
        )
        raise ValueError(msg)
    return CalibrationSpec.model_validate(
        {
            "spec_version": 3,
            "targets": resolved_targets,
            "steps": list(steps),
        }
    )


# -- Hardware resource reservation planning -------------------------------------------


def plan_run_resources(
    chip_id: str,
    targets: Target,
    steps: Sequence[Step],
    muxes: list[int] | None = None,
    *,
    mux_mapping: MuxMapping | None = None,
    backend_name: str | None = None,
) -> ExecutionResourceScope:
    """Union known step targets; unknown steps conservatively reserve the chip.

    Only exact built-in step classes have known target semantics. Subclasses and
    custom steps may touch additional hardware and therefore require exclusivity.
    No step is executed to discover its resource requirements.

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
    if muxes is not None:
        scope = merge_resource_scopes(scope, scope_of({"mux_ids": muxes}))
    for step in steps:
        if isinstance(step, ConfigureAll) and type(step) is ConfigureAll:
            if step.mux_ids is not None:
                scope = merge_resource_scopes(scope, scope_of({"mux_ids": step.mux_ids}))
        elif type(step) not in _TARGET_SCOPED_STEPS:
            return ExecutionResourceScope(chip_id, exclusive=True)
        manual = getattr(step, "rounds", None) if type(step) in _TARGET_SCOPED_STEPS else None
        if manual and getattr(step, "execution_mode", None) == "manual":
            # Manual rounds name their own qubits; reserve them too.
            qids = [
                qid
                for round_ in manual
                for target in round_
                for qid in ((target,) if isinstance(target, str) else target)
            ]
            scope = merge_resource_scopes(scope, scope_of({"qids": qids}))
    return scope
