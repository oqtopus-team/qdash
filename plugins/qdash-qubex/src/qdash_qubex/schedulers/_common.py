"""What the Qubex target planners share: target IDs, step options, and stored values.

Every helper reads only a :class:`~qdash.plugin_sdk.TargetPlanRequest`, so the planners run
wherever the plugin SDK does, without the ``qubex`` library.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Final

from qdash.plugin_sdk import ParameterModel, Unit

if TYPE_CHECKING:
    from collections.abc import Iterable

    from qdash.plugin_sdk import TargetPlanRequest

_QUBIT_NUMBER: Final = re.compile(r"0|[1-9][0-9]*")
"""A qubit ID as QDash's targets name one: a decimal number without leading zeros."""


def qid_order(qid: str) -> tuple[int, int | str]:
    """Sort key putting numeric qubit IDs in numeric order, before any other ID."""
    return (0, int(qid)) if is_qubit(qid) else (1, qid)


def is_qubit(target: str) -> bool:
    """Whether ``target`` is a qubit ID: ``"0"`` or ``"12"``, never ``"00"`` or ``"q1"``."""
    return _QUBIT_NUMBER.fullmatch(target) is not None


def pair_qubits(target: str) -> tuple[str, str] | None:
    """``(control, target)`` of a ``"<control>-<target>"`` coupling of two distinct qubit
    IDs, else ``None`` (``"0-0"``, ``"0-00"`` and ``"q1-q2"`` name no coupling)."""
    control, separator, other = target.partition("-")
    if not separator or not is_qubit(control) or not is_qubit(other) or control == other:
        return None
    return control, other


def flag(options: Mapping[str, Any], name: str) -> bool:
    """Option ``name`` as a bool, ``False`` when unset.

    Raises:
        TypeError: It is set to something other than a bool.
    """
    value = options.get(name, False)
    if not isinstance(value, bool):
        msg = f"Option {name!r} must be true or false, got {value!r}"
        raise TypeError(msg)
    return value


def number(options: Mapping[str, Any], name: str) -> float | None:
    """Option ``name`` as a finite number, ``None`` when unset.

    Raises:
        TypeError: It is set to something other than a finite int or float.
    """
    value = options.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        msg = f"Option {name!r} must be a finite number, got {value!r}"
        raise TypeError(msg)
    return float(value)


def choice(options: Mapping[str, Any], name: str, allowed: Iterable[str]) -> str | None:
    """Option ``name``, one of ``allowed``, or ``None`` when unset.

    Raises:
        ValueError: It is set to anything else.
    """
    value = options.get(name)
    if value is None:
        return None
    known = tuple(allowed)
    if value not in known:
        msg = f"Option {name!r} must be one of {list(known)}, got {value!r}"
        raise ValueError(msg)
    return str(value)


def qubit_set(options: Mapping[str, Any], name: str) -> frozenset[str]:
    """Option ``name``, a list of qubit IDs, as a set (empty when unset).

    Raises:
        TypeError: It is not a list, tuple or set of strings.
    """
    value = options.get(name, ())
    if not isinstance(value, list | tuple | set | frozenset) or not all(
        isinstance(item, str) for item in value
    ):
        msg = f"Option {name!r} must be a list of qubit IDs, got {value!r}"
        raise TypeError(msg)
    return frozenset(value)


@dataclass(frozen=True)
class Stored:
    """A stored parameter's value and unit label (``""`` when it has none)."""

    value: float
    unit: str


def stored(request: TargetPlanRequest, target: str, name: str) -> Stored | None:
    """Parameter ``name`` of ``target`` as stored, ``None`` when it has no value.

    A parameter is stored as a ``ParameterModel``, as a mapping with a ``value`` and a
    ``unit``, or as a bare number. A value that is not a finite number (a bool, NaN or
    infinity) is no value: it never decides a selection.
    """
    entry = request.calibration_state.get(target, {}).get(name)
    if isinstance(entry, ParameterModel):
        value, unit = entry.value, entry.unit
    elif isinstance(entry, Mapping):
        value, unit = entry.get("value"), entry.get("unit")
    else:
        value, unit = entry, None
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return Stored(float(value), "" if unit is None else str(unit).strip())


def exact(value: float) -> Decimal:
    """``value`` as the decimal number it was written as (``0.1`` is exactly 0.1), so a
    scaling by a power of ten rounds nothing."""
    return Decimal(repr(value))


# A value without a unit is in GHz, as QDash stores qubit frequencies.
_GHZ_PER_UNIT: Final[Mapping[str, Decimal]] = {
    "": Decimal(1),
    Unit.Hz.value: Decimal("1e-9"),
    Unit.kHz.value: Decimal("1e-6"),
    Unit.MHz.value: Decimal("1e-3"),
    Unit.GHz.value: Decimal(1),
    "THz": Decimal("1e3"),
}


def in_ghz(found: Stored) -> Decimal | None:
    """A frequency in GHz, scaled exactly, or ``None`` when its unit is no frequency unit.

    5000.1 MHz and 5.0001 GHz are then the same frequency, while 5.0000001 GHz stays
    above 5 GHz."""
    scale = _GHZ_PER_UNIT.get(found.unit)
    return None if scale is None else exact(found.value) * scale


_FRACTION_PER_UNIT: Final[Mapping[str, Decimal]] = {
    "": Decimal(1),
    Unit.au.value: Decimal(1),
    Unit.percent.value: Decimal("0.01"),
}


def as_fraction(found: Stored) -> Decimal | None:
    """A fidelity as a fraction, scaled exactly (95.02 % is 0.9502), or ``None`` when its
    unit is not one a fidelity is stored in."""
    scale = _FRACTION_PER_UNIT.get(found.unit)
    return None if scale is None else exact(found.value) * scale


def plain(value: Decimal) -> str:
    """``value`` without trailing zeros or an exponent, for a reason a person reads."""
    return format(value.normalize(), "f")


def candidate_qubits(request: TargetPlanRequest) -> tuple[str, ...]:
    """The qubits a one-qubit step may run on: its candidate targets, else its candidate
    qubits in numeric order."""
    if request.candidate_targets:
        return tuple(dict.fromkeys(request.candidate_targets))
    return tuple(sorted(request.candidate_qids, key=qid_order))


def local_slots(request: TargetPlanRequest) -> dict[str, int]:
    """Each MUX qubit's local slot: option ``local_slots`` when it gives one, else the
    qubit's place among the qubits of its MUX in numeric order (on the legacy layout,
    MUX ``N`` holding qubits ``4N`` to ``4N + 3``, the qubit ID modulo 4).

    Raises:
        TypeError: ``local_slots`` is not a mapping of qubit IDs to non-negative ints.
    """
    members: dict[int, list[str]] = {}
    for qid, mux in request.qid_to_mux.items():
        members.setdefault(mux, []).append(qid)
    slots = {
        qid: slot
        for qids in members.values()
        for slot, qid in enumerate(sorted(qids, key=qid_order))
    }
    given = request.options.get("local_slots", {})
    if not isinstance(given, Mapping) or not all(
        isinstance(qid, str) and isinstance(slot, int) and not isinstance(slot, bool) and slot >= 0
        for qid, slot in given.items()
    ):
        msg = f"Option 'local_slots' must map qubit IDs to non-negative ints, got {given!r}"
        raise TypeError(msg)
    return {**slots, **{qid: slot for qid, slot in given.items() if qid in request.qid_to_mux}}
