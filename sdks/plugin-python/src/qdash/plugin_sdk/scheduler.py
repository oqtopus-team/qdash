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

A :class:`TargetPlanner` is the backend-neutral successor for Workflow Core V2: it picks
the targets of one step and may rank them (``priorities``), suggest which ones share a
hardware call (``batch_hints``), or fix their order (``ordering_groups``). Only the last is
a constraint; QDash's scheduler still decides what runs together, under the device's
resource claims, so a planner can make a run slower but never unsafe.
:class:`IdentityTargetPlanner` selects every candidate as it is. A planner registers through
a ``SchedulerSpec`` as a scheduler plugin does, and a backend may return its default one
from ``BaseBackend.default_target_planner``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast, runtime_checkable

from qdash.plugin_sdk._freeze import freeze
from qdash.plugin_sdk.wiring import WiringIR

if TYPE_CHECKING:
    from collections.abc import Iterable

__all__ = [
    "ExcludedTarget",
    "IdentityTargetPlanner",
    "OneQubitScheduleInput",
    "OneQubitSchedulerPlugin",
    "ResourceConflictOneQubitScheduler",
    "ResourceConflictTwoQubitScheduler",
    "SchedulePlan",
    "TargetPlan",
    "TargetPlanKind",
    "TargetPlanRequest",
    "TargetPlanner",
    "TopologyView",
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


TargetPlanKind = Literal["one_qubit", "two_qubit", "bringup", "custom"]
"""What a step a :class:`TargetPlanner` plans runs on: qubits, directed couplings
(``"<control>-<target>"``), bring-up qubits, or targets of the plugin's own kind."""

_PLAN_KINDS: frozenset[str] = frozenset({"one_qubit", "two_qubit", "bringup", "custom"})


def _text(value: object, what: str) -> str:
    """``value`` if it is a non-blank string.

    Raises:
        TypeError: It is not a string.
        ValueError: It is blank.
    """
    if not isinstance(value, str):
        msg = f"{what} must be a string, got {value!r}"
        raise TypeError(msg)
    if not value.strip():
        msg = f"{what} must not be blank"
        raise ValueError(msg)
    return value


def _texts(value: object, what: str) -> tuple[str, ...]:
    """``value``, a list or tuple of non-blank strings, as a tuple. A string itself is
    refused, never read as the sequence of its characters.

    Raises:
        TypeError: It is not a list or tuple, or holds something other than strings.
        ValueError: It holds a blank string.
    """
    if not isinstance(value, list | tuple):
        msg = f"{what} must be a list or tuple of strings, got {value!r}"
        raise TypeError(msg)
    return tuple(_text(item, f"each of {what}") for item in value)


def _text_set(value: object, what: str) -> frozenset[str]:
    """``value``, a set, list or tuple of non-blank strings, as a frozenset (never a
    string read as its characters)."""
    if not isinstance(value, set | frozenset | list | tuple):
        msg = f"{what} must be a set of strings, got {value!r}"
        raise TypeError(msg)
    return frozenset(_text(item, f"each of {what}") for item in value)


def _frozen(value: object, what: str, *, copy_leaves: bool = False) -> Mapping[Any, Any]:
    """A deep, read-only copy of the mapping ``value``: later changes to the caller's
    mapping, or to the lists, mappings and sets inside it, never reach the copy, nor do
    changes to its other values with ``copy_leaves`` (each is deep-copied)."""
    if not isinstance(value, Mapping):
        msg = f"{what} must be a mapping, got {value!r}"
        raise TypeError(msg)
    return cast("Mapping[Any, Any]", freeze(value, copy_leaves=copy_leaves))


@dataclass(frozen=True)
class TopologyView:
    """The chip as a planner may see it.

    Every field is copied into read-only form when the view is made.

    Attributes:
        qubits: Every qubit of the chip.
        couplings: Every coupling as a directed ``(control, target)`` pair.
        design_directions: For a coupling, the direction its design prefers, by name.
        coordinates: Each qubit's position in the chip layout.

    Raises:
        TypeError: A field is not of its type (a string in place of a list included).
        ValueError: A qubit is blank, or a coupling is not a pair.
    """

    qubits: tuple[str, ...] = ()
    couplings: tuple[tuple[str, str], ...] = ()
    design_directions: Mapping[tuple[str, str], str] = field(default_factory=dict)
    coordinates: Mapping[str, tuple[float, float]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "qubits", _texts(self.qubits, "qubits"))
        couplings = tuple(_texts(pair, "a coupling") for pair in _pairs(self.couplings))
        if any(len(pair) != 2 for pair in couplings):
            msg = f"Each coupling must be a (control, target) pair: {list(couplings)}"
            raise ValueError(msg)
        object.__setattr__(self, "couplings", couplings)
        directions = _frozen(self.design_directions, "design_directions")
        object.__setattr__(self, "design_directions", directions)
        object.__setattr__(self, "coordinates", _frozen(self.coordinates, "coordinates"))


def _pairs(value: object) -> tuple[object, ...]:
    if not isinstance(value, list | tuple):
        msg = f"couplings must be a list or tuple of pairs, got {value!r}"
        raise TypeError(msg)
    return tuple(value)


@dataclass(frozen=True)
class TargetPlanRequest:
    """The targets one step may run on and what is known about the chip.

    Every field is copied into read-only form when the request is made, so a planner sees
    what the caller asked, whatever the caller changes afterwards.

    Attributes:
        chip_id: The chip the step runs on.
        operation_kind: What the step's targets are (see :data:`TargetPlanKind`).
        task_names: The tasks the step runs on each target, in order.
        candidate_targets: Targets the planner may select, in the caller's order.
        candidate_qids: Qubits still candidates (kept by earlier filters).
        topology: The chip's qubits and couplings, when known.
        wiring: The backend's wiring, or ``None`` when it describes none.
        qid_to_mux: MUX of each qubit that belongs to one.
        calibration_state: Current calibration parameters, by target.
        backend_capabilities: Names of the capabilities the backend declares.
        options: Free-form settings of the step for the planner.

    Raises:
        TypeError: A field is not of its type (a string in place of a list included).
        ValueError: The chip ID or a target is blank, or the kind is unknown.
    """

    chip_id: str
    operation_kind: TargetPlanKind
    task_names: tuple[str, ...] = ()
    candidate_targets: tuple[str, ...] = ()
    candidate_qids: frozenset[str] = frozenset()
    topology: TopologyView | None = None
    wiring: WiringIR | None = None
    qid_to_mux: Mapping[str, int] = field(default_factory=dict)
    calibration_state: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    backend_capabilities: frozenset[str] = frozenset()
    options: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _text(self.chip_id, "chip_id")
        if self.operation_kind not in _PLAN_KINDS:
            msg = (
                f"Unknown operation kind {self.operation_kind!r}: use one of {sorted(_PLAN_KINDS)}"
            )
            raise ValueError(msg)
        if self.topology is not None and not isinstance(self.topology, TopologyView):
            msg = f"topology must be a TopologyView, got {self.topology!r}"
            raise TypeError(msg)
        frozen = {
            "task_names": _texts(self.task_names, "task_names"),
            "candidate_targets": _texts(self.candidate_targets, "candidate_targets"),
            "candidate_qids": _text_set(self.candidate_qids, "candidate_qids"),
            "backend_capabilities": _text_set(self.backend_capabilities, "backend_capabilities"),
            "qid_to_mux": _frozen(self.qid_to_mux, "qid_to_mux"),
            # Its parameter models are copied too: a planner that changes one changes
            # only its own copy, and the caller's later changes never reach the planner.
            "calibration_state": _frozen(
                self.calibration_state, "calibration_state", copy_leaves=True
            ),
            "options": _frozen(self.options, "options"),
        }
        for name, value in frozen.items():
            object.__setattr__(self, name, value)


@dataclass(frozen=True)
class ExcludedTarget:
    """A candidate the planner left out, and why.

    Raises:
        TypeError: The target or the reason is not a string.
        ValueError: The target or the reason is blank.
    """

    target: str
    reason: str

    def __post_init__(self) -> None:
        _text(self.target, "an excluded target")
        _text(self.reason, f"the reason {self.target!r} is excluded")


@dataclass(frozen=True)
class TargetPlan:
    """The targets a step runs on, and how a planner would like them run.

    Every field is copied into read-only form when the plan is made, so a plan, once
    checked, never changes with the planner's own lists and mappings.

    Attributes:
        selected_targets: Targets to run, each once.
        excluded: Candidates left out, each with its reason.
        priorities: Soft dispatch priority by target (higher starts earlier, default 0).
            It only orders what may start; it never makes a target wait for another.
        ordering_groups: A mandatory order: each group starts once every target of the
            group before it ended. ``None`` leaves the order to the scheduler. The groups
            name every selected target exactly once.
        batch_hints: Soft affinity by target: targets with the same hint are proposed for
            one hardware call when they may share one. It never makes a target wait.
        metadata: Free-form details about how the plan was made.

    Raises:
        TypeError: A field is not of its type: a string in place of a list of targets or
            of a group, a target or hint that is not a string, an exclusion that is not an
            :class:`ExcludedTarget`, or a priority that is not an int (a bool included).
        ValueError: A target or hint is blank, a target repeats, or the ordering groups do
            not name every selected target exactly once in non-empty groups.
    """

    selected_targets: tuple[str, ...]
    excluded: tuple[ExcludedTarget, ...] = ()
    priorities: Mapping[str, int] = field(default_factory=dict)
    ordering_groups: tuple[tuple[str, ...], ...] | None = None
    batch_hints: Mapping[str, str] = field(default_factory=dict)
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        selected = _texts(self.selected_targets, "selected_targets")
        if len(set(selected)) != len(selected):
            msg = f"Selected targets repeat: {list(selected)}"
            raise ValueError(msg)
        excluded = _exclusions(self.excluded)
        priorities = _frozen(self.priorities, "priorities")
        for target, priority in priorities.items():
            _text(target, "a prioritized target")
            if isinstance(priority, bool) or not isinstance(priority, int):
                msg = f"Priority of {target!r} must be an int, got {priority!r}"
                raise TypeError(msg)
        hints = _frozen(self.batch_hints, "batch_hints")
        for target, hint in hints.items():
            _text(target, "a hinted target")
            _text(hint, f"the batch hint of {target!r}")
        groups = self.ordering_groups
        if groups is not None:
            if not isinstance(groups, list | tuple):
                msg = f"ordering_groups must be a list or tuple of groups, got {groups!r}"
                raise TypeError(msg)
            groups = tuple(_texts(group, "an ordering group") for group in groups)
            _check_groups(selected, groups)
        for name, value in {
            "selected_targets": selected,
            "excluded": excluded,
            "priorities": priorities,
            "ordering_groups": groups,
            "batch_hints": hints,
            "metadata": _frozen(self.metadata, "metadata"),
        }.items():
            object.__setattr__(self, name, value)


def _exclusions(value: object) -> tuple[ExcludedTarget, ...]:
    if not isinstance(value, list | tuple):
        msg = f"excluded must be a list or tuple of ExcludedTarget, got {value!r}"
        raise TypeError(msg)
    found: list[ExcludedTarget] = []
    for item in value:
        if not isinstance(item, ExcludedTarget):
            msg = f"each excluded target must be an ExcludedTarget, got {item!r}"
            raise TypeError(msg)
        found.append(item)
    return tuple(found)


def _check_groups(selected: tuple[str, ...], groups: tuple[tuple[str, ...], ...]) -> None:
    named = list(map(list, groups))
    if not selected and groups:
        msg = f"Ordering groups {named} name targets none selected"
        raise ValueError(msg)
    if any(not group for group in groups):
        msg = f"Ordering groups must be non-empty: {named}"
        raise ValueError(msg)
    grouped = [target for group in groups for target in group]
    if len(set(grouped)) != len(grouped) or set(grouped) != set(selected):
        msg = f"Ordering groups {named} must name each selected target {list(selected)} once"
        raise ValueError(msg)


@runtime_checkable
class TargetPlanner(Protocol):
    """Selects and ranks the targets of a step of one of its ``supported_kinds``."""

    name: str
    supported_kinds: frozenset[str]

    def plan(self, request: TargetPlanRequest) -> TargetPlan:
        """Return the targets to run, chosen among ``request``'s candidates."""
        ...


class IdentityTargetPlanner:
    """Selects every candidate target, in order, with no preference.

    Without candidate targets, a one-qubit or bring-up step selects its candidate qubits
    in sorted order.
    """

    name: str = "identity"
    supported_kinds: frozenset[str] = frozenset({"one_qubit", "two_qubit", "bringup", "custom"})

    def plan(self, request: TargetPlanRequest) -> TargetPlan:
        """Select ``request``'s candidates, each once."""
        targets = tuple(dict.fromkeys(request.candidate_targets))
        if not targets and request.operation_kind in ("one_qubit", "bringup"):
            targets = tuple(sorted(request.candidate_qids))
        return TargetPlan(selected_targets=targets, metadata={"planner": self.name})
