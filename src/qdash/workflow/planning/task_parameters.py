"""Task-scoped parameter settings for workflows.

``task_parameters`` maps a task name to the settings that apply to every call of
that task (per-task defaults). Workflows set these settings on each ``TaskCall``;
``CalibrationSession.run`` accepts no per-task
defaults. The mapping is the internal form that carries defaults QDash resolves itself (a calibration spec's deprecated
``task_parameters`` and single-task request overrides) to owner and worker
sessions::

    {
        "CheckAdaptiveChevron": {
            "run": {"shots": 256},
            "input": {"coarse_control_amplitude": 0.05},
            "update_calibration_parameters": False,
        }
    }

A :class:`qdash.datamodel.task_call.TaskCall` in a step carries the same fields
for one call and takes precedence over these defaults. The canonical form and the
normalization live in :mod:`qdash.datamodel.task_settings` so the API normalizes a
declarative spec the same way; this module re-exports them and adds the checks
that need the task registry.

A session's ``execute_task(parameters=...)`` takes one entry of the same form for a
single call, and the single-task flow turns a request's ``{"input": ..., "run": ...}``
overrides into the requested task's entry.
"""

from __future__ import annotations

import difflib
import logging
from collections.abc import Mapping
from typing import Any, TypedDict

from qdash.datamodel.sweep import compatible_value_type
from qdash.datamodel.task_settings import (
    INPUT,
    RUN,
    SETTING_KEYS,
    UPDATE_CALIBRATION_PARAMETERS,
    merge_task_parameters,
    normalize_default_run_parameters,
    normalize_task_parameters,
    normalize_task_settings,
    task_parameters_from_run_parameters,
    task_settings_from_task_details,
)

__all__ = [
    "INPUT",
    "RUN",
    "SETTING_KEYS",
    "UPDATE_CALIBRATION_PARAMETERS",
    "ResolvedTaskInstanceParams",
    "merge_task_parameters",
    "normalize_default_run_parameters",
    "normalize_task_parameters",
    "normalize_task_settings",
    "resolve_task_instance_params",
    "resolve_task_params",
    "should_update_calibration_parameters",
    "task_parameters_from_run_parameters",
    "task_settings_from_task_details",
    "validate_sweep_type",
    "validate_task_names",
    "validate_task_settings",
]

logger = logging.getLogger(__name__)


class ResolvedTaskInstanceParams(TypedDict):
    """The ``task_details`` entry that builds one task instance.

    ``run_parameters`` holds the shared run fallbacks, ``run`` and ``input`` the
    task-scoped run parameters and calibration input overrides.
    """

    run_parameters: dict[str, Any]
    run: dict[str, Any]
    input: dict[str, Any]


def validate_task_names(task_parameters: Mapping[str, Any], backend_name: str) -> None:
    """Reject task names that no task registered for ``backend_name`` uses.

    Settings under a misspelled task name would otherwise never reach a task.
    """
    from qdash.workflow.calibtasks.loader import backend_tasks

    registered = backend_tasks(backend_name)
    unknown = [name for name in task_parameters if name not in registered]
    if not unknown:
        return
    described = []
    for name in unknown:
        matches = difflib.get_close_matches(name, registered, n=1)
        described.append(f"{name!r} (did you mean {matches[0]!r}?)" if matches else repr(name))
    raise ValueError(
        f"task_parameters names tasks not registered for backend {backend_name!r}: "
        + ", ".join(described)
    )


def validate_task_settings(
    task_class: type[Any],
    task_name: str,
    settings: Mapping[str, Any],
    *,
    source: str,
) -> None:
    """Reject task-scoped names the task does not declare in the matching spec."""
    run_spec = getattr(task_class, "run_spec", {})
    input_spec = getattr(task_class, "input_spec", {})
    for name, data in settings.get(RUN, {}).items():
        if name in run_spec:
            validate_sweep_type(task_class, task_name, name, data, source=source)
            continue
        if name in input_spec:
            raise ValueError(
                f"{source}: {name!r} is a calibration input of {task_name}; "
                f"set it under {INPUT!r} instead of {RUN!r}"
            )
        raise ValueError(f"{source}: {task_name} does not declare run parameter {name!r}")
    for name in settings.get(INPUT, {}):
        if name in input_spec:
            continue
        if name in run_spec:
            raise ValueError(
                f"{source}: {name!r} is a run parameter of {task_name}; "
                f"set it under {RUN!r} instead of {INPUT!r}"
            )
        raise ValueError(f"{source}: {task_name} does not declare calibration input {name!r}")


def validate_sweep_type(
    task_class: type[Any],
    task_name: str,
    name: str,
    data: Any,
    *,
    source: str,
) -> None:
    """Reject a value whose ``value_type`` the declared ``run_spec`` type cannot take.

    A parameter declared with a sweep constructor takes any sweep constructor or
    explicit ``list`` values. A sweep for a scalar parameter, or a scalar for a sweep
    parameter, fails here with the workflow source instead of inside the task.
    """
    value_type = data.get("value_type") if isinstance(data, Mapping) else None
    declared_type = task_class.run_spec[name].value_type
    if not compatible_value_type(declared_type, value_type):
        raise ValueError(
            f"{source}: {task_name}.{name} declares {declared_type!r} "
            f"and cannot take a {value_type!r} value"
        )


def resolve_task_instance_params(
    task_name: str,
    backend_name: str,
    *,
    default_run_parameters: Mapping[str, Any],
    task_parameters: Mapping[str, Any],
    parameters: Mapping[str, Any] | None = None,
) -> ResolvedTaskInstanceParams:
    """Resolve the ``task_details`` entry that builds one task instance.

    Run parameter precedence: call-level ``parameters`` > ``task_parameters``
    > legacy nested defaults > shared defaults > ``run_spec``. Input overrides
    follow the same order between ``parameters`` and ``task_parameters``.

    Returns:
        ``{"run_parameters": ..., "run": ..., "input": ...}`` for
        ``generate_task_instances``.

    Raises:
        ValueError: If a setting names a parameter the task does not declare in
            the matching spec, or a value does not fit its declared type.
    """
    from qdash.workflow.calibtasks.loader import backend_tasks

    return resolve_task_params(
        backend_tasks(backend_name).get(task_name),
        task_name,
        default_run_parameters=default_run_parameters,
        task_parameters=task_parameters,
        parameters=parameters,
    )


def resolve_task_params(
    task_class: type[Any] | None,
    task_name: str,
    *,
    default_run_parameters: Mapping[str, Any],
    task_parameters: Mapping[str, Any],
    parameters: Mapping[str, Any] | None = None,
) -> ResolvedTaskInstanceParams:
    """:func:`resolve_task_instance_params` for ``task_class``, the task registered as
    ``task_name`` (None when it is not), instead of a backend's task by name."""
    explicit = normalize_task_settings(task_name, parameters)
    configured = normalize_task_settings(task_name, task_parameters.get(task_name))
    if task_class is not None:
        validate_task_settings(
            task_class, task_name, configured, source=f"task_parameters[{task_name!r}]"
        )
        validate_task_settings(
            task_class, task_name, explicit, source=f"parameters for {task_name}"
        )

    logger.debug(
        "resolve_task_instance_params(%s) default_run_parameters=%s task_parameters=%s",
        task_name,
        default_run_parameters,
        configured,
    )
    shared = _shared_run_parameters(task_name, default_run_parameters)
    if task_class is not None:
        # A shared value must fit the declared type of every task it reaches
        # (any sweep form for a sweep parameter, never a sweep for a scalar);
        # a task-scoped value for the same name replaces it for this task.
        for param_name, param_data in shared.items():
            overridden = param_name in configured[RUN] or param_name in explicit[RUN]
            if param_name in task_class.run_spec and not overridden:
                validate_sweep_type(
                    task_class,
                    task_name,
                    param_name,
                    param_data,
                    source="default_run_parameters",
                )

    return {
        "run_parameters": shared,
        "run": {**configured[RUN], **explicit[RUN]},
        "input": {**configured[INPUT], **explicit[INPUT]},
    }


def _shared_run_parameters(
    task_name: str, default_run_parameters: Mapping[str, Any]
) -> dict[str, Any]:
    """Collect the shared run fallbacks that reach ``task_name``.

    Nested defaults are retained for compatibility with existing flow documents
    and take precedence over flat ones. Malformed entries are skipped with a
    warning.
    """
    nested: dict[str, Any] = {}
    flat: dict[str, Any] = {}
    for key, data in default_run_parameters.items():
        if not isinstance(data, dict):
            logger.warning(
                "Skipping invalid default_run_parameter %r: expected dict, got %s",
                key,
                type(data).__name__,
            )
            continue
        if "value" in data or "value_type" in data:
            flat[key] = data
        elif key == task_name:
            for param_name, param_data in data.items():
                if param_name == UPDATE_CALIBRATION_PARAMETERS:
                    continue
                if not isinstance(param_data, dict):
                    logger.warning(
                        "Skipping invalid task run parameter %r.%r: expected dict, got %s",
                        task_name,
                        param_name,
                        type(param_data).__name__,
                    )
                    continue
                nested[param_name] = param_data
    for param_name, param_data in flat.items():
        nested.setdefault(param_name, param_data)
    return nested


def should_update_calibration_parameters(
    task_name: str,
    *,
    task_parameters: Mapping[str, Any],
    parameters: Mapping[str, Any] | None = None,
) -> bool:
    """Return whether one task call should update the current calibration parameters.

    The call's own setting wins, then the task's entry in ``task_parameters``
    (the per-task defaults isolated workers inherit), then ``True``. There is
    no session-wide fallback, so a worker resolves the same value as its parent.

    Raises:
        ValueError: If the resolved setting is not a boolean.
    """
    explicit = normalize_task_settings(task_name, parameters)
    configured = normalize_task_settings(task_name, task_parameters.get(task_name))
    value = explicit.get(
        UPDATE_CALIBRATION_PARAMETERS,
        configured.get(UPDATE_CALIBRATION_PARAMETERS, True),
    )
    if not isinstance(value, bool):
        raise ValueError(  # noqa: TRY004  # invalid task setting; callers and tests expect ValueError
            f"update_calibration_parameters for {task_name} must be a boolean"
        )
    return value
