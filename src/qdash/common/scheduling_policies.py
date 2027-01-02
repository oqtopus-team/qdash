"""The built-in scheduling policies, and the one each execution mode of a step runs on.

One scheduler runs every scheduled step; the policy only decides what it is offered first. The
worker, the API preview and the plugin diagnostics all read the names here, and
``qdash.workflow.planning.registry`` builds the policies.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from qdash.calibration.steps import HARDWARE_BATCH_MODES

if TYPE_CHECKING:
    from collections.abc import Mapping

WAVEFRONT: Final = "wavefront"
SERIAL: Final = "serial"
MUX_FIRST: Final = "mux_first"
ROUND: Final = "round"

BUILTIN_SCHEDULING_POLICIES: Final = (WAVEFRONT, SERIAL, MUX_FIRST, ROUND)
"""Every built-in policy, the default first. No plugin may claim one of these names."""

DEFAULT_SCHEDULING_POLICY: Final = WAVEFRONT

_MODE_POLICIES: Final[Mapping[str, str]] = MappingProxyType(
    {
        "sequential": SERIAL,
        "parallel_by_mux": MUX_FIRST,
        "parallel_by_round": ROUND,
    }
)


def scheduling_policy_name(execution_mode: str | None, policy: str | None = None) -> str | None:
    """The scheduling policy of a step: the one it names, else its execution mode's.

    ``None`` for a mode that batches the hardware itself. A mode that only fixes rounds
    (``manual``) or leaves the order to the scheduler (``auto``, ``automatic``) runs on
    :data:`DEFAULT_SCHEDULING_POLICY`.
    """
    if execution_mode in HARDWARE_BATCH_MODES:
        return None
    return policy or _MODE_POLICIES.get(execution_mode or "", DEFAULT_SCHEDULING_POLICY)
