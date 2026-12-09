import logging
from datetime import timedelta
from typing import Any, TypeVar

from pydantic import BaseModel

from qdash.common.units import convert_unit, pint_unit_name
from qdash.common.utils.datetime import now, to_datetime
from qdash.plugin_sdk import Unit, is_frequency_unit

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)


def _frequency_in_ghz(field: str, value: Any, stored_unit: Any) -> Any:
    """Return a frequency in GHz, the unit Qubex reads from props.yaml.

    QDash stores some frequencies in MHz or kHz, and older records of the same parameter in
    GHz, so the record's own unit decides the conversion. Values without a frequency unit are
    returned unchanged.
    """
    if not isinstance(stored_unit, str) or not is_frequency_unit(pint_unit_name(stored_unit)):
        return value
    try:
        return convert_unit(value, stored_unit, Unit.GHz)
    except ValueError:
        # Drop only this non-finite or non-numeric frequency instead of failing the chip.
        logger.warning("Skipping %s=%r: not a finite frequency", field, value)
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
                try:
                    v = convert_unit(v, Unit.us, Unit.ns)
                except ValueError:
                    # Drop only this non-finite or non-numeric time instead of failing the chip.
                    logger.warning("Skipping %s=%r: not a finite time", field, v)
                    v = None
            else:
                v = _frequency_in_ghz(field, v, value.get("unit"))
            setattr(result, field, v)
        if field == "zx90_gate_fidelity" and v is not None and v > 1.0:
            # Ensure fidelity is within [0, 1]
            v = None
            setattr(result, field, v)

    return result
