"""Plan-time checks that mirror what a task verifies before it measures anything.

A calibration task refuses to run, before any data is acquired, when a run
parameter has the wrong type or when a ``database_required`` input is missing
from the chip's calibration data. Each of those is visible from the spec, the
task metadata, and the database, so the ``/validate`` dry run reports them as
problems with a path into the spec rather than letting the execution fail at
step 1 with an empty result.

The checks here are backend-neutral. A backend with rules of its own, such as a
run value its session fixes for every task, publishes a ``preflight_validator``
in its ``SessionRunPolicySpec``; :func:`build_preflight_context` gives it the
same view of the spec these checks use.

The checks only use metadata the API already has: :class:`TaskInfo` (declared
inputs, run parameters, and outputs), the qubit calibration data, and the run
parameters recorded on the source task of a persisted parameter. They do not
import workflow code.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any

from qdash.api.schemas.calibration_run import CalibrationSpecProblem
from qdash.api.services.catalog_task_run import matches_parameter_type, run_override_parts
from qdash.datamodel.calibration_spec import STEP_CATALOG, ConfigureAllStep, step_calls
from qdash.datamodel.task_settings import UPDATE_CALIBRATION_PARAMETERS
from qdash.plugin_sdk import (
    PreflightCalibrationCallInfo,
    PreflightCallInfo,
    PreflightContext,
    PreflightTaskInfo,
)
from qdash.plugin_sdk.parameters import compatible_value_type

if TYPE_CHECKING:
    from qdash.api.schemas.task_file import TaskInfo
    from qdash.datamodel.calibration_spec import CalibrationSpec, CalibrationSpecStep
    from qdash.datamodel.task_call import TaskCall

QubitDataLookup = Callable[[str], Mapping[str, Any]]
"""qid -> the qubit's calibration data (``{"name": {"value": ..., "task_id": ...}}``)."""

SourceRunParametersLookup = Callable[[str], "Mapping[str, Any] | None"]
"""task_id -> the run parameters recorded on that task result, or None when unknown."""


def preflight_task_from_info(info: TaskInfo) -> PreflightTaskInfo:
    """The task metadata the checks read, decoupled from the API schema."""
    return PreflightTaskInfo(
        name=info.name,
        input_parameters=info.input_parameters,
        run_parameters=info.run_parameters,
        output_parameters=tuple(info.output_parameters),
    )


def cached_qubit_data(lookup: QubitDataLookup) -> QubitDataLookup:
    """``lookup`` reading each qubit's calibration data at most once."""
    cache: dict[str, Mapping[str, Any]] = {}

    def data_for(qid: str) -> Mapping[str, Any]:
        if qid not in cache:
            cache[qid] = lookup(qid) or {}
        return cache[qid]

    return data_for


def _problem(path: str, message: str) -> CalibrationSpecProblem:
    return CalibrationSpecProblem(path=path, message=message)


def _call_path(step_index: int, step: CalibrationSpecStep, call_index: int) -> str:
    """The spec path of a call from ``step_calls``.

    A ConfigureAll step's only call is its ``call`` field, or the step itself when
    that is unset.
    """
    if isinstance(step, ConfigureAllStep):
        return f"steps[{step_index}].call" if step.call is not None else f"steps[{step_index}]"
    return f"steps[{step_index}].tasks[{call_index}]"


def _explicit_calls(spec: CalibrationSpec) -> list[tuple[str, TaskCall]]:
    """Every call the spec spells out, with its spec path.

    These are the entries of a step's ``tasks`` and a ConfigureAll step's
    ``call``; default and implicit calls carry no settings of their own.
    """
    found: list[tuple[str, TaskCall]] = []
    for step_index, step in enumerate(spec.steps):
        if isinstance(step, ConfigureAllStep):
            if step.call is not None:
                found.append((f"steps[{step_index}].call", step.call))
            continue
        for task_index, call in enumerate(getattr(step, "tasks", None) or []):
            found.append((f"steps[{step_index}].tasks[{task_index}]", call))
    return found


def _persists_outputs(effective: Mapping[str, Any]) -> bool:
    """Whether a call publishes its outputs to the calibration data.

    Mirrors ``task_parameters.should_update_calibration_parameters`` for a
    calibration run, whose workflow policy persists outputs: the call's own setting,
    then ``task_parameters``, then True.
    """
    return effective.get(UPDATE_CALIBRATION_PARAMETERS, True) is not False


def _format_qids(qids: Iterable[str]) -> str:
    return ", ".join(sorted(set(qids), key=lambda qid: (len(qid), qid)))


def _value_type_problem(declared: Mapping[str, Any], override: object) -> tuple[str | None, object]:
    """Return (message, value) for a run value against its declaration."""
    value, requested = run_override_parts(override)
    if value is None:
        # ``{"value": null}`` leaves the task default in place at run time.
        return None, None
    declared_type = declared.get("value_type")
    if not compatible_value_type(declared_type, requested):
        return f"declares {declared_type} and cannot take {requested}", value
    effective = requested if requested is not None else declared_type
    if not matches_parameter_type(value, effective):
        return f"must be {effective}", value
    return None, value


def _run_value_problems(
    path: str,
    task_name: str,
    name: str,
    override: object,
    declared_task: PreflightTaskInfo,
) -> list[CalibrationSpecProblem]:
    declared = declared_task.run_parameters.get(name)
    if declared is None:
        if name in declared_task.input_parameters:
            return [
                _problem(
                    path,
                    f"{name!r} is a calibration input of task {task_name!r}; set it under "
                    "input instead of run",
                )
            ]
        return [_problem(path, f"task {task_name!r} does not declare run parameter {name!r}")]
    message, _ = _value_type_problem(declared, override)
    if message is not None:
        return [_problem(path, f"task {task_name!r} {message}")]
    return []


def run_parameter_problems(
    spec: CalibrationSpec,
    tasks: Mapping[str, PreflightTaskInfo],
) -> list[CalibrationSpecProblem]:
    """Problems with run values in default_run_parameters, task_parameters and calls.

    Mirrors what task creation and the backend's run-parameter resolution reject:
    undeclared names and values of an incompatible type. Tasks without metadata are
    skipped; an unavailable task is reported elsewhere.
    """
    problems: list[CalibrationSpecProblem] = []
    spec_tasks = list(dict.fromkeys(spec.all_tasks()))

    for name, override in spec.default_run_parameters.items():
        path = f"default_run_parameters.{name}"
        declaring = [
            task for task in spec_tasks if task in tasks and name in tasks[task].run_parameters
        ]
        known = [task for task in spec_tasks if task in tasks]
        if not declaring and known and len(known) == len(spec_tasks):
            problems.append(
                _problem(
                    path,
                    f"no task in this spec declares run parameter {name!r}; it would be ignored",
                )
            )
            continue
        for task in declaring:
            message, _ = _value_type_problem(tasks[task].run_parameters[name], override)
            if message is not None:
                problems.append(_problem(path, f"task {task!r} {message}"))

    for task_name, settings in spec.task_parameters.items():
        declared_task = tasks.get(task_name)
        if declared_task is None:
            continue
        for name, override in (settings.run or {}).items():
            problems.extend(
                _run_value_problems(
                    f"task_parameters.{task_name}.run.{name}",
                    task_name,
                    name,
                    override,
                    declared_task,
                )
            )

    for call_path, call in _explicit_calls(spec):
        declared_task = tasks.get(call.name)
        if declared_task is None:
            continue
        for name, override in (call.run or {}).items():
            problems.extend(
                _run_value_problems(
                    f"{call_path}.run.{name}",
                    call.name,
                    name,
                    override,
                    declared_task,
                )
            )
    return problems


def _input_name_problems(
    path: str, task_name: str, names: Iterable[str], declared_task: PreflightTaskInfo
) -> list[CalibrationSpecProblem]:
    problems: list[CalibrationSpecProblem] = []
    for name in names:
        if name in declared_task.input_parameters:
            continue
        if name in declared_task.run_parameters:
            message = f"{name!r} is a run parameter of task {task_name!r}; set it under run"
        else:
            message = f"task {task_name!r} does not declare calibration input {name!r}"
        problems.append(_problem(f"{path}.{name}", message))
    return problems


def input_parameter_problems(
    spec: CalibrationSpec,
    tasks: Mapping[str, PreflightTaskInfo],
) -> list[CalibrationSpecProblem]:
    """Input override names a task does not declare, from task_parameters and calls."""
    problems: list[CalibrationSpecProblem] = []
    for task_name, settings in spec.task_parameters.items():
        declared_task = tasks.get(task_name)
        if declared_task is not None and settings.input is not None and len(settings.input) > 0:
            problems.extend(
                _input_name_problems(
                    f"task_parameters.{task_name}.input", task_name, settings.input, declared_task
                )
            )
    for call_path, call in _explicit_calls(spec):
        declared_task = tasks.get(call.name)
        if declared_task is not None and call.input is not None and len(call.input) > 0:
            problems.extend(
                _input_name_problems(f"{call_path}.input", call.name, call.input, declared_task)
            )
    return problems


_BATCH_MODES = frozenset({"simultaneous_spectroscopy", "parallel_batch"})


def batch_input_problems(spec: CalibrationSpec) -> list[CalibrationSpecProblem]:
    """Input overrides that the batch (simultaneous_spectroscopy, parallel_batch) path cannot apply.

    Batch execution measures every qubit of a batch together and rejects
    calibration input overrides, from the call or from the per-task defaults.
    """
    problems: list[CalibrationSpecProblem] = []
    defaults = spec.canonical_task_parameters()
    for step_index, step in enumerate(spec.steps):
        mode = getattr(step, "execution_mode", None)
        if mode not in _BATCH_MODES:
            continue
        own = getattr(step, "tasks", None)
        for task_index, call in enumerate(step_calls(step)):
            effective = call.effective_settings(defaults)
            if not effective.get("input"):
                continue
            path = (
                _call_path(step_index, step, task_index)
                if own is not None
                else f"steps[{step_index}]"
            )
            problems.append(
                _problem(
                    path,
                    f"call {call.resolved_call_id!r} ({call.name}) sets calibration inputs "
                    f"{', '.join(sorted(effective['input']))}, which {mode} "
                    "batch execution does not support; use another execution_mode or drop the inputs",
                )
            )
    return problems


def _lookup_keys(name: str, metadata: Mapping[str, Any]) -> tuple[str, ...]:
    """The database keys a task tries for one input, in resolution order."""
    keys = [str(metadata.get("parameter_name") or name)]
    for field in ("parameter_aliases", "fallback_parameter_names"):
        extra = metadata.get(field) or ()
        keys.extend(str(key) for key in extra)
    return tuple(dict.fromkeys(keys))


def _has_value(data: Mapping[str, Any], key: str) -> bool:
    entry = data.get(key)
    if entry is None:
        return False
    if isinstance(entry, Mapping):
        return entry.get("value") is not None
    return True


def calibration_call_infos(
    spec: CalibrationSpec,
    qids: Iterable[str],
    tasks: Mapping[str, PreflightTaskInfo],
    qubit_data: QubitDataLookup,
) -> list[PreflightCalibrationCallInfo]:
    """The qubit calibration calls in run order, with the data each still lacks.

    A ``database_required`` input of a task is satisfied when an earlier call in the
    calibration run publishes it, or when every target qubit already has it in its calibration
    data. A call publishes its outputs only when its effective
    ``update_calibration_parameters`` (the call's own setting over ``task_parameters``)
    is not False; a call that records history only leaves the calibration data, and the
    provenance it carries, as they were. Input overrides do not satisfy a requirement:
    the task loads database-required inputs before it applies overrides.

    Coupling steps and tasks without metadata are skipped; their inputs span two qubits
    and a coupling, or are unknown. Returns nothing without target qubits.
    """
    target_qids = list(dict.fromkeys(qids))
    if not target_qids:
        return []
    data_for = cached_qubit_data(qubit_data)
    defaults = spec.canonical_task_parameters()
    calls: list[PreflightCalibrationCallInfo] = []
    produced: set[str] = set()
    for step_index, step in enumerate(spec.steps):
        entry = STEP_CATALOG[step.type]
        if entry.kind != "calibration" or entry.task_scope != "qubit":
            continue
        for task_index, call in enumerate(step_calls(step)):
            task = tasks.get(call.name)
            if task is None:
                continue
            missing: dict[str, list[str]] = {}
            for name, metadata in task.input_parameters.items():
                if metadata.get("resolution") != "database_required":
                    continue
                if (metadata.get("qid_role") or "self") not in {"self", ""}:
                    continue
                keys = _lookup_keys(name, metadata)
                if produced.intersection(keys):
                    continue
                for qid in target_qids:
                    if not any(_has_value(data_for(qid), key) for key in keys):
                        missing.setdefault(keys[0], []).append(qid)
            persists = _persists_outputs(call.effective_settings(defaults))
            calls.append(
                PreflightCalibrationCallInfo(
                    path=_call_path(step_index, step, task_index),
                    task_name=call.name,
                    persists_outputs=persists,
                    missing_inputs={name: tuple(qids) for name, qids in missing.items()},
                    produced_before=frozenset(produced),
                )
            )
            if persists:
                produced.update(task.output_parameters)
    return calls


def prerequisite_problems(
    spec: CalibrationSpec,
    qids: Iterable[str],
    tasks: Mapping[str, PreflightTaskInfo],
    qubit_data: QubitDataLookup,
) -> list[CalibrationSpecProblem]:
    """Problems with the calibration data the spec's qubit tasks need.

    Reports every input :func:`calibration_call_infos` finds missing, naming the
    parameter and the qubits that lack it.
    """
    return [
        _problem(
            call.path,
            f"task {call.task_name!r} needs calibrated {parameter!r} for qubit(s) "
            f"{_format_qids(qids_missing)}, which is not in the calibration data "
            "and no earlier task in this spec writes it",
        )
        for call in calibration_call_infos(spec, qids, tasks, qubit_data)
        for parameter, qids_missing in call.missing_inputs.items()
    ]


def build_preflight_context(
    spec: CalibrationSpec,
    tasks: Mapping[str, PreflightTaskInfo],
    target_qids: Iterable[str],
    qubit_data: QubitDataLookup | None = None,
    source_run_parameters: SourceRunParametersLookup | None = None,
) -> PreflightContext:
    """The view of the spec a backend's ``preflight_validator`` reads.

    ``calibration_calls`` is empty without ``qubit_data`` or target qubits, as the
    prerequisite checks are.
    """
    qids = tuple(dict.fromkeys(target_qids))
    lookup = cached_qubit_data(qubit_data) if qubit_data is not None else None
    calibration_calls = (
        tuple(calibration_call_infos(spec, qids, tasks, lookup)) if lookup is not None else ()
    )
    return PreflightContext(
        default_run_parameters=dict(spec.default_run_parameters),
        task_run_overrides={
            task_name: dict(settings.run or {})
            for task_name, settings in spec.task_parameters.items()
        },
        explicit_calls=tuple(
            PreflightCallInfo(path=path, task_name=call.name, run=dict(call.run or {}))
            for path, call in _explicit_calls(spec)
        ),
        calibration_calls=calibration_calls,
        target_qids=qids,
        tasks=tasks,
        qubit_data=lookup,
        source_run_parameters=source_run_parameters,
        pipeline_tasks=tuple(dict.fromkeys(spec.all_tasks())),
    )
