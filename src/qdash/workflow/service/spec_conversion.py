"""Convert :mod:`qdash.calibration` definitions to the calibration spec a run executes, and
read from that spec what the run needs: its qubits, plan, reservation and barrier steps.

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
    STEP_CATALOG,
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
    step_continue_on_failure,
    step_id,
    step_manual_rounds,
    step_name,
)
from qdash.datamodel.one_qubit_execution_mode import validate_one_qubit_execution_mode
from qdash.datamodel.task_call import calls_json, plan_digest, worker_call
from qdash.workflow.backends.adapters import resource_wiring_path
from qdash.workflow.planning.wiring import resolve_mux_targets
from qdash.workflow.service.barriers import (
    BringUp,
    ConfigureAll,
    FilterByMetric,
    FilterByStatus,
    GenerateCRSchedule,
    OneQubit,
    Step,
)

if TYPE_CHECKING:
    from qdash.common.mux_mapping import MuxMapping
    from qdash.workflow.service.types import (
        CalibrationPlanDict,
        PlanContentDict,
        PlannedStepDict,
    )

__all__ = [
    "build_barrier_step",
    "calibration_plan",
    "plan_run_resources",
    "resolve_target_qids",
    "spec_of_steps",
    "spec_targets",
    "validated_steps",
]

_STEP_ADAPTER: TypeAdapter[CalibrationSpecStep] = TypeAdapter(CalibrationSpecStep)

# -- Target conversion ----------------------------------------------------------------


def spec_targets(
    targets: CalibrationSpecTargets | CalibrationTargets | Mapping[str, Any],
) -> CalibrationSpecTargets:
    """The spec form of ``targets`` (a spec model, a definition or a spec mapping).

    Raises:
        TypeError: ``targets`` is none of them.
    """
    if isinstance(targets, CalibrationSpecTargets):
        return targets
    if isinstance(targets, CalibrationTargets | Mapping):
        return CalibrationSpecTargets.model_validate(targets_spec(targets))
    raise TypeError(
        "targets must be QubitTargets, MuxTargets or CouplingTargets from qdash.calibration, "
        f"got {type(targets).__name__}"
    )


def resolve_target_qids(
    targets: CalibrationSpecTargets,
    chip_id: str,
    *,
    mux_mapping: MuxMapping | None = None,
    backend_name: str | None = None,
) -> list[str]:
    """The qubits ``targets`` name on the chip.

    MUXes resolve through ``mux_mapping`` (without one, by the legacy convention: MUX N is
    qubits 4N..4N+3) and the wiring file of ``backend_name`` (the default backend's if
    None), less ``exclude_qids``.

    Raises:
        MuxMappingError: A MUX of a chip with a topology has no wiring.
    """
    if targets.kind == "mux_ids":
        found = resolve_mux_targets(
            chip_id,
            targets.mux_ids or [],
            exclude_qids=targets.exclude_qids,
            mux_mapping=mux_mapping,
            backend_name=backend_name,
        )
        return sorted(set(found))
    return targets.pair_qids() if targets.kind == "pairs" else list(targets.qids or [])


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


def spec_of_steps(
    targets: CalibrationSpecTargets | CalibrationTargets | Mapping[str, Any],
    steps: Sequence[CalibrationSpecStep],
) -> CalibrationSpec:
    """The calibration spec of :func:`validated_steps` on ``targets``, as planning lowers it.

    Raises:
        TypeError: ``targets`` is not a recognized target type.
        ValueError: The targets or the step chain are invalid.
    """
    return CalibrationSpec.model_validate(
        {
            "spec_version": 3,
            "targets": spec_targets(targets),
            "steps": list(steps),
        }
    )


# -- Recorded plan --------------------------------------------------------------------


def calibration_plan(
    spec: CalibrationSpec,
    *,
    task_parameters: dict[str, dict[str, Any]],
    default_run_parameters: dict[str, Any],
) -> CalibrationPlanDict:
    """The validated plan recorded in every step Execution's note.

    Lists each step's step_id and its resolved calls together with the
    workflow's per-task defaults and shared run defaults, and a digest of all
    of it that identifies this plan version on every task result
    (``invocation.plan_digest``). Each task result's own run and input
    parameter snapshots stay the record of what actually ran; the plan alone
    does not recreate hardware or calibration state.
    """
    planned: list[PlannedStepDict] = []
    for index, step in enumerate(spec.steps, start=1):
        entry: PlannedStepDict = {
            "index": index,
            "name": step_name(step),
            "type": step.type,
            "kind": STEP_CATALOG[step.type].kind,
        }
        own_id = step_id(step)
        if own_id is not None:
            entry["step_id"] = own_id
            entry["continue_on_failure"] = step_continue_on_failure(step)
            entry["calls"] = calls_json(step_calls(step))
        else:
            reference = {
                key: getattr(step, key)
                for key in ("step", "call_id", "metric", "threshold")
                if getattr(step, key, None) is not None
            }
            if reference:
                entry["reference"] = reference
        planned.append(entry)
    plan: PlanContentDict = {
        "steps": planned,
        "task_parameters": task_parameters,
        "default_run_parameters": default_run_parameters,
    }
    return {"digest": plan_digest(plan), **plan}


# -- Hardware resource reservation planning -------------------------------------------


def plan_run_resources(
    chip_id: str,
    spec: CalibrationSpec,
    *,
    mux_mapping: MuxMapping | None = None,
    backend_name: str | None = None,
    resolved_qids: Sequence[str] | None = None,
) -> ExecutionResourceScope:
    """The hardware a run of ``spec`` reserves for all of its steps.

    The spec's targets, plus what a step names itself: the MUXes of a ``ConfigureAll`` and
    the qubits of manual rounds. Every other step runs on the run's targets or fewer.

    ``mux_mapping`` is the chip's MUX membership; without it the legacy
    ``qid // 4`` mapping applies. Targets outside the mapping reserve the chip.
    ``backend_name`` selects the wiring file MUX targets resolve through; the
    default backend if None. ``resolved_qids`` are the targets' qubits when the caller
    already resolved them (:func:`resolve_target_qids` with the same mapping and backend).
    """
    wiring_path = resource_wiring_path(chip_id, backend_name)

    def scope_of(parameters: dict[str, Any]) -> ExecutionResourceScope:
        return resolve_execution_resource_scope(
            chip_id, parameters, wiring_path=wiring_path, mux_mapping=mux_mapping
        )

    if resolved_qids is None:
        try:
            resolved_qids = resolve_target_qids(
                spec.targets, chip_id, mux_mapping=mux_mapping, backend_name=backend_name
            )
        except MuxMappingError:
            return ExecutionResourceScope(chip_id, exclusive=True)
    scope = scope_of({"qids": list(resolved_qids)})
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
