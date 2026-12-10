"""A hardware-neutral model of the resources each qubit and MUX claims.

Every backend keeps its wiring in its own format: Qubex reads a QuEL-1 ``wiring.yaml``,
Qibolab describes channels on a ``Platform``. A backend converts that native wiring into a
:class:`WiringIR` in memory, so a scheduler can tell which qubits may run at the same time
without knowing the backend.

A resource is an opaque string such as ``"ctrl:ch0"`` or ``"module:read_out:R21B"``. Two
claims conflict when they name the same resource; the string carries no other meaning, so
a backend picks whatever namespace keeps its claims distinct.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, TypeVar

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

_K = TypeVar("_K")


_EMPTY: frozenset[str] = frozenset()


def _freeze(mapping: Mapping[_K, Iterable[str]] | None) -> Mapping[_K, frozenset[str]]:
    items = mapping.items() if mapping is not None else ()
    return MappingProxyType({key: frozenset(values) for key, values in items})


def _conflicts(claims: Mapping[_K, frozenset[str]]) -> dict[_K, set[_K]]:
    """Pairs of keys whose claims share a resource, through an index of claimants."""
    claimants: dict[str, list[_K]] = {}
    for key, resources in claims.items():
        for resource in resources:
            claimants.setdefault(resource, []).append(key)
    conflicts: dict[_K, set[_K]] = {}
    for keys in claimants.values():
        for left, right in itertools.combinations(keys, 2):
            conflicts.setdefault(left, set()).add(right)
            conflicts.setdefault(right, set()).add(left)
    return conflicts


@dataclass(frozen=True, init=False)
class WiringIR:
    """Hardware resources claimed per qubit and per MUX, independent of any wiring format.

    The constructor accepts any iterable of resource IDs per key and copies each mapping
    into a read-only one whose values are frozensets, so a plan built from an instance
    cannot be changed through the caller's dictionaries.

    Attributes:
        qubit_resources: Resources a qubit claims on its own, such as its drive channel.
        mux_resources: Resources every qubit of a MUX claims, such as a shared readout
            module. A qubit's effective claim adds its MUX's resources.
        mux_tags: Backend-specific labels per MUX, such as the QuEL-1 box types ``{"A"}``.
            Tags group MUXes for a scheduler; they never cause a conflict.
        qubit_tags: Backend-specific labels per qubit, such as its controller name.
        metadata: Free-form details about the source, such as its format.
    """

    qubit_resources: Mapping[str, frozenset[str]]
    mux_resources: Mapping[int, frozenset[str]]
    mux_tags: Mapping[int, frozenset[str]]
    qubit_tags: Mapping[str, frozenset[str]]
    metadata: Mapping[str, Any]

    def __init__(
        self,
        qubit_resources: Mapping[str, Iterable[str]] | None = None,
        mux_resources: Mapping[int, Iterable[str]] | None = None,
        mux_tags: Mapping[int, Iterable[str]] | None = None,
        qubit_tags: Mapping[str, Iterable[str]] | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        object.__setattr__(self, "qubit_resources", _freeze(qubit_resources))
        object.__setattr__(self, "mux_resources", _freeze(mux_resources))
        object.__setattr__(self, "mux_tags", _freeze(mux_tags))
        object.__setattr__(self, "qubit_tags", _freeze(qubit_tags))
        object.__setattr__(self, "metadata", MappingProxyType(dict(metadata or {})))

    def resources_for_qubit(self, qid: str, mux_id: int | None = None) -> frozenset[str]:
        """Resources qubit ``qid`` claims, plus those of MUX ``mux_id`` when given."""
        own = self.qubit_resources.get(qid, _EMPTY)
        if mux_id is None:
            return own
        return own | self.mux_resources.get(mux_id, _EMPTY)

    def mux_conflict_map(self) -> dict[int, set[int]]:
        """MUX ID -> the other MUXes that share a resource with it.

        A MUX that shares nothing has no entry.
        """
        return _conflicts(self.mux_resources)

    def qubit_conflict_map(
        self, qids: Iterable[str], qid_to_mux: Mapping[str, int] | None = None
    ) -> dict[str, set[str]]:
        """Qubit ID -> the other qubits of ``qids`` whose effective resources overlap it.

        Every qubit of ``qids`` has an entry, empty when it conflicts with none.
        ``qid_to_mux`` adds each qubit's MUX resources to its own; a qubit missing from it
        claims only its own resources.
        """
        mux_of = qid_to_mux or {}
        ordered = list(dict.fromkeys(qids))
        claims = {qid: self.resources_for_qubit(qid, mux_of.get(qid)) for qid in ordered}
        found = _conflicts(claims)
        return {qid: found.get(qid, set()) for qid in ordered}

    def qubits_conflict(
        self, qid_a: str, qid_b: str, qid_to_mux: Mapping[str, int] | None = None
    ) -> bool:
        """Whether two distinct qubits claim a common resource."""
        if qid_a == qid_b:
            return False
        mux_of = qid_to_mux or {}
        resources_a = self.resources_for_qubit(qid_a, mux_of.get(qid_a))
        return not resources_a.isdisjoint(self.resources_for_qubit(qid_b, mux_of.get(qid_b)))
