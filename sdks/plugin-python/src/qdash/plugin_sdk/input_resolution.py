"""Resolve a task's declared calibration inputs from stored calibration records.

A backend that reads its qubit's calibration from QDash gets one mapping of parameter
name to stored record (``{"value": ..., "unit": ..., "error": ..., ...}``).
:func:`resolve_database_inputs` matches each ``input_spec`` declaration against that
mapping, converts frequency and time values into the declared unit, and builds the
:class:`~qdash.plugin_sdk.parameters.InputParameterModel` QDash records for provenance::

    def preprocess(self, backend: BaseBackend, qid: str) -> PreProcessResult:
        if not self.input_parameters_from_snapshot:
            resolved = resolve_database_inputs(
                type(self).input_spec, backend.get_qubit_calibration_data(qid),
                self.input_parameters,
            )
            self.input_parameters = resolved.inputs
            resolved.raise_for_missing()
        return PreProcessResult(
            input_parameters=self.input_parameters, run_parameters=self.run_parameters
        )
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from typing_extensions import TypeIs

from qdash.plugin_sdk.parameters import InputParameterModel, InputParameterSpec
from qdash.plugin_sdk.units import convert_unit, parse_unit, unit_family

__all__ = ["ResolvedInputs", "resolve_database_inputs"]


@dataclass(frozen=True)
class ResolvedInputs:
    """The inputs :func:`resolve_database_inputs` resolved, and the required ones it missed.

    ``inputs`` holds every stored input even when a required one is missing, so a task can
    keep them: QDash applies input overrides after a failed preprocess, and an override may
    supply only the missing inputs.
    """

    inputs: dict[str, InputParameterModel]
    missing: tuple[str, ...] = ()

    def raise_for_missing(self) -> None:
        """Raise when a ``database_required`` input was not stored.

        Raises:
            ValueError: ``missing`` is not empty.
        """
        if self.missing:
            names = ", ".join(repr(name) for name in self.missing)
            msg = f"Required input parameter {names} was not found in the calibration database"
            raise ValueError(msg)


def _is_number(value: object) -> TypeIs[int | float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _stored_in_declared_unit(
    name: str, declaration: InputParameterSpec, stored: Mapping[str, Any]
) -> tuple[Any, Any]:
    """Return a stored value and error in the unit ``declaration`` declares.

    Values without a stored unit, non-numeric values, and inputs whose declared unit is not
    a frequency or time are returned unchanged.

    Raises:
        ValueError: The stored unit is unknown or does not convert to the declared unit.
    """
    value, error = stored.get("value"), stored.get("error")
    stored_unit = stored.get("unit")
    family = unit_family(declaration.unit)
    if family is None or not isinstance(stored_unit, str) or not stored_unit.strip():
        return value, error
    if not _is_number(value):
        return value, error
    try:
        source = parse_unit(stored_unit)
    except ValueError as err:
        msg = f"Input {name!r} is stored in unknown unit {stored_unit!r}"
        raise ValueError(msg) from err
    if source == declaration.unit:
        return value, error
    if unit_family(source) != family:
        msg = (
            f"Input {name!r} is stored in {stored_unit!r}, which does not convert to "
            f"{str(declaration.unit)!r}"
        )
        raise ValueError(msg)
    converted_error = (
        convert_unit(float(error), source, declaration.unit) if _is_number(error) else error
    )
    return convert_unit(float(value), source, declaration.unit), converted_error


def resolve_database_inputs(
    declarations: Mapping[str, InputParameterSpec],
    stored: Mapping[str, Any],
    current: Mapping[str, InputParameterModel],
) -> ResolvedInputs:
    """Resolve ``declarations`` against one qubit's stored calibration records.

    A declaration reads its ``parameter_name`` (or its key), then its
    ``parameter_aliases``, then its ``fallback_parameter_names``, and takes the first
    record that has a value. ``default_only`` declarations are skipped. An input that is
    not stored keeps its model from ``current``; a missing ``database_required`` input is
    also named in :attr:`ResolvedInputs.missing`. ``current`` is not modified.

    Args:
        declarations: The task's ``input_spec``.
        stored: Stored records by parameter name, as
            :meth:`~qdash.plugin_sdk.backend.BaseBackend.get_qubit_calibration_data` returns.
        current: The task's current ``input_parameters``.

    Raises:
        ValueError: A stored unit is unknown or does not convert to the declared unit.
    """
    resolved = dict(current)
    missing: list[str] = []
    for key, declaration in declarations.items():
        if declaration.resolution == "default_only":
            continue
        lookup = declaration.parameter_name or key
        names = (lookup, *declaration.parameter_aliases, *declaration.fallback_parameter_names)
        found = next(
            (
                (name, record)
                for name in names
                if isinstance(record := stored.get(name), Mapping)
                and record.get("value") is not None
            ),
            None,
        )
        if found is None:
            if declaration.resolution == "database_required":
                missing.append(lookup)
            continue
        name, record = found
        value, error = _stored_in_declared_unit(name, declaration, record)
        baseline = resolved.get(key) or declaration.create_model()
        resolved[key] = InputParameterModel(
            parameter_name=name,
            qid_role=declaration.qid_role,
            value=value,
            value_type=declaration.value_type,
            error=error,
            unit=declaration.unit,
            description=record.get("description") or declaration.description,
            ui_group=declaration.ui_group,
            ui_group_collapsed=declaration.ui_group_collapsed,
            calibrated_at=record.get("calibrated_at") or baseline.calibrated_at,
            execution_id=record.get("execution_id", ""),
            task_id=record.get("task_id", ""),
        )
    return ResolvedInputs(inputs=resolved, missing=tuple(missing))
