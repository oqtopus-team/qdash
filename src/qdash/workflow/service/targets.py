"""Runtime target classes: the worker's resolution of targets to qubits and couplings.

Write targets with :mod:`qdash.calibration` (``QubitTargets``, ``MuxTargets``,
``CouplingTargets``); the worker converts them into the classes here, which resolve them on
a chip. ``CalibrationSession.run`` still accepts these classes from saved flows that build
them directly.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from typing_extensions import override

from qdash.repository.chip_mux_mapping import resolve_chip_mux_mapping
from qdash.repository.initialize import initialize_repository
from qdash.workflow import execution
from qdash.workflow.planning import pair_planning

if TYPE_CHECKING:
    from qdash.common.mux_mapping import MuxMapping


def _scheduled_coupling_ids(
    chip_id: str,
    qids: list[str],
    project_id: str,
    mux_mapping: MuxMapping | None,
    backend_name: str | None,
) -> list[str]:
    """Coupling IDs the backend's two-qubit TargetPlanner selects among ``qids``.

    This returns every pair the planner selects; steps filter them later. The planner is
    the default of ``backend_name``, or of the default backend if None (``qubex-cr`` for
    Qubex); see :func:`qdash.workflow.planning.pair_planning.plan_pairs`.
    """
    plan = pair_planning.plan_pairs(
        chip_id=chip_id,
        project_id=project_id,
        backend_name=backend_name,
        mux_mapping=(
            mux_mapping
            if mux_mapping is not None
            else resolve_chip_mux_mapping(project_id, chip_id)
        ),
        candidates=qids,
    )
    return list(plan.selected_targets)


@dataclass
class Target(ABC):
    """Abstract base class for calibration targets.

    Targets define which qubits or coupling pairs to calibrate.
    They can be specified in various ways (MUX IDs, qubit IDs, etc.)
    and are resolved to concrete qubit lists when needed.
    """

    @abstractmethod
    def to_qids(
        self,
        chip_id: str,
        *,
        mux_mapping: MuxMapping | None = None,
        backend_name: str | None = None,
    ) -> list[str]:
        """Convert target to a list of qubit IDs.

        Args:
            chip_id: Chip ID for resolving MUX-based targets
            mux_mapping: MUX membership from the chip topology. If None, MUX
                targets use the legacy convention (MUX N = qubits 4N..4N+3).
            backend_name: Backend whose wiring file resolves MUX targets; the
                deployment's default backend if None

        Returns:
            List of qubit IDs
        """

    def to_coupling_ids(
        self,
        chip_id: str,
        *,
        project_id: str | None = None,
        mux_mapping: MuxMapping | None = None,
        backend_name: str | None = None,
    ) -> list[str]:
        """Convert target to a list of coupling IDs.

        By default these are the pairs the CR scheduler finds among
        :meth:`to_qids`, resolved with the chip's MUX mapping.

        Args:
            chip_id: Chip ID for resolving topology
            project_id: Project of the chip
            mux_mapping: MUX membership; resolved from the chip topology if None
            backend_name: Backend whose wiring file the schedulers read; the
                deployment's default backend if None

        Returns:
            List of coupling IDs (e.g., ["0-1", "2-3"])
        """
        if project_id is None or project_id == "":
            raise ValueError("project_id is required to resolve coupling targets")
        if mux_mapping is None:
            initialize_repository()
            mux_mapping = resolve_chip_mux_mapping(project_id, chip_id)
        qids = self.to_qids(chip_id, mux_mapping=mux_mapping, backend_name=backend_name)
        return _scheduled_coupling_ids(chip_id, qids, project_id, mux_mapping, backend_name)


@dataclass
class MuxTargets(Target):
    """Target qubits by MUX IDs.

    This is the most common way to specify targets for chip-wide calibration.
    MUX IDs are resolved to qubit IDs through the chip topology's MUX
    mapping. With a topology, a selected MUX without a ``wiring.yaml`` row
    raises ``MuxMappingError``; chips without a topology keep skipping MUXes
    that the wiring does not list.

    Attributes:
        mux_ids: MUX IDs to calibrate, as defined by the chip topology
        exclude_qids: Qubit IDs to exclude from calibration

    Example:
        # Calibrate MUXes 0-3, excluding qubit 5
        targets = MuxTargets([0, 1, 2, 3], exclude_qids=["5"])
    """

    mux_ids: list[int]
    exclude_qids: list[str] = field(default_factory=list)

    @override
    def to_qids(
        self,
        chip_id: str,
        *,
        mux_mapping: MuxMapping | None = None,
        backend_name: str | None = None,
    ) -> list[str]:
        """Resolve MUX IDs to qubit IDs using the MUX mapping and wiring."""
        scheduler = execution.OneQubitScheduler(
            chip_id=chip_id, mux_mapping=mux_mapping, backend_name=backend_name
        )
        schedule = scheduler.generate_from_mux(
            mux_ids=self.mux_ids,
            exclude_qids=self.exclude_qids,
        )

        return sorted({qid for stage in schedule.stages for qid in stage.qids})


@dataclass
class QubitTargets(Target):
    """Target specific qubits by ID.

    Use this when you want to calibrate specific qubits rather than
    entire MUXes.

    Attributes:
        qids: List of qubit IDs to calibrate

    Example:
        targets = QubitTargets(["0", "1", "4", "5", "8", "9"])
    """

    qids: list[str]

    @override
    def to_qids(
        self,
        chip_id: str,
        *,
        mux_mapping: MuxMapping | None = None,
        backend_name: str | None = None,
    ) -> list[str]:
        """Return the qubit IDs directly."""
        return list(self.qids)

    @override
    def to_coupling_ids(
        self,
        chip_id: str,
        *,
        project_id: str | None = None,
        mux_mapping: MuxMapping | None = None,
        backend_name: str | None = None,
    ) -> list[str]:
        """Get coupling IDs for the specified qubits."""
        if project_id is None or project_id == "":
            raise ValueError("project_id is required to resolve coupling targets")

        return _scheduled_coupling_ids(chip_id, self.qids, project_id, mux_mapping, backend_name)


def _ordered(value: Any, what: str) -> Any:
    """``value``, unless it is a set or a mapping.

    Raises:
        TypeError: ``value`` is a set, whose order would follow the hash seed, or a mapping,
            whose keys would be read as the items.
    """
    if isinstance(value, AbstractSet | Mapping):
        name = type(value).__name__
        raise TypeError(f"CouplingTargets {what} must be an ordered list, not a {name}")
    return value


def _pair(pair: Any) -> Any:
    """One ``(control, target)`` pair, never a string split into its characters."""
    if isinstance(pair, str | bytes):
        raise TypeError(f"CouplingTargets each pair must be two qubit IDs, not {pair!r}")
    return pair if isinstance(pair, Sequence) else tuple(_ordered(pair, "each pair"))


@dataclass
class CouplingTargets(Target):
    """Target specific coupling pairs.

    Use this when you want to calibrate specific qubit pairs for
    2-qubit gate calibration.

    Attributes:
        pairs: List of (control, target) qubit ID tuples

    Example:
        targets = CouplingTargets([("0", "1"), ("4", "5"), ("8", "9")])
    """

    pairs: list[tuple[str, str]]

    def __post_init__(self) -> None:
        # A set's order would follow the hash seed, and with it each pair's direction. The
        # pairs are read once into a list, so an iterator (``zip``, a generator) is kept in
        # order for every later read.
        pairs = _ordered(self.pairs, "pairs")
        self.pairs = [_pair(pair) for pair in pairs]

    @override
    def to_qids(
        self,
        chip_id: str,
        *,
        mux_mapping: MuxMapping | None = None,
        backend_name: str | None = None,
    ) -> list[str]:
        """Extract unique qubit IDs from coupling pairs."""
        return sorted({qid for pair in self.pairs for qid in pair})

    @override
    def to_coupling_ids(
        self,
        chip_id: str,
        *,
        project_id: str | None = None,
        mux_mapping: MuxMapping | None = None,
        backend_name: str | None = None,
    ) -> list[str]:
        """Return coupling IDs directly."""
        return [f"{c}-{t}" for c, t in self.pairs]
