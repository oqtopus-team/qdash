"""How QDash calibration parameters map onto native LabOne Q transmon parameters.

QDash stores values in its canonical units (GHz, μs, a.u.), and a ``TunableTransmonQubit``
keeps SI units (Hz, s) and amplitudes as a fraction of the output range. Every place a value
crosses between the two goes through :data:`PARAMETER_MAP`: the stored calibration a task
reads, the baseline a task falls back on, and the export of accepted results into the
serialized QPU. A value is converted by an exact power of ten (``convert_unit``), checked to be
finite, and refused when its unit is not the one QDash declares for it; a value in an unknown
or incompatible unit is never written.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Final

from qdash.plugin_sdk import Unit, convert_unit


class ParameterMappingError(ValueError):
    """A QDash value cannot be converted to its native LabOne Q parameter."""


@dataclass(frozen=True)
class ParameterMapping:
    """One QDash parameter and the native transmon parameter it corresponds to.

    Attributes:
        qdash_name: The QDash parameter name, such as ``qubit_frequency``.
        qdash_unit: The unit QDash stores it in.
        native_name: The ``TunableTransmonQubitParameters`` field, such as
            ``resonance_frequency_ge``.
        native_unit: The unit LabOne Q keeps it in.

    """

    qdash_name: str
    qdash_unit: Unit
    native_name: str
    native_unit: Unit

    def to_native(self, value: object, unit: object = None) -> float:
        """Return a QDash value in the native unit.

        Args:
            value: The value as QDash stores it.
            unit: Its recorded unit; ``None`` means :attr:`qdash_unit`.

        Raises:
            ParameterMappingError: If the value is not a finite number before or after the
                conversion, or the unit does not convert to the native one.

        """
        number = _finite(self.qdash_name, value)
        source = self.qdash_unit if unit is None or unit == "" else unit
        if self.qdash_unit == self.native_unit:
            if str(source) != self.qdash_unit.value:
                raise ParameterMappingError(
                    f"{self.qdash_name} is recorded in {source!r}, not {self.qdash_unit.value!r}"
                )
            return number
        try:
            converted = convert_unit(number, str(source), self.native_unit)
        except ValueError as e:
            raise ParameterMappingError(
                f"{self.qdash_name} in {source!r} does not convert to {self.native_unit.value}: {e}"
            ) from e
        return _finite_after_conversion(self.native_name, converted, number, str(source))

    def to_qdash(self, value: object) -> float:
        """Return a native value in the QDash unit.

        Raises:
            ParameterMappingError: If the value is not a finite number, before or after the
                conversion.

        """
        number = _finite(self.native_name, value)
        if self.qdash_unit == self.native_unit:
            return number
        converted = convert_unit(number, self.native_unit, self.qdash_unit)
        return _finite_after_conversion(self.qdash_name, converted, number, self.native_unit.value)


def _finite(name: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ParameterMappingError(f"{name} must be a finite number, got {value!r}")
    return float(value)


def _finite_after_conversion(name: str, converted: float, value: float, unit: str) -> float:
    # A finite value can overflow in the conversion, as 1e308 GHz does in Hz.
    if not math.isfinite(converted):
        raise ParameterMappingError(
            f"{name} of {value!r} {unit} is out of range once converted (got {converted!r})"
        )
    return converted


PARAMETER_MAP: Final[Mapping[str, ParameterMapping]] = MappingProxyType(
    {
        item.qdash_name: item
        for item in (
            ParameterMapping("readout_frequency", Unit.GHz, "readout_resonator_frequency", Unit.Hz),
            ParameterMapping("qubit_frequency", Unit.GHz, "resonance_frequency_ge", Unit.Hz),
            ParameterMapping("pi_amplitude", Unit.au, "ge_drive_amplitude_pi", Unit.au),
            ParameterMapping("hpi_amplitude", Unit.au, "ge_drive_amplitude_pi2", Unit.au),
            ParameterMapping("t1", Unit.us, "ge_T1", Unit.s),
            ParameterMapping("t2_star", Unit.us, "ge_T2_star", Unit.s),
        )
    }
)
"""QDash parameter name to its native mapping; only these are ever exported."""


def parameter_value(parameter: object) -> tuple[object, object]:
    """Return the ``(value, unit)`` of an output parameter model or its dumped mapping."""
    if isinstance(parameter, Mapping):
        return parameter.get("value"), parameter.get("unit")
    return getattr(parameter, "value", None), getattr(parameter, "unit", None)


def native_changes(output_parameters: Mapping[str, Any]) -> dict[str, tuple[str, float]]:
    """Return the native parameter changes ``output_parameters`` imply.

    Outputs without a mapping are skipped; they stay in QDash only.

    Returns:
        Native parameter name to ``(qdash_name, native_value)``.

    Raises:
        ParameterMappingError: If a mapped output has no finite value or an incompatible unit,
            or two outputs map to the same native parameter.

    """
    changes: dict[str, tuple[str, float]] = {}
    for name, parameter in output_parameters.items():
        mapping = PARAMETER_MAP.get(name)
        if mapping is None:
            continue
        value, unit = parameter_value(parameter)
        if mapping.native_name in changes:
            raise ParameterMappingError(
                f"{name} and {changes[mapping.native_name][0]} both set {mapping.native_name}"
            )
        changes[mapping.native_name] = (name, mapping.to_native(value, unit))
    return changes
