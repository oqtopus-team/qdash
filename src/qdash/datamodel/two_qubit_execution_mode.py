"""Execution modes of two-qubit calibration steps.

``automatic`` (the default)
    The step runs the CR schedule of an earlier ``GenerateCRSchedule`` step, or
    groups the pairs itself: exactly the directed pairs of ``CouplingTargets``
    whose qubits are still candidates, or pairs the scheduler picks among the
    candidate qubits for other targets. The scheduler colors the pairs into
    conflict-free groups and ``max_parallel_ops`` caps the pairs of one group.

``manual``
    The step's ``rounds`` list the directed ``(control, target)`` pairs of each
    round, e.g. ``rounds=[[("0", "1"), ("4", "5")], [("8", "9")]]``. Rounds run
    in the written order, the pairs of a round run in parallel and the next round
    starts after every pair of the round has finished. The rounds are never
    regrouped, reordered, reversed or split, an earlier CR schedule is not used,
    and ``max_parallel_ops`` is rejected because it only caps automatic groups.
    :mod:`qdash.common.manual_rounds` checks the rounds before any pair runs.

``auto``
    The same as ``automatic`` unless the step lists ``rounds``: with ``auto``, or without a
    mode, they run as ``manual``, while an explicit ``automatic`` rejects them.

The step's ``scheduling_policy`` orders the pairs of either mode.
"""

from __future__ import annotations

from typing import Literal

TwoQubitExecutionMode = Literal["automatic", "manual", "auto"]

TWO_QUBIT_EXECUTION_MODES: tuple[TwoQubitExecutionMode, ...] = ("automatic", "manual", "auto")

DEFAULT_MAX_PARALLEL_OPS = 10
"""Pairs per group of an automatic CR schedule when ``max_parallel_ops`` is unset."""
