"""Apply the ``overrides`` a plugin before-hook returned for a task.

A before-hook that allows a task may return ``InterceptDecision(overrides=...)``. The
executor passes the merged overrides here before it resolves the task's inputs, so they take
effect exactly like the run and input overrides a workflow sets on the task:

- ``"run"`` (alias ``"run_parameters"``): run parameter names mapped to a value or to
  ``{"value": ..., "value_type": ...}``. They are recorded in ``task.run_overrides``, so a
  re-execution snapshot keeps them too.
- ``"input"`` (alias ``"input_parameters"``): calibration input names mapped to a value or to
  ``{"value": ...}``. They are recorded in ``task.input_overrides`` and replace the
  preprocess result. Batch execution has no preprocess, so it skips them.

Everything is fail-open: an unknown key, a value of the wrong type, a non-finite number
(``NaN`` or an infinity, which no calibration parameter takes), a sweep whose elements are not
finite numbers (integers where the constructor counts or steps through them), an input outside
its declared bounds, or a parameter the task does not declare is logged as a warning and
skipped, the parameter keeps its previous value, and the
task still runs.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Final

from qdash.common.plugins import thaw_override
from qdash.plugin_sdk import BaseTask, InputParameterSpec, ParameterModel, RunParameterModel
from qdash.plugin_sdk.parameters import SWEEP_OVERRIDE_VALUE_TYPES

if TYPE_CHECKING:
    from qdash.workflow.engine.task.types import TaskProtocol

logger = logging.getLogger(__name__)

RUN_OVERRIDE_KEYS: Final = ("run", "run_parameters")
INPUT_OVERRIDE_KEYS: Final = ("input", "input_parameters")


def apply_task_overrides(
    task: TaskProtocol, overrides: Mapping[str, object], *, batch: bool = False
) -> None:
    """Apply a before-hook's ``overrides`` to ``task``; see the module docstring.

    Never raises ``Exception``: every override that cannot be applied is logged and skipped.
    """
    task_name = task.get_name()
    for key, value in overrides.items():
        if key in RUN_OVERRIDE_KEYS:
            values = _parameter_mapping(task_name, key, value)
            for name, data in values.items():
                _apply_run_override(task, name, thaw_override(data))
        elif key in INPUT_OVERRIDE_KEYS:
            if batch:
                logger.warning(
                    "Ignoring plugin before-hook override %r for %s: batch execution does not "
                    "support calibration input overrides",
                    key,
                    task_name,
                )
                continue
            values = _parameter_mapping(task_name, key, value)
            for name, data in values.items():
                _apply_input_override(task, name, thaw_override(data))
        else:
            logger.warning(
                "Ignoring unsupported plugin before-hook override %r for task %s; supported "
                "keys are %s",
                key,
                task_name,
                ", ".join(repr(k) for k in (*RUN_OVERRIDE_KEYS, *INPUT_OVERRIDE_KEYS)),
            )


def _parameter_mapping(task_name: str, key: str, value: object) -> Mapping[str, Any]:
    """Return ``value`` when it maps parameter names to values, else warn and return ``{}``."""
    if isinstance(value, Mapping) and all(isinstance(name, str) for name in value):
        return value
    logger.warning(
        "Ignoring plugin before-hook override %r for task %s: expected a mapping of parameter "
        "names, got %s",
        key,
        task_name,
        type(value).__name__,
    )
    return {}


def _override_value(data: object) -> object:
    """Return the value of ``data``, given as a value or as ``{"value": ...}``."""
    return data.get("value") if isinstance(data, Mapping) else data


def _require_finite(name: str, value: object) -> None:
    """Reject ``NaN`` and the infinities in ``value``, a scalar or a list of them.

    Raises:
        ValueError: ``value`` holds a non-finite float.
    """
    items = value if isinstance(value, (list, tuple)) else (value,)
    if any(isinstance(item, float) and not math.isfinite(item) for item in items):
        msg = f"Override {name!r} must be a finite number"
        raise ValueError(msg)


# Sweep constructors whose listed positions must be integral: ``range`` steps through
# integers, and the ``np.linspace``/``np.logspace`` third element is a point count.
_INTEGRAL_SWEEP_POSITIONS: Final[Mapping[str, tuple[int, ...]]] = {
    "range": (0, 1, 2),
    "np.linspace": (2,),
    "np.logspace": (2,),
}


def _require_sweep_elements(name: str, value: object, value_type: object) -> None:
    """Reject a sweep ``value`` whose elements the ``value_type`` constructor cannot take.

    Every element of a sweep (or of explicit ``list`` values for one) must be a finite
    ``int`` or ``float``, never a ``bool`` or a string, and the positions the constructor
    counts with must be integral.

    Raises:
        TypeError: ``value`` is not a list or tuple.
        ValueError: An element is not a finite number, or not integral where required.
    """
    if value_type not in SWEEP_OVERRIDE_VALUE_TYPES:
        return
    if not isinstance(value, (list, tuple)):
        msg = f"Override {name!r} must be a list of numbers for {value_type}, got {value!r}"
        raise TypeError(msg)
    integral = _INTEGRAL_SWEEP_POSITIONS.get(str(value_type), ())
    for index, item in enumerate(value):
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item):
            msg = f"Override {name!r} element {index} must be a finite number, got {item!r}"
            raise ValueError(msg)
        if index in integral and not float(item).is_integer():
            msg = f"Override {name!r} element {index} must be an integer for {value_type}"
            raise ValueError(msg)


def _set_run_override(task: TaskProtocol, name: str, data: object) -> None:
    """Set run parameter ``name`` from ``data`` as the task's own run overrides do.

    Raises:
        ValueError: The task does not declare the parameter, or the value is missing or of
            a type the parameter cannot take.
    """
    task_name = task.get_name()
    _require_finite(name, _override_value(data))
    if isinstance(task, BaseTask):
        _set_base_task_run_override(task, name, data)
        return
    parameter = task.run_parameters.get(name)
    if parameter is None:
        msg = f"{task_name} does not declare run parameter {name!r}"
        raise ValueError(msg)
    value = _override_value(data)
    if value is None:
        msg = f"Run parameter {name!r} for {task_name} needs a value"
        raise ValueError(msg)
    if isinstance(parameter, (ParameterModel, RunParameterModel)):
        _require_sweep_elements(name, value, parameter.value_type)
        parameter.value = value
    task.run_overrides[name] = value


def _set_base_task_run_override(task: BaseTask, name: str, data: object) -> None:
    """Set the override through the task's own path, which converts and type-checks it.

    A value that only becomes non-finite on conversion, such as the string ``"1e400"``, or
    a sweep with an element its constructor cannot take, is undone, so the parameter and
    the task's run overrides keep their previous values.

    Raises:
        TypeError: The converted sweep value is not a list or tuple.
        OverflowError: A sweep element is an integer too large to compare as a float.
        ValueError: The task rejects the value, it converts to a non-finite number, or a
            sweep element is invalid.
    """
    parameter = task.run_parameters.get(name)
    previous = None if parameter is None else (parameter.value, parameter.value_type)
    had_override = name in task.run_overrides
    previous_override = task.run_overrides.get(name)
    task._set_run_overrides({name: data})
    try:
        converted = task.run_overrides[name]
        _require_finite(name, converted)
        if parameter is not None:
            _require_sweep_elements(name, converted, parameter.value_type)
    except (ValueError, TypeError, OverflowError):
        if parameter is not None and previous is not None:
            parameter.value, parameter.value_type = previous
        if had_override:
            task.run_overrides[name] = previous_override
        else:
            task.run_overrides.pop(name, None)
        raise


def _coerce_input_override(task: TaskProtocol, name: str, data: object) -> object:
    """Return the calibration input override ``name`` converted as the task declares it.

    Raises:
        ValueError: The task does not declare the input or forbids overriding it, or the
            value is missing, cannot be converted, or falls outside the declared bounds.
    """
    task_name = task.get_name()
    value = _override_value(data)
    if value is None:
        msg = f"Input override {name!r} for {task_name} needs a value"
        raise ValueError(msg)
    _require_finite(name, value)
    declarations = getattr(type(task), "input_spec", {})
    declaration = declarations.get(name) if isinstance(declarations, Mapping) else None
    if isinstance(declaration, InputParameterSpec):
        value = declaration.coerce_override(name, value)
        _require_finite(name, value)
        declaration.validate_effective_value(name, value)
        return value
    if name not in task.input_parameters:
        msg = f"{task_name} does not declare calibration input {name!r}"
        raise ValueError(msg)
    return value


def _apply_run_override(task: TaskProtocol, name: str, data: object) -> None:
    try:
        _set_run_override(task, name, data)
    except (ValueError, TypeError, OverflowError) as error:
        logger.warning("Ignoring plugin before-hook run override %r: %s", name, error)
        return
    logger.info("Plugin before-hook override applied: run.%s for %s", name, task.get_name())


def _apply_input_override(task: TaskProtocol, name: str, data: object) -> None:
    try:
        value = _coerce_input_override(task, name, data)
    except (ValueError, TypeError, OverflowError) as error:
        logger.warning("Ignoring plugin before-hook input override %r: %s", name, error)
        return
    task.input_overrides[name] = value
    logger.info("Plugin before-hook override applied: input.%s for %s", name, task.get_name())
