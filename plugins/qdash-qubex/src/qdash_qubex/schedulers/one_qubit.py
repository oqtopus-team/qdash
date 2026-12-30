"""In which order the qubits of a Qubex one-qubit step are preferred, MUX slot by MUX slot.

Both planners follow QDash's V1 one-qubit ordering strategies: a round holds one qubit of
every MUX, by its local slot (``DefaultOrderingStrategy``) or by a checkerboard of slots
that keeps neighbouring qubits of adjacent MUXes apart (``CheckerboardOrderingStrategy``).
A round is a preference (``priorities``) and a batching hint (``batch_hints``); it becomes a
barrier only with the step option ``strict_rounds``. A qubit on no MUX ranks last and runs
alone. Which qubits may share a hardware call stays with QDash's scheduler.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from qdash.plugin_sdk import ExcludedTarget, TargetPlan, TargetPlanRequest
from qdash_qubex.schedulers._common import candidate_qubits, flag, is_qubit, local_slots

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ["QubexCheckerboardTargetPlanner", "QubexLocalSlotTargetPlanner"]


class QubexLocalSlotTargetPlanner:
    """Prefers slot 0 of every MUX, then slot 1, and so on: the rounds of simultaneous
    spectroscopy. Qubits of one slot share the batch hint ``slot-<n>``.

    Options of the step: ``local_slots`` (a qubit's slot, where the numeric order within
    its MUX is not it) and ``strict_rounds``.
    """

    name: str = "qubex-local-slot"
    supported_kinds: frozenset[str] = frozenset({"one_qubit", "bringup"})

    def plan(self, request: TargetPlanRequest) -> TargetPlan:
        """Rank ``request``'s qubits by their local slot.

        Raises:
            TypeError: An option is of the wrong type.
        """
        slots = local_slots(request)
        return _slot_plan(self.name, request, lambda qid: slots[qid], "slot")


class QubexCheckerboardTargetPlanner:
    """Prefers qubits in the V1 checkerboard order: an even MUX runs its slots 0, 1, 2, 3
    and an odd MUX its slots 2, 3, 0, 1, so one round never holds neighbours of adjacent
    MUXes. Qubits of one round share the batch hint ``checkerboard-<n>``.

    Options of the step: ``local_slots`` and ``strict_rounds``, as for
    :class:`QubexLocalSlotTargetPlanner`.
    """

    name: str = "qubex-checkerboard"
    supported_kinds: frozenset[str] = frozenset({"one_qubit"})
    EVEN_MUX_ORDER: ClassVar[tuple[int, ...]] = (0, 1, 2, 3)
    ODD_MUX_ORDER: ClassVar[tuple[int, ...]] = (2, 3, 0, 1)

    def plan(self, request: TargetPlanRequest) -> TargetPlan:
        """Rank ``request``'s qubits by their checkerboard round.

        Raises:
            TypeError: An option is of the wrong type.
        """
        slots = local_slots(request)

        def round_of(qid: str) -> int:
            mux, slot = request.qid_to_mux[qid], slots[qid]
            order = self.EVEN_MUX_ORDER if mux % 2 == 0 else self.ODD_MUX_ORDER
            # A slot beyond a 2x2 MUX keeps its own number, after the four rounds.
            return order.index(slot) if slot in order else slot

        return _slot_plan(self.name, request, round_of, "checkerboard")


def _slot_plan(
    planner: str, request: TargetPlanRequest, round_of: Callable[[str], int], hint: str
) -> TargetPlan:
    """The plan whose rounds ``round_of`` gives each MUX qubit: earlier rounds rank higher
    and share a batch hint; every qubit on no MUX follows, alone."""
    selected: list[str] = []
    excluded: list[ExcludedTarget] = []
    for qid in candidate_qubits(request):
        if not is_qubit(qid):
            excluded.append(ExcludedTarget(qid, "not a qubit ID, such as '0'"))
        elif request.candidate_qids and qid not in request.candidate_qids:
            excluded.append(ExcludedTarget(qid, "not a candidate qubit"))
        else:
            selected.append(qid)

    mux_qubits = [qid for qid in selected if qid in request.qid_to_mux]
    standalone = [qid for qid in selected if qid not in request.qid_to_mux]
    rounds: dict[int, list[str]] = {}
    for qid in sorted(mux_qubits, key=lambda q: (round_of(q), request.qid_to_mux[q])):
        rounds.setdefault(round_of(qid), []).append(qid)
    ordered = sorted(rounds)
    groups = [tuple(rounds[number]) for number in ordered] + [(qid,) for qid in standalone]
    priorities = {
        qid: len(ordered) - rank for rank, number in enumerate(ordered) for qid in rounds[number]
    } | dict.fromkeys(standalone, 0)
    hints = {qid: f"{hint}-{number}" for number in ordered for qid in rounds[number]}
    strict = flag(request.options, "strict_rounds")
    return TargetPlan(
        selected_targets=tuple(qid for group in groups for qid in group),
        excluded=tuple(excluded),
        priorities=priorities,
        ordering_groups=tuple(groups) if strict and groups else None,
        batch_hints=hints,
        metadata={
            "planner_name": planner,
            "rounds": len(ordered),
            "standalone_qids": tuple(standalone),
            "strict_rounds": strict,
        },
    )
