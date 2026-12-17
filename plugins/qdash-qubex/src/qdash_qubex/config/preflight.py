"""Qubex rules for the session's run values, read by the QDash API without ``qubex``.

A Qubex ``Experiment`` takes one ``readout_duration`` for the whole session, and every task
that declares the run parameter checks that the session runs at its value before measuring.
:data:`QUBEX_SESSION_RUN_POLICY` lets the API open a single-task session at the task's
duration and report, from the ``/validate`` dry run, pipelines whose tasks would refuse to
run. This module imports only :mod:`qdash.plugin_sdk` and the standard library.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any, Final

from qdash.plugin_sdk import (
    PreflightCalibrationCallInfo,
    PreflightContext,
    PreflightProblem,
    SessionRunPolicySpec,
)
from qdash.plugin_sdk.parameters import compatible_value_type
from qdash_qubex.config.constants import DEFAULT_READOUT_DURATION

__all__ = [
    "QUBEX_SESSION_RUN_POLICY",
    "RABI_NORMALIZATION_PARAMETERS",
    "build_qubex_reexecution_run_parameters",
    "build_qubex_session_run_parameters",
    "validate_qubex_preflight",
]

READOUT_DURATION: Final = "readout_duration"

# Inputs that ``required_rabi_normalization_inputs`` declares; restoring them
# requires the source CheckRabi to have run under the session's readout duration.
RABI_NORMALIZATION_PARAMETERS: Final = frozenset(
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
RABI_SOURCE_PARAMETER: Final = "rabi_amplitude"


def _override_parts(override: object) -> tuple[object, str | None]:
    """Split a run value into its value and the ``value_type`` it carries, if any."""
    if isinstance(override, Mapping) and "value" in override:
        value_type = override.get("value_type")
        return override["value"], str(value_type) if value_type is not None else None
    return override, None


def _positive_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) and number > 0 else None


def _matches_type(value: object, value_type: object) -> bool:
    """Whether a run value has the type QDash's own run-value check accepts.

    A value QDash rejects is reported there, so these rules only keep the two reports
    from overlapping.
    """
    if value_type == "int":
        return isinstance(value, int) and not isinstance(value, bool)
    if value_type == "float":
        return (
            isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)
        )
    if value_type == "bool":
        return isinstance(value, bool)
    if value_type == "list":
        return isinstance(value, list)
    if value_type in {"np.linspace", "np.logspace", "np.arange", "range"}:
        return isinstance(value, list) and len(value) == 3
    if value_type in {"str", "string"}:
        return isinstance(value, str)
    return True


def build_qubex_session_run_parameters(
    task_run_parameters: Mapping[str, Any], run_overrides: Mapping[str, Any]
) -> dict[str, Any]:
    """The shared run values a single-task Qubex session opens with.

    A task that declares ``readout_duration`` opens the session at the duration it runs
    with, the caller's override or :data:`DEFAULT_READOUT_DURATION`, so the two agree.
    Other tasks leave the session's run values unset.
    """
    if READOUT_DURATION not in task_run_parameters:
        return {}
    value, _ = _override_parts(run_overrides.get(READOUT_DURATION, DEFAULT_READOUT_DURATION))
    if value is None:
        return {}
    return {READOUT_DURATION: {"value": value, "value_type": "float"}}


def _recorded_value(parameters: Mapping[str, Any] | None, name: str) -> object:
    """A recorded or override parameter value, bare or under ``value``."""
    if parameters is None:
        return None
    entry = parameters.get(name)
    if isinstance(entry, Mapping):
        return entry.get("value")
    return getattr(entry, "value", entry)


def _legacy_readout_duration(input_parameters: Mapping[str, Any]) -> object:
    """The duration a result recorded before ``readout_duration`` became a run parameter."""
    legacy = _recorded_value(input_parameters, READOUT_DURATION)
    if legacy is not None:
        return legacy
    role_durations = [
        value
        for name in ("control_readout_duration", "target_readout_duration")
        if (value := _recorded_value(input_parameters, name)) is not None
    ]
    if not role_durations:
        return None
    numeric_durations: list[float] = []
    for value in role_durations:
        try:
            numeric_durations.append(float(str(value)))
        except ValueError as err:
            msg = "The legacy snapshot contains an invalid readout duration"
            raise ValueError(msg) from err
    if any(not math.isclose(duration, numeric_durations[0]) for duration in numeric_durations[1:]):
        msg = (
            "The legacy snapshot uses different control and target readout durations. "
            "It cannot be reproduced with the session-scoped Qubex readout duration; "
            "run a fresh calibration instead."
        )
        raise ValueError(msg)
    return role_durations[0]


def build_qubex_reexecution_run_parameters(
    run_overrides: Mapping[str, Any],
    recorded_run_parameters: Mapping[str, Any],
    recorded_input_parameters: Mapping[str, Any],
) -> dict[str, Any]:
    """The shared run values a re-executed Qubex task result opens its session with.

    The caller's ``readout_duration`` override wins, then the result's recorded run value,
    then the input value a result recorded before it became a run parameter, then the
    matching control and target durations of a legacy two-qubit result.

    Raises:
        ValueError: A legacy result records an invalid duration, or control and target
            durations that differ, which one session cannot reproduce.
    """
    if READOUT_DURATION in run_overrides:
        duration = _recorded_value(run_overrides, READOUT_DURATION)
    else:
        duration = _recorded_value(recorded_run_parameters, READOUT_DURATION)
        if duration is None:
            duration = _legacy_readout_duration(recorded_input_parameters)
    if duration is None:
        return {}
    return {READOUT_DURATION: {"value": duration, "value_type": "float"}}


def session_readout_duration(default_run_parameters: Mapping[str, Any]) -> float | None:
    """The readout duration a pipeline's session runs at.

    The session starts from :data:`DEFAULT_READOUT_DURATION` and takes the shared
    ``default_run_parameters.readout_duration`` when set. Returns None when the shared value
    is set but not a finite positive number.
    """
    if READOUT_DURATION not in default_run_parameters:
        return float(DEFAULT_READOUT_DURATION)
    value, _ = _override_parts(default_run_parameters[READOUT_DURATION])
    if value is None:
        return float(DEFAULT_READOUT_DURATION)
    return _positive_number(value)


def _format_qids(qids: list[str]) -> str:
    return ", ".join(sorted(set(qids), key=lambda qid: (len(qid), qid)))


def _run_value_problems(
    path: str,
    task_name: str,
    override: object,
    context: PreflightContext,
    session_duration: float,
) -> list[PreflightProblem]:
    """A per-task ``readout_duration`` that is not positive or differs from the session.

    A value QDash already reports as undeclared or mistyped is left to that report.
    """
    task = context.tasks.get(task_name)
    declared = task.run_parameters.get(READOUT_DURATION) if task is not None else None
    if declared is None:
        return []
    value, requested = _override_parts(override)
    declared_type = declared.get("value_type")
    if value is None or not compatible_value_type(declared_type, requested):
        return []
    if not _matches_type(value, requested if requested is not None else declared_type):
        return []
    requested_duration = _positive_number(value)
    if requested_duration is None:
        return [PreflightProblem(path, "readout_duration must be a finite positive number")]
    if not math.isclose(requested_duration, session_duration):
        return [
            PreflightProblem(
                path,
                "readout_duration is session-scoped for this backend: "
                f"task {task_name!r} asks for {requested_duration:g} ns but the session "
                f"runs at {session_duration:g} ns; set it through "
                "default_run_parameters.readout_duration instead",
            )
        ]
    return []


def _lookup_keys(name: str, metadata: Mapping[str, Any]) -> tuple[str, ...]:
    """The database keys a task tries for one input, in resolution order."""
    keys = [str(metadata.get("parameter_name") or name)]
    for field in ("parameter_aliases", "fallback_parameter_names"):
        extra = metadata.get(field) or ()
        keys.extend(str(key) for key in extra)
    return tuple(dict.fromkeys(keys))


def _restores_rabi(call: PreflightCalibrationCallInfo, context: PreflightContext) -> bool:
    """Whether the call loads Rabi parameters from the calibration data."""
    task = context.tasks.get(call.task_name)
    if task is None:
        return False
    for name, metadata in task.input_parameters.items():
        if metadata.get("resolution") != "database_required":
            continue
        if (metadata.get("qid_role") or "self") not in {"self", ""}:
            continue
        keys = _lookup_keys(name, metadata)
        if call.produced_before.intersection(keys):
            continue
        if keys[0] in RABI_NORMALIZATION_PARAMETERS:
            return True
    return False


def _source_readout_duration(data: Mapping[str, Any], context: PreflightContext) -> float | None:
    """The readout duration the persisted Rabi parameters were measured with."""
    if context.source_run_parameters is None:
        return None
    entry = data.get(RABI_SOURCE_PARAMETER)
    task_id = entry.get("task_id") if isinstance(entry, Mapping) else None
    if not task_id:
        return None
    recorded = context.source_run_parameters(str(task_id))
    if recorded is None:
        return None
    value = recorded.get(READOUT_DURATION)
    if isinstance(value, Mapping):
        value = value.get("value")
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _rabi_source_problems(
    call: PreflightCalibrationCallInfo, context: PreflightContext, session_duration: float
) -> list[PreflightProblem]:
    """Restored Rabi parameters measured at another readout duration than the session's."""
    if context.qubit_data is None or context.source_run_parameters is None:
        return []
    if RABI_SOURCE_PARAMETER in call.produced_before or not _restores_rabi(call, context):
        return []
    rabi_missing = set(call.missing_inputs.get(RABI_SOURCE_PARAMETER, ()))
    unrecorded: list[str] = []
    mismatched: dict[float, list[str]] = {}
    for qid in context.target_qids:
        if qid in rabi_missing:
            continue
        source_duration = _source_readout_duration(context.qubit_data(qid) or {}, context)
        if source_duration is None:
            unrecorded.append(qid)
        elif not math.isclose(source_duration, session_duration):
            mismatched.setdefault(source_duration, []).append(qid)
    problems: list[PreflightProblem] = []
    if unrecorded:
        problems.append(
            PreflightProblem(
                call.path,
                f"task {call.task_name!r} restores Rabi parameters for qubit(s) "
                f"{_format_qids(unrecorded)} whose source readout_duration is not "
                "recorded; run CheckRabi earlier in this pipeline",
            )
        )
    for source_duration, qids_mismatched in sorted(mismatched.items()):
        problems.append(
            PreflightProblem(
                call.path,
                f"task {call.task_name!r} restores Rabi parameters for qubit(s) "
                f"{_format_qids(qids_mismatched)} measured with readout_duration "
                f"{source_duration:g} ns, but this pipeline runs the session at "
                f"{session_duration:g} ns; run CheckRabi earlier in this pipeline "
                "or set default_run_parameters.readout_duration to "
                f"{source_duration:g}",
            )
        )
    return problems


def _shared_value_rejected_by_type(context: PreflightContext) -> bool:
    """Whether QDash's own check already reports the shared value as mistyped.

    QDash checks a shared run value against every pipeline task that declares it, so a
    value one of them rejects is reported there and not again here.
    """
    value, requested = _override_parts(context.default_run_parameters[READOUT_DURATION])
    for task_name in context.pipeline_tasks:
        task = context.tasks.get(task_name)
        declared = task.run_parameters.get(READOUT_DURATION) if task is not None else None
        if declared is None:
            continue
        declared_type = declared.get("value_type")
        if not compatible_value_type(declared_type, requested):
            return True
        if not _matches_type(value, requested if requested is not None else declared_type):
            return True
    return False


def validate_qubex_preflight(context: PreflightContext) -> list[PreflightProblem]:
    """The pipeline problems a Qubex session's single ``readout_duration`` causes.

    Reports a shared ``readout_duration`` that is not a finite positive number, a per-task
    or per-call value that is not one or differs from the session, and a task that restores
    Rabi parameters measured at another duration than the session's.
    """
    session_duration = session_readout_duration(context.default_run_parameters)
    if session_duration is None:
        if _shared_value_rejected_by_type(context):
            return []
        return [
            PreflightProblem(
                f"default_run_parameters.{READOUT_DURATION}",
                "readout_duration must be a finite positive number",
            )
        ]
    problems: list[PreflightProblem] = []
    for task_name, run in context.task_run_overrides.items():
        if READOUT_DURATION in run:
            problems.extend(
                _run_value_problems(
                    f"task_parameters.{task_name}.run.{READOUT_DURATION}",
                    task_name,
                    run[READOUT_DURATION],
                    context,
                    session_duration,
                )
            )
    for call in context.explicit_calls:
        if READOUT_DURATION in call.run:
            problems.extend(
                _run_value_problems(
                    f"{call.path}.run.{READOUT_DURATION}",
                    call.task_name,
                    call.run[READOUT_DURATION],
                    context,
                    session_duration,
                )
            )
    for call in context.calibration_calls:
        problems.extend(_rabi_source_problems(call, context, session_duration))
    return problems


QUBEX_SESSION_RUN_POLICY: Final = SessionRunPolicySpec(
    session_run_parameters_builder=build_qubex_session_run_parameters,
    preflight_validator=validate_qubex_preflight,
    session_run_parameters={READOUT_DURATION: {"value_type": "float"}},
    reexecution_run_parameters_builder=build_qubex_reexecution_run_parameters,
)
"""The session run policy the Qubex and Qubex emulator manifests publish."""
