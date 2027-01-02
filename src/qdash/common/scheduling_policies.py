"""The built-in scheduling policies, and the one each step runs on.

One scheduler runs every scheduled step; the policy only decides what it is offered first. The
worker, the API preview and the plugin diagnostics all read the names here, and
``qdash.workflow.planning.registry`` builds the policies.

``wavefront``
    The default. Each target goes on as soon as its data and the hardware it needs are free, and
    compatible calls that are ready together share a hardware call.
``serial``
    One call at a time, in plan order.
``mux_first``
    Independent MUXes run at once; when workers are short, the MUXes already started finish
    before new ones start.
``round``
    Every target finishes a call before any starts the next one, and compatible calls of one such
    wave share a hardware call.

A policy means the same whatever the step's execution mode. To finish every call of one group of
targets before the next group starts, fix the groups instead: list ``rounds``, or name a target
planner whose plan orders them (``qubex-local-slot`` with ``strict_rounds``).
"""

from __future__ import annotations

from typing import Final

from qdash.calibration.steps import HARDWARE_BATCH_MODES

WAVEFRONT: Final = "wavefront"
SERIAL: Final = "serial"
MUX_FIRST: Final = "mux_first"
ROUND: Final = "round"

BUILTIN_SCHEDULING_POLICIES: Final = (WAVEFRONT, SERIAL, MUX_FIRST, ROUND)
"""Every built-in policy, the default first. No plugin may claim one of these names."""

DEFAULT_SCHEDULING_POLICY: Final = WAVEFRONT


def scheduling_policy_name(execution_mode: str | None, policy: str | None) -> str | None:
    """The scheduling policy of a step: the one it names, else :data:`DEFAULT_SCHEDULING_POLICY`.
    ``None`` for a mode that batches the hardware itself."""
    if execution_mode in HARDWARE_BATCH_MODES:
        return None
    return policy or DEFAULT_SCHEDULING_POLICY
