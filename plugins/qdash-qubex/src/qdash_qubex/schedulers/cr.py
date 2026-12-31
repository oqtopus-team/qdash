"""Which cross-resonance couplings a Qubex two-qubit step runs, in which direction.

The selection keeps the rules of QDash's retired CR scheduler: a coupling runs from the lower to the
higher frequency qubit (``direction="reverse"`` or ``inverse=True``: the other way), the
direction coming from the topology's design directions, else from the chip's checkerboard
frequency pattern while no qubit frequency is measured, else from the measured
``qubit_frequency`` values. Intra-MUX couplings are fast and inter-MUX ones slow; fast ones
rank first, and run in a phase of their own only with ``strict_phase_order``. Which couplings
may run together stays with QDash's scheduler, under the device's resource claims.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar, Literal

from qdash.plugin_sdk import ExcludedTarget, TargetPlan, TargetPlanRequest
from qdash_qubex.schedulers._common import (
    as_fraction,
    choice,
    exact,
    flag,
    in_ghz,
    number,
    pair_qubits,
    plain,
    qubit_set,
    stored,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from decimal import Decimal
    from typing import Any

__all__ = ["QubexCRTargetPlanner"]

Direction = Literal["forward", "reverse", "as_listed"]
Orientation = Literal["forward", "reverse"]
DirectionMethod = Literal["explicit", "topology", "design_based", "measured"]

_FREQUENCY = "qubit_frequency"
_NOT_A_COUPLING = "not a coupling of two distinct qubit IDs, such as '0-1'"
_DEFAULT_FIDELITY_KEY = "x90_gate_fidelity"


class QubexCRTargetPlanner:
    """Selects and orients the CR couplings of a two-qubit step.

    Options of the step:
        direction: ``"forward"`` (control below target in frequency), ``"reverse"``, or
            ``"as_listed"``; ``inverse=True`` stands for ``"reverse"``. A step that lists
            its couplings runs them as listed by default; ``"forward"`` filters them by
            direction, and they are never reversed.
        direction_mode: ``"auto"`` (the default: the topology's design directions, else the
            checkerboard pattern while no frequency is measured, else measured
            frequencies), ``"design"`` (never measured frequencies), or ``"measured"``.
        min_1q_fidelity (alias ``fidelity_threshold``): the least ``fidelity_key`` (default
            ``x90_gate_fidelity``) each qubit of a coupling must have.
        standalone_qids: qubits on no MUX that may still run; with a MUX map, a coupling on
            any other qubit outside every MUX is left out.
        grid_size: the qubit grid's side for the legacy checkerboard layout (default 8, 12
            for a ``144Q`` chip), for qubits the topology gives no coordinates.
        strict_phase_order: run every fast coupling before any slow one.
    """

    name: str = "qubex-cr"
    supported_kinds: frozenset[str] = frozenset({"two_qubit"})
    FAST_PRIORITY: ClassVar[int] = 10
    SLOW_PRIORITY: ClassVar[int] = 0

    def plan(self, request: TargetPlanRequest) -> TargetPlan:
        """Select the couplings of ``request``'s step that run, each with why the others
        do not.

        Raises:
            ValueError: The step lists its couplings and asks for them reversed, or its
                options contradict each other or name an unknown direction or mode.
            TypeError: An option is of the wrong type.
        """
        options = request.options
        explicit = bool(request.candidate_targets)
        direction = _direction(options, explicit=explicit)
        mode = choice(options, "direction_mode", ("auto", "design", "measured")) or "auto"
        fidelity_key = options.get("fidelity_key", _DEFAULT_FIDELITY_KEY)
        if not isinstance(fidelity_key, str) or not fidelity_key:
            msg = f"Option 'fidelity_key' must be a parameter name, got {fidelity_key!r}"
            raise TypeError(msg)
        threshold = _threshold(options)
        standalone = qubit_set(options, "standalone_qids")
        method: DirectionMethod = (
            "explicit" if direction == "as_listed" else _direction_method(request, mode)
        )

        offered = request.candidate_targets or request.candidate_qids
        candidates = _candidates(request) if offered else ()
        selected: list[str] = []
        excluded: list[ExcludedTarget] = []
        for pair in candidates:
            reason = _screen(request, pair, standalone, threshold, fidelity_key)
            if reason is None and direction != "as_listed":
                reason = _wrong_way(request, pair, direction, method)
            if reason is None:
                selected.append(pair)
            else:
                excluded.append(ExcludedTarget(pair, reason))

        fast = [pair for pair in selected if _intra_mux(request.qid_to_mux, pair)]
        slow = [pair for pair in selected if pair not in fast]
        strict = flag(options, "strict_phase_order")
        groups = tuple(group for group in (tuple(fast), tuple(slow)) if group)
        priorities = dict.fromkeys(fast, self.FAST_PRIORITY) | dict.fromkeys(
            slow, self.SLOW_PRIORITY
        )
        return TargetPlan(
            selected_targets=(*fast, *slow),
            excluded=tuple(excluded),
            priorities=priorities,
            ordering_groups=groups if strict and groups else None,
            metadata={
                "planner_name": self.name,
                "direction": direction,
                "direction_method": method,
                "inverse": direction == "reverse",
                "fast_pairs": len(fast),
                "slow_pairs": len(slow),
                "strict_phase_order": strict,
                "min_1q_fidelity": threshold,
                "fidelity_key": fidelity_key,
            },
        )


def _direction(options: Mapping[str, Any], *, explicit: bool) -> Direction:
    inverse = flag(options, "inverse")
    requested = choice(options, "direction", ("forward", "reverse", "as_listed"))
    if explicit:
        if inverse or requested == "reverse":
            msg = (
                "A step that lists its couplings runs them as listed (direction='forward' "
                "only filters them): it never reverses them. List the reversed couplings "
                "instead of setting inverse or direction='reverse'."
            )
            raise ValueError(msg)
        return "forward" if requested == "forward" else "as_listed"
    if inverse and requested in ("forward", "as_listed"):
        msg = f"Options inverse=true and direction={requested!r} contradict each other"
        raise ValueError(msg)
    if requested == "as_listed":
        return "as_listed"
    return "reverse" if inverse or requested == "reverse" else "forward"


def _threshold(options: Mapping[str, Any]) -> float | None:
    given = number(options, "min_1q_fidelity")
    alias = number(options, "fidelity_threshold")
    if given is not None and alias is not None and given != alias:
        msg = (
            f"Options min_1q_fidelity={given} and fidelity_threshold={alias} contradict each other"
        )
        raise ValueError(msg)
    return given if given is not None else alias


def _direction_method(request: TargetPlanRequest, mode: str) -> DirectionMethod:
    """Where the direction of every coupling comes from, as the retired CR scheduler decided:
    the topology's design directions, then the design checkerboard while no qubit has a
    measured frequency, then measured frequencies."""
    if mode == "measured":
        return "measured"
    topology = request.topology
    if topology is not None and topology.design_directions:
        return "topology"
    if mode == "design":
        return "design_based"
    measured = any(
        stored(request, target, _FREQUENCY) is not None for target in request.calibration_state
    )
    return "measured" if measured else "design_based"


def _candidates(request: TargetPlanRequest) -> tuple[str, ...]:
    """The step's listed couplings, else every coupling of the topology as it is listed."""
    if request.candidate_targets:
        return tuple(dict.fromkeys(request.candidate_targets))
    topology = request.topology
    if topology is None:
        return ()
    return tuple(dict.fromkeys(f"{control}-{target}" for control, target in topology.couplings))


def _screen(
    request: TargetPlanRequest,
    pair: str,
    standalone: frozenset[str],
    threshold: float | None,
    fidelity_key: str,
) -> str | None:
    """Why ``pair`` may not run, whatever its direction, or ``None``."""
    qubits = pair_qubits(pair)
    if qubits is None:
        return _NOT_A_COUPLING
    if request.candidate_qids:
        missing = sorted(set(qubits) - request.candidate_qids)
        if missing:
            return f"qubits {missing} are not candidate qubits"
    if request.qid_to_mux:
        unwired = [qid for qid in qubits if qid not in request.qid_to_mux and qid not in standalone]
        if unwired:
            return f"qubits {unwired} are on no wired MUX and not standalone"
    if threshold is not None:
        for qid in qubits:
            reason = _low_fidelity(request, qid, fidelity_key, threshold)
            if reason is not None:
                return reason
    return None


def _low_fidelity(
    request: TargetPlanRequest, qid: str, fidelity_key: str, threshold: float
) -> str | None:
    """Why qubit ``qid``'s fidelity, as a fraction, does not meet ``threshold``, or ``None``."""
    found = stored(request, qid, fidelity_key)
    if found is None:
        return f"qubit {qid} has no {fidelity_key}"
    fidelity = as_fraction(found)
    if fidelity is None:
        return f"qubit {qid} {fidelity_key} is in {found.unit!r}, not a fraction or a percentage"
    if not 0 <= fidelity <= 1:
        return f"qubit {qid} {fidelity_key} {found.value:g} {found.unit} is no fidelity in [0, 1]"
    if fidelity < exact(threshold):
        return f"qubit {qid} {fidelity_key} {plain(fidelity)} is below {threshold:g}"
    return None


def _wrong_way(
    request: TargetPlanRequest, pair: str, direction: Direction, method: DirectionMethod
) -> str | None:
    """Why ``pair`` does not run in ``direction`` by ``method``, or ``None``."""
    qubits = pair_qubits(pair)
    if qubits is None:
        return _NOT_A_COUPLING
    control, target = qubits
    found = _orientation(request, control, target, method)
    if found not in ("forward", "reverse"):
        return found
    wanted: Orientation = "reverse" if direction == "reverse" else "forward"
    if found == wanted:
        return None
    by = {"topology": "the topology's design", "design_based": "the design checkerboard"}.get(
        method, f"measured {_FREQUENCY}"
    )
    return f"by {by}, {pair} runs {direction} only as {target}-{control}"


def _orientation(
    request: TargetPlanRequest, control: str, target: str, method: DirectionMethod
) -> str:
    """``"forward"`` when ``control`` is the lower-frequency qubit by ``method``,
    ``"reverse"`` when it is the higher one, else why neither can be told."""
    if method == "topology":
        topology = request.topology
        directions = topology.design_directions if topology is not None else {}
        if (control, target) in directions:
            return "forward"
        if (target, control) in directions:
            return "reverse"
        return "the topology gives the coupling no design direction"
    if method == "design_based":
        found = _design_groups(request, control, target)
        if isinstance(found, str):
            return found
        low, high = found
        if low == high:
            return "both qubits are in the same design frequency group"
        return "forward" if low < high else "reverse"
    frequencies: list[Decimal] = []
    for qid in (control, target):
        value = stored(request, qid, _FREQUENCY)
        if value is None:
            return f"qubit {qid} has no measured {_FREQUENCY}"
        ghz = in_ghz(value)
        if ghz is None:
            return f"qubit {qid} {_FREQUENCY} is in {value.unit!r}, not a frequency unit"
        frequencies.append(ghz)
    low_ghz, high_ghz = frequencies
    if low_ghz == high_ghz:
        return f"both qubits have the same measured {_FREQUENCY}"
    return "forward" if low_ghz < high_ghz else "reverse"


def _design_groups(request: TargetPlanRequest, control: str, target: str) -> tuple[int, int] | str:
    """Each qubit's design frequency group, ``(row + col) % 2`` (0 is the low group), or why
    they cannot be told. As in V1, the topology's coordinates place the pair only when they
    place both qubits; otherwise both take the legacy layout of their IDs."""
    topology = request.topology
    coordinates = topology.coordinates if topology is not None else {}
    if control in coordinates and target in coordinates:
        groups: list[int] = []
        for qid in (control, target):
            row, col = coordinates[qid]
            if not (float(row).is_integer() and float(col).is_integer()):
                return f"qubit {qid} has no whole grid position to infer its design frequency"
            groups.append((int(row) + int(col)) % 2)
        return groups[0], groups[1]
    size = _grid_size(request)
    (control_row, control_col), (target_row, target_col) = (
        _legacy_coords(int(qid), size) for qid in (control, target)
    )
    return (control_row + control_col) % 2, (target_row + target_col) % 2


def _grid_size(request: TargetPlanRequest) -> int:
    size = request.options.get("grid_size")
    if size is None:
        return 12 if "144Q" in request.chip_id else 8
    if isinstance(size, bool) or not isinstance(size, int) or size < 2 or size % 2:
        msg = f"Option 'grid_size' must be an even int of at least 2, got {size!r}"
        raise TypeError(msg)
    return size


def _legacy_coords(qid: int, grid_size: int) -> tuple[int, int]:
    """``(row, col)`` of a qubit on the legacy square lattice: MUX ``qid // 4`` is a 2x2
    block of a ``grid_size / 2`` wide grid of MUXes, its slots ``qid % 4`` read row by row."""
    mux, slot = divmod(qid, 4)
    mux_row, mux_col = divmod(mux, grid_size // 2)
    return mux_row * 2 + slot // 2, mux_col * 2 + slot % 2


def _intra_mux(qid_to_mux: Mapping[str, int], pair: str) -> bool:
    """Whether both qubits of ``pair`` are on one known MUX: a fast coupling."""
    qubits = pair_qubits(pair)
    if qubits is None:
        return False
    mux = qid_to_mux.get(qubits[0])
    return mux is not None and mux == qid_to_mux.get(qubits[1])
