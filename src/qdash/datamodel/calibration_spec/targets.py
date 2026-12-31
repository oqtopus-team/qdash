"""Which qubits or couplings a calibration spec starts from."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

QubitIdPair = Annotated[list[str], Field(min_length=2, max_length=2)]


def _ordered(value: Any, what: str) -> Any:
    """``value`` where order is meaning: a list or tuple as it is, any other ordered iterable
    (``zip``, a generator, ``dict.values()``) as the list it yields, read once, so every item
    in it is checked. A string or a mapping is left to the field's own validation.

    Raises:
        ValueError: ``value`` is a set (a ``set``, ``frozenset`` or dict view): Pydantic would
            turn it into a list in hash order, so a pair's direction or a round's order
            would follow the hash seed. Pydantic reports a ValueError as the field's.
    """
    is_set = isinstance(value, AbstractSet)
    if is_set:
        msg = f"{what} must be an ordered list, not a {type(value).__name__}"
        raise ValueError(msg)
    if isinstance(value, Iterable) and not isinstance(value, Sequence | str | bytes | Mapping):
        return list(value)
    return value


def _items(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, str | bytes)


def ordered_pairs(value: Any) -> Any:
    """``value``, a list of ``[control, target]`` pairs, with every iterator in it read once
    into a list.

    Raises:
        ValueError: The pairs, or a pair, is a set.
    """
    pairs = _ordered(value, "pairs")
    if not _items(pairs):
        return pairs
    return [_ordered(pair, "each [control, target] pair") for pair in pairs]


def ordered_rounds(value: Any, *, pairs: bool) -> Any:
    """``value``, a list of rounds (of qubit IDs, or of pairs), with every iterator in it
    read once into a list.

    Raises:
        ValueError: The rounds, a round, or a pair is a set.
    """
    rounds = _ordered(value, "rounds")
    if not _items(rounds):
        return rounds
    kept: list[Any] = []
    for round_ in rounds:
        items = _ordered(round_, "each round")
        kept.append(ordered_pairs(items) if pairs else items)
    return kept


class CalibrationSpecTargets(BaseModel):
    """Which qubits or couplings the spec starts from.

    Set exactly one of qids, mux_ids and pairs to a nonempty list without duplicates.
    exclude_qids may be nonempty only with mux_ids.
    """

    model_config = ConfigDict(extra="forbid")

    qids: list[str] | None = Field(
        default=None,
        description=(
            'Qubit ids as QDash lists them, e.g. ["0", "1"]. Set exactly one of qids, '
            "mux_ids and pairs, as a nonempty list without duplicates."
        ),
    )
    mux_ids: list[int] | None = Field(
        default=None,
        description=(
            "MUX ids; every qubit of each MUX is a target. Set exactly one of qids, "
            "mux_ids and pairs, as a nonempty list without duplicates."
        ),
    )
    # Omitted from dumps when unset so specs without it keep their plan digest.
    pairs: list[QubitIdPair] | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            'Directed coupling pairs [control, target], e.g. [["0", "1"], ["4", "5"]]; '
            "the candidate qubits are their qubits and the candidate couplings the pairs, "
            "in that direction. Set exactly one of qids, mux_ids and pairs."
        ),
    )
    # A plain default, unlike default_factory, appears in the JSON schema, so generated
    # clients treat the field as optional rather than nullable.
    exclude_qids: list[str] = Field(
        default=[],
        description="Qubits to leave out of the MUX targets. Must be empty with qids or pairs.",
    )

    _ordered_pairs = field_validator("pairs", mode="before")(ordered_pairs)

    @model_validator(mode="after")
    def _exactly_one_kind(self) -> CalibrationSpecTargets:
        kinds = [bool(self.qids), bool(self.mux_ids), bool(self.pairs)]
        if kinds.count(True) != 1:
            raise ValueError(
                "targets need exactly one of qids, mux_ids or pairs, and it must not be empty"
            )
        if (self.mux_ids is None or len(self.mux_ids) == 0) and self.exclude_qids:
            raise ValueError("exclude_qids only applies to mux_ids targets")
        if self.qids is not None and len(set(self.qids)) != len(self.qids):
            raise ValueError("qids contains duplicates")
        if self.mux_ids is not None and len(set(self.mux_ids)) != len(self.mux_ids):
            raise ValueError("mux_ids contains duplicates")
        if self.pairs is not None:
            directed = [(control, target) for control, target in self.pairs]
            if len(set(directed)) != len(directed):
                raise ValueError("pairs contains duplicates")
            for control, target in directed:
                if control == target:
                    raise ValueError(f"pair [{control!r}, {target!r}] couples a qubit with itself")
        return self

    @property
    def kind(self) -> Literal["mux_ids", "pairs", "qids"]:
        """The one kind of target in use; the other fields are unset or empty."""
        if bool(self.mux_ids):
            return "mux_ids"
        return "pairs" if bool(self.pairs) else "qids"

    def pair_qids(self) -> list[str]:
        """The qubits of ``pairs``, each once and sorted; empty without pairs."""
        return sorted({qid for pair in self.pairs or [] for qid in pair})

    def directed_pairs(self) -> list[tuple[str, str]]:
        """``pairs`` as ``(control, target)`` tuples, in order; empty without pairs."""
        return [(control, target) for control, target in self.pairs or []]

    def canonical_dict(self) -> dict[str, Any]:
        """The kind of target in use as JSON, without the kinds left unset or empty, so two
        ways to write the same targets compare equal. MUX targets keep ``exclude_qids``."""
        if self.kind == "mux_ids":
            return {"mux_ids": list(self.mux_ids or []), "exclude_qids": list(self.exclude_qids)}
        if self.kind == "pairs":
            return {"pairs": [list(pair) for pair in self.pairs or []]}
        return {"qids": list(self.qids or [])}
