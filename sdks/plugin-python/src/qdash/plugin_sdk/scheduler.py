"""The contract between QDash and a plugin that plans parallel calibration rounds.

A scheduler plugin receives the targets of one step and returns a :class:`SchedulePlan`:
rounds that run one after another, each holding targets that may run at the same time.
QDash builds the request from the chip topology and the backend's :class:`WiringIR`, so
one plugin serves every backend that can describe its wiring.

A plugin registers through a ``SchedulerSpec`` of its ``PluginSpec``, whose target
names a plugin instance, a class that builds one without arguments, or such a factory. A backend may also return one
from ``BaseBackend.default_one_qubit_scheduler_plugin`` or
``BaseBackend.default_two_qubit_scheduler_plugin``.

:class:`ResourceConflictOneQubitScheduler` and :class:`ResourceConflictTwoQubitScheduler`
are the generic plugins QDash falls back to; a plugin may wrap or subclass them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from qdash.plugin_sdk.wiring import WiringIR

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

__all__ = [
    "OneQubitScheduleInput",
    "OneQubitSchedulerPlugin",
    "ResourceConflictOneQubitScheduler",
    "ResourceConflictTwoQubitScheduler",
    "SchedulePlan",
    "TwoQubitScheduleInput",
    "TwoQubitSchedulerPlugin",
]


@dataclass(frozen=True)
class OneQubitScheduleInput:
    """The qubits of a 1-qubit step and what is known about their hardware.

    Attributes:
        chip_id: The chip the step runs on.
        qids: Qubits to schedule, in the caller's order.
        wiring: The backend's wiring, or ``None`` when it describes none.
        qid_to_mux: MUX of each qubit that belongs to one.
        standalone_qids: Qubits outside every MUX that must run alone.
        metadata: Free-form hints for a plugin, such as a strategy name.
    """

    chip_id: str
    qids: tuple[str, ...]
    wiring: WiringIR | None = None
    qid_to_mux: Mapping[str, int] = field(default_factory=dict)
    standalone_qids: frozenset[str] = field(default_factory=frozenset)
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TwoQubitScheduleInput:
    """The couplings of a 2-qubit step and what is known about their hardware.

    Attributes:
        chip_id: The chip the step runs on.
        pairs: Couplings to schedule as ``"<control>-<target>"`` IDs, in the caller's order.
        wiring: The backend's wiring, or ``None`` when it describes none.
        qid_to_mux: MUX of each qubit that belongs to one.
        standalone_qids: Qubits outside every MUX; a pair touching one runs alone.
        metadata: Free-form hints for a plugin, such as a strategy name.
    """

    chip_id: str
    pairs: tuple[str, ...]
    wiring: WiringIR | None = None
    qid_to_mux: Mapping[str, int] = field(default_factory=dict)
    standalone_qids: frozenset[str] = field(default_factory=frozenset)
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SchedulePlan:
    """Rounds that run in order; the targets of one round run in parallel.

    Attributes:
        rounds: Qubit IDs for a 1-qubit plan, coupling IDs for a 2-qubit plan.
        metadata: Free-form details about how the plan was built.
    """

    rounds: tuple[tuple[str, ...], ...]
    metadata: Mapping[str, Any] = field(default_factory=dict)


@runtime_checkable
class OneQubitSchedulerPlugin(Protocol):
    """Plans the rounds of a 1-qubit step."""

    name: str

    def plan(self, request: OneQubitScheduleInput) -> SchedulePlan:
        """Return rounds that hold every qubit of ``request.qids`` exactly once."""
        ...


@runtime_checkable
class TwoQubitSchedulerPlugin(Protocol):
    """Plans the rounds of a 2-qubit step."""

    name: str

    def plan(self, request: TwoQubitScheduleInput) -> SchedulePlan:
        """Return rounds that hold every coupling of ``request.pairs`` exactly once."""
        ...


# Prefix of the claim that models "one qubit per MUX at a time"; it keeps the claim apart
# from any resource name a backend chooses.
_MUX_CLAIM = "qdash.scheduler/mux:"
# Prefix of the claim that keeps two couplings on the same qubit apart.
_QUBIT_CLAIM = "qdash.scheduler/qubit:"


def _color(nodes: list[str], adjacency: Mapping[str, set[str]]) -> list[tuple[str, ...]]:
    """Color classes of a DSatur coloring, as rounds ordered by their first target.

    Ties are broken by degree and then by position in ``nodes``, so the same request
    always yields the same rounds.
    """
    position = {node: index for index, node in enumerate(nodes)}
    colors: dict[str, int] = {}
    neighbor_colors: dict[str, set[int]] = {node: set() for node in nodes}
    while len(colors) < len(nodes):
        node = min(
            (n for n in nodes if n not in colors),
            key=lambda n: (-len(neighbor_colors[n]), -len(adjacency[n]), position[n]),
        )
        color = next(c for c in range(len(nodes)) if c not in neighbor_colors[node])
        colors[node] = color
        for neighbor in adjacency[node]:
            neighbor_colors[neighbor].add(color)
    # Insertion order puts each round where its first target sits in ``nodes``.
    rounds: dict[int, list[str]] = {}
    for node in nodes:
        rounds.setdefault(colors[node], []).append(node)
    return [tuple(round_) for round_ in rounds.values()]


def _qubit_claims(
    qid: str, qid_to_mux: Mapping[str, int], wiring: WiringIR | None
) -> frozenset[str]:
    mux_id = qid_to_mux.get(qid)
    claims = wiring.resources_for_qubit(qid, mux_id) if wiring is not None else frozenset[str]()
    return claims if mux_id is None else claims | {f"{_MUX_CLAIM}{mux_id}"}


def _conflict_rounds(claims: Mapping[str, Iterable[str]]) -> list[tuple[str, ...]]:
    """Rounds in which no two targets share a claim."""
    nodes = list(claims)
    return _color(nodes, WiringIR(qubit_resources=claims).qubit_conflict_map(nodes))


def _pair_qubits(pair: str) -> tuple[str, str]:
    """The two qubit IDs of a ``"<control>-<target>"`` coupling ID.

    Raises:
        ValueError: ``pair`` does not name two qubits.
    """
    control, separator, target = pair.partition("-")
    if not separator or not control or not target or "-" in target:
        msg = f"Coupling ID {pair!r} is not of the form '<control>-<target>'"
        raise ValueError(msg)
    return control, target


class ResourceConflictOneQubitScheduler:
    """Runs qubits together unless they share a MUX or a wiring resource.

    Qubits on the same MUX always run in different rounds. With a :class:`WiringIR`,
    qubits whose effective resources overlap do too, which covers MUXes that share a
    module. A qubit outside ``qid_to_mux`` is limited only by its wiring resources.
    Each standalone qubit runs alone, after every other round.
    """

    name: str = "resource-conflict-1q"

    def plan(self, request: OneQubitScheduleInput) -> SchedulePlan:
        """Color the conflict graph of ``request.qids`` into rounds."""
        qids = list(dict.fromkeys(request.qids))
        standalone = tuple(qid for qid in qids if qid in request.standalone_qids)
        claims = {
            qid: _qubit_claims(qid, request.qid_to_mux, request.wiring)
            for qid in qids
            if qid not in request.standalone_qids
        }
        rounds = [*_conflict_rounds(claims), *((qid,) for qid in standalone)]
        return SchedulePlan(
            rounds=tuple(rounds),
            metadata={"scheduler": self.name, "standalone_qids": standalone},
        )


class ResourceConflictTwoQubitScheduler:
    """Runs couplings together unless they share a qubit, a MUX or a wiring resource.

    Each coupling claims both of its qubits, their MUXes and, with a :class:`WiringIR`,
    their effective resources; couplings with a common claim run in different rounds.
    A coupling that touches a standalone qubit runs alone, after every other round.
    """

    name: str = "resource-conflict-2q"

    def plan(self, request: TwoQubitScheduleInput) -> SchedulePlan:
        """Color the conflict graph of ``request.pairs`` into rounds.

        Raises:
            ValueError: A coupling ID does not name two qubits.
        """
        pairs = list(dict.fromkeys(request.pairs))
        qubits = {pair: _pair_qubits(pair) for pair in pairs}
        isolated = tuple(
            pair for pair in pairs if not request.standalone_qids.isdisjoint(qubits[pair])
        )
        claims = {
            pair: frozenset().union(
                *(
                    _qubit_claims(qid, request.qid_to_mux, request.wiring)
                    | {f"{_QUBIT_CLAIM}{qid}"}
                    for qid in qubits[pair]
                )
            )
            for pair in pairs
            if pair not in isolated
        }
        rounds = [*_conflict_rounds(claims), *((pair,) for pair in isolated)]
        return SchedulePlan(
            rounds=tuple(rounds),
            metadata={"scheduler": self.name, "standalone_pairs": isolated},
        )
