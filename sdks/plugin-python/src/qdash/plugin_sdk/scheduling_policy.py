"""The contract of a scheduling policy: which ready work to start next, and what to batch.

Three extension points decide how a calibration step runs, each on its own question:

* :class:`~qdash.plugin_sdk.BackendCapability` (such as ``BatchCapability``): what the
  hardware can do.
* :class:`~qdash.plugin_sdk.TargetPlanner`: which qubits or couplings a step runs, chosen
  before it starts.
* :class:`SchedulingPolicy`: in what order the planned work starts, chosen again each time
  hardware is free.

A policy only proposes. QDash's scheduler checks every proposal against dependencies, hardware
claims, batch bounds, input validity and crosstalk, and starts only what passes, so a policy can
make a run slow but never unsafe. It sees plain read-only values, a copy made for each decision, so
it needs nothing beyond this module, and a unit test calls it with :class:`SchedulingOp` instances::

    class WidestFirst:
        name = "widest-first"

        def select(self, ready, context):
            return sorted(ready, key=lambda op: -len(op.sites))

These guarantees hold for what a policy proposes, not for what its code does. A policy is plugin
code: it runs in the QDash process with that process's permissions and is not sandboxed, so install
only plugins you trust.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, TypeAlias

if TYPE_CHECKING:
    from collections.abc import Iterable

__all__ = [
    "SchedulingContext",
    "SchedulingOp",
    "SchedulingPolicy",
    "SchedulingProposal",
]


@dataclass(frozen=True, slots=True)
class SchedulingOp:
    """One task call on one target that waits for nothing but hardware.

    Only ``op_id`` is required, so a test builds the few fields its policy reads.

    Attributes:
        op_id: Unique ID of the op in the plan.
        step_id: The workflow step it belongs to.
        call_id: The task call of the step.
        task: The task's name.
        target: The qubit (``"0"``) or coupling (``"0-1"``) it calibrates.
        sites: Every target it measures itself; ``target`` is the first.
        mode: The backend session mode it needs.
        priority: The target planner's rank of its target; higher is more urgent.
        fusable: Whether it may share a hardware call with another op at all.
        batch_hint: Ops with different hints are meant for different hardware calls.
        measured_by: The op whose call measures this one's target too. QDash offers a policy
            only ops that start a call of their own, for which it is ``None``.
        max_batch_size: The most ops one hardware call holding it may have; ``None`` leaves
            that to ``SchedulingContext.max_batch_size``.
        group_key: Ops with the same key may share one hardware call: same step, task call, mode
            and parameters. QDash never measures ops with different keys together, whatever a
            policy proposes; ``batch_hint`` is only a preference among those with one key. An op
            that is not fusable has a key of its own.
        mux: The readout MUX of its target, such as ``"mux:0"``; ``None`` for a target in no
            MUX or spanning several.
    """

    op_id: str
    step_id: str = ""
    call_id: str = ""
    task: str = ""
    target: str = ""
    sites: tuple[str, ...] = ()
    mode: str = "default"
    priority: int = 0
    fusable: bool = False
    batch_hint: str | None = None
    measured_by: str | None = None
    max_batch_size: int | None = None
    group_key: str = ""
    mux: str | None = None


class SchedulingContext(Protocol):
    """What a policy may read about the run for one decision; nothing here changes it.

    It is the state when the decision began: what QDash starts of a policy's proposals while it
    still makes more does not show here.
    """

    @property
    def now(self) -> float:
        """Seconds since the run's clock started."""
        ...

    @property
    def in_flight(self) -> int:
        """How many ops are running."""
        ...

    @property
    def max_batches(self) -> int | None:
        """How many proposals QDash can start now (free workers); ``None`` is no limit."""
        ...

    @property
    def max_batch_size(self) -> int:
        """The most ops the backend measures in one hardware call."""
        ...

    @property
    def running_modes(self) -> frozenset[str]:
        """The session modes of what is running."""
        ...

    @property
    def last_mode(self) -> str | None:
        """The session mode of what started last; ``None`` before anything did."""
        ...

    def may_start(self, op_id: str) -> bool:
        """Whether ``op_id`` could start now, alone. If not, no hardware call of this decision
        can hold it."""
        ...

    def can_admit(self, op_ids: Sequence[str]) -> bool:
        """Whether ``op_ids`` could start now, together in one hardware call, by batch bounds and
        hardware claims. QDash also checks several ops for crosstalk with each other, and for
        inputs that stay valid until their call ends, when it starts them."""
        ...


SchedulingProposal: TypeAlias = SchedulingOp | str | Sequence[SchedulingOp | str]
"""One hardware call to start: an op or its ID alone, or several to measure together. What does
not fit one call starts as further calls."""


class SchedulingPolicy(Protocol):
    """Proposes what to start next among the ops that are ready.

    Register one with a :class:`~qdash.plugin_sdk.SchedulingPolicySpec`; a workflow step names it
    in ``scheduling_policy``. A new instance serves each run of consecutive steps that use it when
    the spec's target is a class or factory.
    """

    @property
    def name(self) -> str:
        """The policy's name, such as ``"my-lab-order"``."""
        ...

    def select(
        self, ready: tuple[SchedulingOp, ...], context: SchedulingContext
    ) -> Iterable[SchedulingProposal]:
        """Hardware calls to start now, the most urgent first.

        ``ready`` is in plan order. QDash takes proposals one at a time until no worker is
        free, so a generator does no work it need not, and skips one that cannot start now.
        Leaving an op out holds it back until the next decision, which follows the end of a
        running call. When nothing runs, at least one op that can start must be proposed: the
        run fails otherwise, as it could never go on.
        """
        ...
