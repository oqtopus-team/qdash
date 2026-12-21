"""QUA statements the task programs share, across the qm-qua releases the plugin supports.

The QUA builders call these only while building a program, so ``qm.qua`` is imported inside
each function and importing this module never needs the ``backend`` extra.
"""

from __future__ import annotations

from typing import Any

from qdash_qm.tasks.base import CLOCK_CYCLE_NS


def declare_output_stream() -> Any:
    """Declare a QUA result stream.

    qm-qua 1.6 names it ``declare_output_stream`` and deprecates ``declare_stream``; older
    releases have only ``declare_stream``.
    """
    from qm import qua

    declare = getattr(qua, "declare_output_stream", None)
    if declare is None:
        declare = qua.declare_stream
    return declare()


def settle_after_readout(xy: Any, resonator: Any, relaxation_ns: int) -> None:
    """Align the qubit's channels after a readout, then let the qubit relax on both.

    The ``align`` comes first, so the relaxation starts once the readout has ended on every
    channel and the next shot's first pulse cannot start under the readout.
    """
    from qm.qua import align, wait

    align(xy.name, resonator.name)
    wait(relaxation_ns // CLOCK_CYCLE_NS, xy.name, resonator.name)


__all__ = ["declare_output_stream", "settle_after_readout"]
