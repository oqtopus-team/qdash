"""The averaged-sweep shape every task's native schedule shares.

Each task builds a Qblox Scheduler ``Schedule`` of the same shape, the one Qblox's
fixed-frequency transmon tune-up uses: optional clock settings, then an outer loop over the
repetitions around an inner ``linspace`` loop over the sweep, whose body ends with a
``Measure`` that labels its acquisition with the swept value. The ``HardwareAgent`` averages
the acquisitions with equal coordinates, which leaves one value per sweep point.

``qblox_scheduler`` is imported only when a builder runs, inside a runner that executes
schedules, so importing this module never needs the ``backend`` extra.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from qdash_qblox.backend import ACQ_LABEL

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from types import ModuleType

    from qdash_qblox.backend import ScheduleBuilder


@dataclass(frozen=True)
class Sweep:
    """An evenly spaced sweep, as a Qblox ``linspace`` loop runs it.

    Attributes:
        start: The first value, in SI units.
        stop: The last value, included.
        points: The number of values.
        dtype: The ``DType`` member of the swept quantity, such as ``FREQUENCY``.
        coord: The coordinate the acquisition is labeled with.

    """

    start: float
    stop: float
    points: int
    dtype: str
    coord: str


def clock_name(element: Any, clock: str) -> str:
    """Return the clock ``<element>.<clock>`` a transmon element defines (``01``, ``ro``)."""
    return f"{element.name}.{clock}"


def drive_port(element: Any) -> str:
    """Return the microwave drive port of a transmon element."""
    return str(element.ports.microwave)


def averaged_sweep(
    program: str,
    *,
    repetitions: int,
    sweep: Sweep,
    clocks: Sequence[tuple[str, float]],
    body: Callable[[ModuleType, Any, Any], Sequence[Any]],
) -> ScheduleBuilder:
    """Return the builder of an averaged sweep schedule.

    Args:
        program: The schedule's name.
        repetitions: The repetitions averaged per sweep point.
        sweep: The swept quantity.
        clocks: ``(clock suffix, frequency in Hz)`` settings made once before the loops, such
            as ``("ro", 7.6e9)``.
        body: Returns the operations of one sweep point, given ``qblox_scheduler``, the
            device element, and the swept loop variable. The builder appends the ``Measure``.

    """

    def build(element: Any) -> Any:
        import qblox_scheduler as qs

        schedule = qs.Schedule(program)
        for clock, frequency in clocks:
            schedule.add(
                qs.SetClockFrequency(clock=clock_name(element, clock), frequency=frequency)
            )
        with (
            schedule.loop(qs.arange(0, repetitions, 1, qs.DType.NUMBER)),
            schedule.loop(
                qs.linspace(sweep.start, sweep.stop, sweep.points, getattr(qs.DType, sweep.dtype))
            ) as value,
        ):
            for operation in body(qs, element, value):
                schedule.add(operation)
            schedule.add(qs.Measure(element.name, acq_label=ACQ_LABEL, coords={sweep.coord: value}))
        return schedule

    return build


__all__ = ["Sweep", "averaged_sweep", "clock_name", "drive_port"]
