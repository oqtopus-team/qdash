"""The qubits or couplings a calibration starts from.

Each class serializes to the calibration spec's ``targets`` object. The SDK sends that object;
the worker builds its runtime target from the same object, so a target means the same thing
on both sides.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = [
    "CalibrationTargets",
    "CouplingTargets",
    "MuxTargets",
    "QubitTargets",
    "resolve_targets",
    "targets_from_rounds",
]


def ordered(value: Any, what: str) -> Any:
    """``value`` where order is meaning: a list or tuple as it is, any other ordered iterable
    (``zip``, a generator, ``dict.values()``) as the list it yields, read once, so every
    item in it is checked. A string is left to the caller's own checks.

    Raises:
        TypeError: ``value`` is a set (a ``set``, ``frozenset`` or dict view), whose order,
            and so a pair's direction or a round's order, would follow the hash seed; or a
            mapping, whose keys would be read as the items.
    """
    if isinstance(value, AbstractSet | Mapping):
        raise TypeError(f"{what} must be an ordered list, not a {type(value).__name__}")
    if isinstance(value, Iterable) and not isinstance(value, Sequence | str | bytes):
        return list(value)
    return value


def ordered_rounds(value: Any, *, pairs: bool) -> Any:
    """``value``, a list of rounds (of qubit IDs, or of pairs), with every iterator in it
    read once into a list.

    Raises:
        TypeError: The rounds, a round, or a pair is a set, or a pair is a string (which
            would split into its characters).
    """
    rounds = ordered(value, "rounds")
    if not _sequence(rounds):
        return rounds
    kept: list[Any] = []
    for round_ in rounds:
        items = ordered(round_, "each round")
        if pairs and _sequence(items):
            items = [_ordered_pair(pair) for pair in items]
        kept.append(items)
    return kept


def _ordered_pair(pair: Any) -> Any:
    if isinstance(pair, str | bytes):
        raise TypeError(f"each (control, target) pair must be two qubit IDs, not {pair!r}")
    return ordered(pair, "each (control, target) pair")


def _list(owner: str, name: str, value: Any) -> list[Any]:
    if isinstance(value, str) or not isinstance(value, Iterable):
        raise TypeError(f"{owner} {name} must be a list, got {value!r}")
    return list(value)


class CalibrationTargets(BaseModel):
    """Base of the target selections; serialize one with :meth:`to_spec`."""

    model_config = ConfigDict(extra="forbid")

    def to_spec(self) -> dict[str, Any]:
        """The targets as the calibration spec's ``targets`` JSON object."""
        return self.model_dump(mode="json", exclude_defaults=True)


class QubitTargets(CalibrationTargets):
    """Explicit target qubits by the IDs QDash lists, e.g. ``QubitTargets(["0", "1"])``.

    Serializes to ``{"qids": [...]}``.
    """

    qids: list[str] = Field(min_length=1)

    def __init__(self, qids: Iterable[str] | None = None, /, **data: Any) -> None:
        if qids is not None:
            data["qids"] = _list("QubitTargets", "qids", qids)
        elif "qids" in data:
            data["qids"] = _list("QubitTargets", "qids", data["qids"])
        super().__init__(**data)

    @model_validator(mode="after")
    def _unique(self) -> QubitTargets:
        if len(set(self.qids)) != len(self.qids):
            raise ValueError("qids contains duplicates")
        return self


class MuxTargets(CalibrationTargets):
    """Every qubit of the given MUXes, e.g. ``MuxTargets([0, 1], exclude_qids=["5"])``.

    Serializes to ``{"mux_ids": [...], "exclude_qids": [...]}``; the MUXes resolve to qubits
    from the chip topology when the run starts.
    """

    mux_ids: list[int] = Field(min_length=1)
    exclude_qids: list[str] = Field(default_factory=list)

    def __init__(
        self,
        mux_ids: Iterable[int] | None = None,
        exclude_qids: Iterable[str] | None = None,
        /,
        **data: Any,
    ) -> None:
        if mux_ids is not None:
            data["mux_ids"] = mux_ids
        if exclude_qids is not None:
            data["exclude_qids"] = exclude_qids
        for name in ("mux_ids", "exclude_qids"):
            if name in data:
                data[name] = _list("MuxTargets", name, data[name])
        super().__init__(**data)

    @model_validator(mode="after")
    def _unique(self) -> MuxTargets:
        if len(set(self.mux_ids)) != len(self.mux_ids):
            raise ValueError("mux_ids contains duplicates")
        return self


class CouplingTargets(CalibrationTargets):
    """Directed coupling pairs, e.g. ``CouplingTargets([("0", "1"), ("4", "5")])``.

    Each pair is ``(control, target)`` and keeps its direction. Serializes to
    ``{"pairs": [[control, target], ...]}``.
    """

    pairs: list[tuple[str, str]] = Field(min_length=1)

    def __init__(self, pairs: Iterable[Iterable[str]] | None = None, /, **data: Any) -> None:
        if pairs is not None:
            data["pairs"] = pairs
        if "pairs" in data:
            # Every pair read once, in order: an iterator would be empty a second time.
            given = ordered(data["pairs"], "CouplingTargets pairs")
            data["pairs"] = [
                tuple(_list("CouplingTargets", "pair", ordered(pair, "each CouplingTargets pair")))
                for pair in _list("CouplingTargets", "pairs", given)
            ]
        super().__init__(**data)

    @model_validator(mode="after")
    def _distinct(self) -> CouplingTargets:
        for control, target in self.pairs:
            if control == target:
                raise ValueError(f"pair ({control!r}, {target!r}) couples a qubit with itself")
        if len(set(self.pairs)) != len(self.pairs):
            raise ValueError("pairs contains duplicates")
        return self


def resolve_targets(
    mux_ids: Iterable[int] | None = None,
    qids: Iterable[str] | None = None,
    exclude_qids: Iterable[str] | None = None,
    *,
    default: CalibrationTargets | None = None,
) -> CalibrationTargets:
    """The targets a flow's parameters select: ``mux_ids`` or ``qids``, else ``default``.

    ``exclude_qids`` leaves those qubits out of whichever selection results: a MUX selection
    excludes them, explicit qubits drop them, and couplings drop every pair on one of them.

    Raises:
        ValueError: Both ``mux_ids`` and ``qids`` are given, neither nor a ``default`` is,
            or excluding leaves no qubit or pair.
        TypeError: ``exclude_qids`` is not a list of qubit IDs (strings).
    """
    if mux_ids is not None and qids is not None:
        raise ValueError("give mux_ids or qids, not both")
    excluded = (
        [] if exclude_qids is None else _list("resolve_targets", "exclude_qids", exclude_qids)
    )
    wrong = [qid for qid in excluded if not isinstance(qid, str)]
    if wrong:
        raise TypeError(f"resolve_targets exclude_qids must be qubit IDs (strings), got {wrong!r}")
    if mux_ids is not None:
        return MuxTargets(mux_ids, excluded)
    if qids is not None:
        return _without(QubitTargets(qids), excluded)
    if default is None:
        raise ValueError("give mux_ids or qids, or a default selection")
    return _without(default, excluded)


def _without(targets: CalibrationTargets, excluded: list[str]) -> CalibrationTargets:
    if not excluded:
        return targets
    if isinstance(targets, MuxTargets):
        return MuxTargets(targets.mux_ids, [*targets.exclude_qids, *excluded])
    if isinstance(targets, QubitTargets):
        kept = [qid for qid in targets.qids if qid not in excluded]
        if not kept:
            raise ValueError(f"excluding {excluded} leaves no qubit of {targets.qids}")
        return QubitTargets(kept)
    if isinstance(targets, CouplingTargets):
        pairs = [pair for pair in targets.pairs if not set(pair) & set(excluded)]
        if not pairs:
            raise ValueError(f"excluding {excluded} leaves no pair of {targets.pairs}")
        return CouplingTargets(pairs)
    raise TypeError(f"cannot exclude qubits from {type(targets).__name__}")


def targets_from_rounds(step: Any) -> CalibrationTargets:
    """The targets a step's ``rounds`` name, in their order: the qubits of a ``OneQubit``
    step, or the directed pairs of a ``TwoQubit`` step. ``step`` is a step definition or
    its spec mapping.

    Raises:
        ValueError: The step lists no rounds.
        TypeError: Its rounds are not a list of rounds of qubit IDs, or for a ``TwoQubit``
            step of ``(control, target)`` pairs of qubit IDs.
    """
    if hasattr(step, "to_spec"):
        data = step.to_spec()
    elif isinstance(step, Mapping):
        data = dict(step)
    else:
        data = {}
    rounds = data.get("rounds")
    if not rounds:
        kind = data.get("type", type(step).__name__)
        raise ValueError(
            f"targets are omitted, so the first step must list rounds to take them from; "
            f"the first step ({kind}) lists none"
        )
    pairs = data.get("type") == "TwoQubit"
    named = [target for round_ in _rounds(rounds) for target in _round(round_, pairs=pairs)]
    if pairs:
        return CouplingTargets(list(dict.fromkeys(tuple(pair) for pair in named)))
    return QubitTargets(list(dict.fromkeys(named)))


def _sequence(value: Any) -> bool:
    """Whether ``value`` is an ordered list of items: never a string read as its
    characters, nor a set, whose order (a pair's direction) would follow the hash seed."""
    return isinstance(value, Sequence) and not isinstance(value, str | bytes)


def _rounds(rounds: Any) -> list[Any]:
    if not _sequence(rounds):
        raise TypeError(f"rounds must be a list of rounds, got {rounds!r}")
    return list(rounds)


def _round(round_: Any, *, pairs: bool) -> list[Any]:
    """The targets of one round: qubit IDs, or ``(control, target)`` pairs of them."""
    if not _sequence(round_):
        raise TypeError(f"each round must be a list, got {round_!r}")
    targets = list(round_)
    for target in targets:
        if pairs:
            if not _sequence(target) or len(pair := list(target)) != 2:
                raise TypeError(f"each pair must be (control, target), got {target!r}")
            if not all(isinstance(qid, str) for qid in pair):
                raise TypeError(f"each pair must name qubit IDs (strings), got {target!r}")
        elif not isinstance(target, str):
            raise TypeError(f"each round must list qubit IDs (strings), got {target!r}")
    return targets
