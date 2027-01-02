"""Map a task's measured outputs to the calibration parameter names they publish.

Postprocess acceptance, the task state's ``calib_data`` write, and the result saver's
database and backend writes expand outputs through :func:`expand_publish_targets`, so
they agree on the published names and refuse the same collisions.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, TypeVar

from qdash.datamodel.task import TaskResultOutputParameter
from qdash.plugin_sdk import OutputParameterSpec
from qdash.workflow.execution.task.results.measurement_values import (
    invalid_measured_field,
    measured_fields,
)

if TYPE_CHECKING:
    from qdash.workflow.execution.task.types import TaskProtocol

P = TypeVar("P")

OutputParameterMap = Mapping[str, TaskResultOutputParameter]
"""Output parameters keyed by name; values are parameter models or plain dicts."""

PublishTargets = dict[str, tuple[str, ...]]
"""Calibration parameter names each measured output publishes to."""


def resolve_publish_targets(
    task: TaskProtocol,
    output_parameters: Mapping[str, object],
) -> PublishTargets:
    """Map each measured output to the calibration parameter names it publishes.

    An output without a ``publish_targets`` declaration publishes under its own
    name. The same expansion feeds the calibration database write, the in-memory
    ``calib_data``, and the backend params YAML update, so every consumer sees
    the published names rather than the raw output names.
    """
    output_spec = task.output_spec
    publish_targets: PublishTargets = {}
    for output_name in output_parameters:
        declaration = output_spec.get(output_name)
        declared_targets = (
            declaration.publish_targets if isinstance(declaration, OutputParameterSpec) else ()
        )
        publish_targets[output_name] = declared_targets or (output_name,)
    return publish_targets


def expand_publish_targets(
    output_parameters: Mapping[str, P],
    publish_targets: Mapping[str, Sequence[str]] | None,
    publish_as: Callable[[str, P, str], P],
    *,
    task_name: str | None = None,
) -> dict[str, P]:
    """Key output parameters by the calibration parameter names they publish.

    An output missing from ``publish_targets``, or without targets, publishes under its
    own name and keeps its parameter object. Every target of an output that declares
    targets receives ``publish_as(output_name, parameter, target)``.

    Raises
    ------
    ValueError
        If two outputs publish to the same calibration parameter name; ``task_name``,
        when given, is named in the message.
    """
    published: dict[str, P] = {}
    for output_name, parameter in output_parameters.items():
        declared = (
            tuple(publish_targets.get(output_name, ())) if publish_targets is not None else ()
        )
        targets = declared or (output_name,)
        for target in targets:
            if target in published:
                owner = f" in {task_name}" if task_name is not None else ""
                raise ValueError(f"Multiple outputs publish to '{target}'{owner}")
            if targets == (output_name,):
                published[target] = parameter
            else:
                published[target] = publish_as(output_name, parameter, target)
    return published


def require_publishable(task_name: str, output_name: str, parameter: object) -> None:
    """Refuse an output whose ``value`` or ``error`` is not a finite number or ``None``.

    Outputs are validated before they are stored, but a task result can still be changed
    afterward, so the calibration database and backend parameter files check again before
    they are written.

    Raises:
        ValueError: The output holds a bool, a non-finite number, or a non-numeric value.
    """
    invalid = invalid_measured_field(*measured_fields(parameter))
    if invalid is not None:
        field_name, item = invalid
        msg = (
            f"Refusing to publish {task_name}.{output_name}: its {field_name} {item!r} is "
            "not a finite number"
        )
        raise ValueError(msg)
