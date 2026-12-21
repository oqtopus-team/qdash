"""Canonical parameter checks shared by :mod:`qdash.plugin_sdk.testing`."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.plugin_sdk._testing_resources import check
from qdash.plugin_sdk.canonical_params import CANONICAL_PARAMETERS
from qdash.plugin_sdk.parameters import InputParameterSpec, OutputParameterSpec
from qdash.plugin_sdk.units import normalize_unit_label

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.plugin_sdk.task import BaseTask


def _database_names(key: str, spec: InputParameterSpec | OutputParameterSpec) -> tuple[str, ...]:
    """Return every database parameter name a declaration reads or writes."""
    if isinstance(spec, InputParameterSpec):
        if spec.resolution == "default_only":
            return ()
        return (
            spec.parameter_name or key,
            *spec.parameter_aliases,
            *spec.fallback_parameter_names,
        )
    # Non-empty publish targets replace the output key as the stored names.
    return spec.publish_targets or (key,)


def check_canonical_parameters(task_cls: type[BaseTask]) -> None:
    """Assert that ``task_cls`` stores canonical parameters in their canonical unit and type."""
    owner = f"Task {task_cls.name!r} ({task_cls.__name__})"
    declared: tuple[tuple[str, Mapping[str, InputParameterSpec | OutputParameterSpec]], ...] = (
        ("input", task_cls.input_spec),
        ("output", task_cls.output_spec),
    )
    for kind, specs in declared:
        for key, spec in specs.items():
            for name in _database_names(key, spec):
                canonical = CANONICAL_PARAMETERS.get(name)
                if canonical is None:
                    continue
                label = f"{owner} {kind} {key!r}" + ("" if name == key else f" (as {name!r})")
                check(
                    normalize_unit_label(spec.unit) == canonical.unit,
                    f"{label} declares unit {str(spec.unit)!r}, but the canonical parameter "
                    f"{name!r} is stored in {str(canonical.unit)!r}; declare it with "
                    f"qdash.plugin_sdk.canonical_params.{name}",
                )
                check(
                    spec.value_type == canonical.value_type,
                    f"{label} declares value_type {spec.value_type!r}, but the canonical "
                    f"parameter {name!r} is {canonical.value_type!r}",
                )
