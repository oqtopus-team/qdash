"""Resolve a task's declared calibration inputs from stored calibration records.

A backend that reads its qubit's calibration from QDash gets one mapping of parameter
name to stored record (``{"value": ..., "unit": ..., "error": ..., ...}``).
:func:`resolve_database_inputs` matches each ``input_spec`` declaration against that
mapping, converts frequency and time values into the declared unit, and builds the
:class:`~qdash.plugin_sdk.parameters.InputParameterModel` QDash records for provenance::

    def resolve_inputs(self, backend: BaseBackend, qid: str) -> None:
        if not self.input_parameters_from_snapshot:
            resolved = resolve_database_inputs(
                type(self).input_spec, backend.get_qubit_calibration_data(qid),
                self.input_parameters,
            )
            self.input_parameters = resolved.inputs
            resolved.raise_for_missing()
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from qdash.plugin_sdk.parameters import InputParameterModel, InputParameterSpec
from qdash.plugin_sdk.units import (
    Unit,
    convert_unit,
    normalize_unit_label,
    parse_unit,
    unit_family,
)

__all__ = ["ResolvedInputs", "resolve_database_inputs"]


@dataclass(frozen=True)
class ResolvedInputs:
    """The inputs :func:`resolve_database_inputs` resolved, and the required ones it missed.

    ``inputs`` holds every stored input even when a required one is missing, so a task can
    keep them: QDash applies input overrides after a failed ``resolve_inputs``, and an override may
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


# Legacy calibration documents spell kilohertz "KHz", which ``parse_unit`` rejects.
_LEGACY_STORED_UNITS: Final[dict[str, Unit]] = {"KHz": Unit.kHz}


def _finite_number(value: object) -> float | int | None:
    """Return ``value`` as a finite number, parsing a numeric string, or ``None``.

    ``InputParameterModel`` coerces a numeric string such as ``"5.1"`` to a float, so such a
    string is checked and converted like the number it becomes. Booleans are not numbers.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            return None
    if isinstance(value, (int, float)) and math.isfinite(value):
        return value
    return None


def _stored_unit(name: str, raw: str, *, scaled: bool) -> Unit | str:
    """Return the stored unit label ``raw`` names.

    For a frequency or time declaration (``scaled``) only a unit :func:`parse_unit` knows is
    accepted, since a custom label has no scale; otherwise a custom label is kept as is.
    """
    text = raw.strip()
    legacy = _LEGACY_STORED_UNITS.get(text)
    if legacy is not None:
        return legacy
    try:
        return parse_unit(text) if scaled else normalize_unit_label(text)
    except ValueError as err:
        msg = f"Input {name!r} is stored in unknown unit {raw!r}"
        raise ValueError(msg) from err


def _stored_in_declared_unit(
    name: str, declaration: InputParameterSpec, stored: Mapping[str, Any]
) -> tuple[Any, Any]:
    """Return a stored value and error in the unit ``declaration`` declares.

    A finite number or numeric string is checked against its stored unit and, for a
    frequency or time declaration, converted into the declared unit; its error goes through
    the same conversion. Any other value (a list, a non-numeric string, NaN) is returned
    unchanged for ``InputParameterModel`` to validate.

    Raises:
        ValueError: The declared unit is not empty and the stored number has no unit, since
            its scale is unknown; or the stored unit is unknown, or is not the declared unit
            and does not convert to it.
    """
    value, error = stored.get("value"), stored.get("error")
    number = _finite_number(value)
    if number is None:
        return value, error
    declared = declaration.unit
    raw_unit = stored.get("unit")
    if raw_unit is None or (isinstance(raw_unit, str) and not raw_unit.strip()):
        if declared == Unit.none:
            return number, error
        msg = (
            f"Input {name!r} has no stored unit, so it cannot be read in the declared unit "
            f"{str(declared)!r}"
        )
        raise ValueError(msg)
    # A malformed non-string unit is reported as an unknown unit.
    unit_text = raw_unit if isinstance(raw_unit, str) else str(raw_unit)
    family = unit_family(declared)
    source = _stored_unit(name, unit_text, scaled=family is not None)
    error_number = _finite_number(error)
    if source == declared:
        return number, error if error_number is None else error_number
    if family is None or unit_family(source) != family:
        msg = (
            f"Input {name!r} is stored in {unit_text!r}, which does not convert to "
            f"{str(declared)!r}"
        )
        raise ValueError(msg)
    converted_error = (
        error if error_number is None else convert_unit(error_number, source, declared)
    )
    return convert_unit(number, source, declared), converted_error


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
        ValueError: A stored number has no unit while the declared unit is not empty, or
            its stored unit is unknown or does not convert to the declared unit.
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
