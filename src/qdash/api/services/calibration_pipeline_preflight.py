"""Plan-time checks that mirror what a task verifies before it measures anything.

A calibration task refuses to run, before any data is acquired, when a run
parameter has the wrong type, when a ``database_required`` input is missing
from the chip's calibration data, or when the Rabi parameters it restores were
measured under a different readout duration than the session it runs in. Each
of those is visible from the spec, the task metadata, and the database, so the
``/validate`` dry run reports them as problems with a path into the spec rather
than letting the execution fail at step 1 with an empty result.

The checks only use metadata the API already has: :class:`TaskInfo` (declared
inputs, run parameters, and outputs), the qubit calibration data, and the run
parameters recorded on the source task of a persisted parameter. They do not
import workflow code.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from qdash.api.schemas.calibration_pipeline import PipelineProblem
from qdash.api.services.catalog_task_run import matches_parameter_type, run_override_parts
from qdash.datamodel.calibration_pipeline import STEP_CATALOG, ConfigureAllStep, step_calls
from qdash.datamodel.task_settings import UPDATE_CALIBRATION_PARAMETERS
from qdash.plugin_sdk.calibration import DEFAULT_READOUT_DURATION
from qdash.plugin_sdk.parameters import compatible_value_type

if TYPE_CHECKING:
    from qdash.api.schemas.task_file import TaskInfo
    from qdash.datamodel.calibration_pipeline import CalibrationPipelineSpec, PipelineStep
    from qdash.datamodel.task_call import TaskCall

# Inputs that ``required_rabi_normalization_inputs`` declares; restoring them
# requires the source CheckRabi to have run under the session's readout duration.
RABI_NORMALIZATION_PARAMETERS = frozenset(
    {
        "rabi_amplitude",
        "maximum_rabi_frequency",
        "control_amplitude",
        "rabi_phase",
        "rabi_offset",
        "rabi_angle",
        "rabi_noise",
        "rabi_distance",
        "rabi_reference_phase",
        "rabi_r2",
    }
)
# The parameter whose source task identifies the CheckRabi that produced the set.
RABI_SOURCE_PARAMETER = "rabi_amplitude"

QubitDataLookup = Callable[[str], Mapping[str, Any]]
"""qid -> the qubit's calibration data (``{"name": {"value": ..., "task_id": ...}}``)."""

SourceRunParametersLookup = Callable[[str], "Mapping[str, Any] | None"]
"""task_id -> the run parameters recorded on that task result, or None when unknown."""


@dataclass(frozen=True)
class PreflightTask:
    """The task metadata the checks read, decoupled from the API schema."""

    name: str
    input_parameters: Mapping[str, Mapping[str, Any]]
    run_parameters: Mapping[str, Mapping[str, Any]]
    output_parameters: tuple[str, ...]

    @classmethod
    def from_task_info(cls, info: TaskInfo) -> PreflightTask:
        return cls(
            name=info.name,
            input_parameters=info.input_parameters,
            run_parameters=info.run_parameters,
            output_parameters=tuple(info.output_parameters),
        )


def _problem(path: str, message: str) -> PipelineProblem:
    return PipelineProblem(path=path, message=message)


def _call_path(step_index: int, step: PipelineStep, call_index: int) -> str:
    """The spec path of a call from ``step_calls``.

    A ConfigureAll step's only call is its ``call`` field, or the step itself when
    that is unset.
    """
    if isinstance(step, ConfigureAllStep):
        return f"steps[{step_index}].call" if step.call is not None else f"steps[{step_index}]"
    return f"steps[{step_index}].tasks[{call_index}]"


def _explicit_calls(spec: CalibrationPipelineSpec) -> list[tuple[str, TaskCall]]:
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
    pipeline, whose workflow policy persists outputs: the call's own setting,
    then ``task_parameters``, then True.
    """
    return effective.get(UPDATE_CALIBRATION_PARAMETERS, True) is not False


def _format_qids(qids: Iterable[str]) -> str:
    return ", ".join(sorted(set(qids), key=lambda qid: (len(qid), qid)))


def _numeric(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) and number > 0 else None


def effective_readout_duration(spec: CalibrationPipelineSpec) -> float | None:
    """The readout duration the pipeline's backend session will use.

    The orchestrator starts the session from ``DEFAULT_READOUT_DURATION`` and
    takes the shared ``default_run_parameters.readout_duration`` when set. Returns
    None when the shared value is set but not a finite positive number; that case
    is reported by :func:`run_parameter_problems`.
    """
    if "readout_duration" not in spec.default_run_parameters:
        return float(DEFAULT_READOUT_DURATION)
    value, _ = run_override_parts(spec.default_run_parameters["readout_duration"])
    if value is None:
        return float(DEFAULT_READOUT_DURATION)
    return _numeric(value)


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
    declared_task: PreflightTask,
    session_duration: float | None,
    *,
    session_scoped: bool,
) -> list[PipelineProblem]:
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
    message, value = _value_type_problem(declared, override)
    if message is not None:
        return [_problem(path, f"task {task_name!r} {message}")]
    if name != "readout_duration" or value is None or session_duration is None:
        return []
    requested_duration = _numeric(value)
    if requested_duration is None:
        return [_problem(path, "readout_duration must be a finite positive number")]
    if session_scoped and not math.isclose(requested_duration, session_duration):
        return [
            _problem(
                path,
                "readout_duration is session-scoped for this backend: "
                f"task {task_name!r} asks for {requested_duration:g} ns but the session "
                f"runs at {session_duration:g} ns; set it through "
                "default_run_parameters.readout_duration instead",
            )
        ]
    return []


def run_parameter_problems(
    spec: CalibrationPipelineSpec,
    tasks: Mapping[str, PreflightTask],
    *,
    session_readout_duration: bool = True,
) -> list[PipelineProblem]:
    """Problems with run values in default_run_parameters, task_parameters and calls.

    Mirrors what task creation and the backend's run-parameter resolution reject:
    undeclared names, values of an incompatible type, a non-positive readout
    duration, and, when the backend opens its session with one
    ``readout_duration`` (``session_readout_duration``), a per-task or per-call
    value that differs from the session. Tasks without metadata are skipped; an
    unavailable task is reported elsewhere.
    """
    problems: list[PipelineProblem] = []
    pipeline_tasks = list(dict.fromkeys(spec.all_tasks()))
    session_duration = effective_readout_duration(spec)

    for name, override in spec.default_run_parameters.items():
        path = f"default_run_parameters.{name}"
        if name == "readout_duration" and session_duration is None:
            problems.append(_problem(path, "readout_duration must be a finite positive number"))
            continue
        declaring = [
            task for task in pipeline_tasks if task in tasks and name in tasks[task].run_parameters
        ]
        known = [task for task in pipeline_tasks if task in tasks]
        if not declaring and known and len(known) == len(pipeline_tasks):
            problems.append(
                _problem(
                    path,
                    f"no task in this pipeline declares run parameter {name!r}; it would be ignored",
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
                    session_duration,
                    session_scoped=session_readout_duration,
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
                    session_duration,
                    session_scoped=session_readout_duration,
                )
            )
    return problems


def _input_name_problems(
    path: str, task_name: str, names: Iterable[str], declared_task: PreflightTask
) -> list[PipelineProblem]:
    problems: list[PipelineProblem] = []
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
    spec: CalibrationPipelineSpec,
    tasks: Mapping[str, PreflightTask],
) -> list[PipelineProblem]:
    """Input override names a task does not declare, from task_parameters and calls."""
    problems: list[PipelineProblem] = []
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


def batch_input_problems(spec: CalibrationPipelineSpec) -> list[PipelineProblem]:
    """Input overrides that the batch (simultaneous_spectroscopy) path cannot apply.

    Batch execution measures every qubit of a batch together and rejects
    calibration input overrides, from the call or from the per-task defaults.
    """
    problems: list[PipelineProblem] = []
    defaults = spec.canonical_task_parameters()
    for step_index, step in enumerate(spec.steps):
        if getattr(step, "execution_mode", None) != "simultaneous_spectroscopy":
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
                    f"{', '.join(sorted(effective['input']))}, which simultaneous_spectroscopy "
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


def _recorded_value(parameters: Mapping[str, Any] | None, name: str) -> object:
    if parameters is None:
        return None
    entry = parameters.get(name)
    if isinstance(entry, Mapping):
        return entry.get("value")
    return entry


def _source_readout_duration(
    data: Mapping[str, Any],
    source_run_parameters: SourceRunParametersLookup,
) -> float | None:
    """The readout duration the persisted Rabi parameters were measured with."""
    entry = data.get(RABI_SOURCE_PARAMETER)
    task_id = entry.get("task_id") if isinstance(entry, Mapping) else None
    if not task_id:
        return None
    recorded = _recorded_value(source_run_parameters(str(task_id)), "readout_duration")
    if isinstance(recorded, bool) or not isinstance(recorded, int | float):
        return None
    return float(recorded)


def prerequisite_problems(
    spec: CalibrationPipelineSpec,
    qids: Iterable[str],
    tasks: Mapping[str, PreflightTask],
    qubit_data: QubitDataLookup,
    source_run_parameters: SourceRunParametersLookup | None = None,
    *,
    session_readout_duration: bool = True,
) -> list[PipelineProblem]:
    """Problems with the calibration data the pipeline's qubit tasks need.

    Walks the calibration steps' calls in order. A ``database_required`` input of a task
    is satisfied when an earlier call in the pipeline publishes it, or when every
    target qubit already has it in its calibration data. A call publishes its
    outputs only when its effective ``update_calibration_parameters`` (the call's
    own setting over ``task_parameters``) is not False; a call that records
    history only leaves the calibration data, and the Rabi provenance it carries,
    as they were. Input overrides do not satisfy a requirement: the task loads
    database-required inputs before it applies overrides. Tasks that restore Rabi
    parameters are also checked against the readout duration those parameters
    were measured with, since the task rejects a mismatch with the session; that check
    runs only for a backend with a session-scoped ``readout_duration``.

    Coupling steps are not checked; their inputs span two qubits and a coupling.
    """
    problems: list[PipelineProblem] = []
    target_qids = list(dict.fromkeys(qids))
    if not target_qids:
        return problems
    session_duration = effective_readout_duration(spec)
    defaults = spec.canonical_task_parameters()
    data_cache: dict[str, Mapping[str, Any]] = {}

    def data_for(qid: str) -> Mapping[str, Any]:
        if qid not in data_cache:
            data_cache[qid] = qubit_data(qid) or {}
        return data_cache[qid]

    produced: set[str] = set()
    for step_index, step in enumerate(spec.steps):
        entry = STEP_CATALOG[step.type]
        if entry.kind != "calibration" or entry.task_scope != "qubit":
            continue
        for task_index, call in enumerate(step_calls(step)):
            task_name = call.name
            task = tasks.get(task_name)
            if task is None:
                continue
            path = _call_path(step_index, step, task_index)
            missing: dict[str, list[str]] = {}
            restores_rabi = False
            for name, metadata in task.input_parameters.items():
                if metadata.get("resolution") != "database_required":
                    continue
                if (metadata.get("qid_role") or "self") not in {"self", ""}:
                    continue
                keys = _lookup_keys(name, metadata)
                if produced.intersection(keys):
                    continue
                if keys[0] in RABI_NORMALIZATION_PARAMETERS:
                    restores_rabi = True
                for qid in target_qids:
                    if not any(_has_value(data_for(qid), key) for key in keys):
                        missing.setdefault(keys[0], []).append(qid)
            for parameter, qids_missing in missing.items():
                problems.append(
                    _problem(
                        path,
                        f"task {task_name!r} needs calibrated {parameter!r} for qubit(s) "
                        f"{_format_qids(qids_missing)}, which is not in the calibration data "
                        "and no earlier task in this pipeline writes it",
                    )
                )
            if (
                restores_rabi
                and RABI_SOURCE_PARAMETER not in produced
                and session_readout_duration
                and source_run_parameters is not None
                and session_duration is not None
            ):
                rabi_missing = set(missing.get(RABI_SOURCE_PARAMETER, ()))
                unrecorded: list[str] = []
                mismatched: dict[float, list[str]] = {}
                for qid in target_qids:
                    if qid in rabi_missing:
                        continue
                    source_duration = _source_readout_duration(data_for(qid), source_run_parameters)
                    if source_duration is None:
                        unrecorded.append(qid)
                    elif not math.isclose(source_duration, session_duration):
                        mismatched.setdefault(source_duration, []).append(qid)
                if unrecorded:
                    problems.append(
                        _problem(
                            path,
                            f"task {task_name!r} restores Rabi parameters for qubit(s) "
                            f"{_format_qids(unrecorded)} whose source readout_duration is not "
                            "recorded; run CheckRabi earlier in this pipeline",
                        )
                    )
                for source_duration, qids_mismatched in sorted(mismatched.items()):
                    problems.append(
                        _problem(
                            path,
                            f"task {task_name!r} restores Rabi parameters for qubit(s) "
                            f"{_format_qids(qids_mismatched)} measured with readout_duration "
                            f"{source_duration:g} ns, but this pipeline runs the session at "
                            f"{session_duration:g} ns; run CheckRabi earlier in this pipeline "
                            "or set default_run_parameters.readout_duration to "
                            f"{source_duration:g}",
                        )
                    )
            if _persists_outputs(call.effective_settings(defaults)):
                produced.update(task.output_parameters)
    return problems
