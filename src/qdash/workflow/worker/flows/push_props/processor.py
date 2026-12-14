import logging
from datetime import timedelta
from typing import Any, TypeVar

from pydantic import BaseModel

from qdash.common.units import convert_unit, pint_unit_name
from qdash.common.utils.datetime import now, to_datetime
from qdash.plugin_sdk import Unit, is_frequency_unit, is_time_unit

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

# Exported fields Qubex reads as a frequency in GHz.
_FREQUENCY_FIELDS = frozenset(
    {
        "qubit_frequency",
        "qubit_anharmonicity",
        "static_zz_interaction",
        "qubit_qubit_coupling_strength",
    }
)


def _stored_unit_name(field: str, value: Any, stored_unit: Any, kind: str) -> str | None:
    """Return the pint name of a stored unit, or ``None`` after logging why it is unusable.

    A frequency or time without a stored unit has an unknown scale, so it is never assumed
    to be in the unit Qubex reads.
    """
    if not isinstance(stored_unit, str) or not stored_unit.strip():
        logger.warning("Skipping %s=%r: the stored %s has no unit", field, value, kind)
        return None
    return pint_unit_name(stored_unit)


def _frequency_in_ghz(field: str, value: Any, stored_unit: Any) -> Any:
    """Return a frequency in GHz, the unit Qubex reads from props.yaml.

    QDash stores some frequencies in MHz or kHz, and older records of the same parameter in
    GHz, so the record's own unit decides the conversion. A frequency field without a
    stored unit, or with a unit outside the frequency family, is dropped. Other fields are
    returned unchanged.
    """
    if field not in _FREQUENCY_FIELDS:
        return value
    unit_name = _stored_unit_name(field, value, stored_unit, "frequency")
    if unit_name is None:
        return None
    if not is_frequency_unit(unit_name):
        logger.warning("Skipping %s=%r: %r is not a frequency unit", field, value, stored_unit)
        return None
    try:
        return convert_unit(value, stored_unit, Unit.GHz)
    except ValueError:
        # Drop only this non-finite or non-numeric frequency instead of failing the chip.
        logger.warning("Skipping %s=%r: not a finite frequency", field, value)
        return None


def _time_in_ns(field: str, value: Any, stored_unit: Any) -> Any:
    """Return a time in ns, the unit Qubex reads from props.yaml, or ``None`` if unusable."""
    unit_name = _stored_unit_name(field, value, stored_unit, "time")
    if unit_name is None:
        return None
    if not is_time_unit(unit_name):
        logger.warning("Skipping %s=%r: %r is not a time unit", field, value, stored_unit)
        return None
    try:
        return convert_unit(value, stored_unit, Unit.ns)
    except ValueError:
        # Drop only this non-finite or non-numeric time instead of failing the chip.
        logger.warning("Skipping %s=%r: not a finite time", field, value)
        return None


def _process_data(
    raw_data: dict[str, Any],
    field_map: dict[str, str],
    model_cls: type[T],
    within_24hrs: bool = False,
    cutoff_hours: int = 24,
) -> T:
    result = model_cls()
    if not raw_data:
        return result

    current_time = now()
    cutoff = current_time - timedelta(hours=cutoff_hours)

    for key, value in raw_data.items():
        calibrated_at = value.get("calibrated_at")
        is_recent = True
        if within_24hrs:
            if calibrated_at:
                try:
                    calibrated_at_dt = to_datetime(calibrated_at)
                    if calibrated_at_dt is not None:
                        is_recent = calibrated_at_dt >= cutoff
                    else:
                        is_recent = False
                except Exception:
                    is_recent = False
            else:
                # If within_24hrs is True but calibrated_at is missing, exclude the data
                is_recent = False

        v = value.get("value") if is_recent else None
        field = field_map.get(key)
        if v is not None and field is not None and field != "":
            if field.startswith("t"):
                v = _time_in_ns(field, v, value.get("unit"))
            else:
                v = _frequency_in_ghz(field, v, value.get("unit"))
            setattr(result, field, v)
        if field == "zx90_gate_fidelity" and v is not None and v > 1.0:
            # Ensure fidelity is within [0, 1]
            v = None
            setattr(result, field, v)

    return result
