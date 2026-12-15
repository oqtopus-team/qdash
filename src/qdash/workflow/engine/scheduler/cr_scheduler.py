"""CR Gate Schedule Generator for Workflow Engine.

This module provides a clean API for generating optimized CR gate execution schedules
based on hardware constraints, qubit quality metrics, and MUX resource conflicts.

Direction Inference:
    The scheduler uses a two-tier approach for determining CR gate direction:

    1. **Design-based inference (default)**: Uses the checkerboard frequency pattern
       from chip design to infer direction without requiring calibrated frequency data.
       This is based on the square lattice topology where frequency is determined by
       coordinate parity: (row + col) % 2.

    2. **Measured directionality (fallback)**: Uses actual calibrated qubit frequencies
       when available. This provides more accurate direction but requires prior
       frequency calibration.

Example:
    Basic usage in a calibration flow:

    ```python
    from qdash.workflow.engine.cr_scheduler import CRScheduler

    scheduler = CRScheduler(username, chip_id)

    # Works without frequency calibration (uses design-based inference)
    schedule = scheduler.generate(max_parallel_ops=10)

    # Or with calibrated frequencies (uses measured directionality)
    # Run frequency calibration first, then generate schedule
    schedule = scheduler.generate(max_parallel_ops=10)

    # Use the schedule
    parallel_groups = schedule.parallel_groups  # [[(c, t), ...], ...]
    for group in parallel_groups:
        # Execute group in parallel
        pass
    ```
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from typing_extensions import override

from qdash.common.mux_mapping import MuxMapping, resolve_topology_mux_mapping
from qdash.workflow.engine.scheduler.cr_utils import (
    build_mux_conflict_map,
    build_qubit_conflict_map,
    build_qubit_to_mux_map,
    convert_to_parallel_groups,
    extract_qubit_frequency,
    group_cr_pairs_by_conflict,
    infer_direction_from_design,
    split_fast_slow_pairs,
)
from qdash.workflow.engine.scheduler.wiring import (
    load_backend_wiring_ir,
    load_optional_wiring_config,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from qdash.common.config.topology import TopologyDefinition
    from qdash.datamodel.chip import ChipModel
    from qdash.plugin_sdk import WiringIR
    from qdash.repository.protocols import ChipRepository
    from qdash.repository.types import CalibrationEntity

logger = logging.getLogger(__name__)


class CRScheduleResult:
    """Result object containing CR schedule and metadata.

    Attributes:
        parallel_groups: List of coupling groups for parallel execution.
            Format: [[(control, target), ...], ...]
        metadata: Statistics about the schedule (total_pairs, fast_pairs, etc.)
        filtering_stats: Filtering statistics (all_pairs, freq_filtered, etc.)
        cr_pairs_string: String representation of CR pairs (for internal use)
        qid_to_mux: Mapping from qubit ID to MUX ID
        mux_conflict_map: MUX conflict relationships
    """

    def __init__(
        self,
        parallel_groups: list[list[tuple[str, str]]],
        metadata: dict[str, Any],
        filtering_stats: dict[str, Any],
        cr_pairs_string: list[str],
        qid_to_mux: dict[str, int],
        mux_conflict_map: dict[int, set[int]],
    ) -> None:
        """Initialize schedule result."""
        self.parallel_groups = parallel_groups
        self.metadata = metadata
        self.filtering_stats = filtering_stats
        self._cr_pairs_string = cr_pairs_string
        self._qid_to_mux = qid_to_mux
        self._mux_conflict_map = mux_conflict_map

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary format for serialization."""
        return {
            "parallel_groups": self.parallel_groups,
            "metadata": self.metadata,
            "filtering_stats": self.filtering_stats,
        }

    @override
    def __repr__(self) -> str:
        """String representation."""
        total_pairs = self.metadata.get("scheduled_pairs", 0)
        num_groups = self.metadata.get("num_groups", 0)
        return f"CRScheduleResult(pairs={total_pairs}, groups={num_groups})"


class CRScheduler:
    """CR Gate Schedule Generator.

    Generates optimized scheduling for cross-resonance (CR) gate operations based on:
    - Frequency directionality constraints (design-based or measured)
    - MUX resource conflict detection
    - Greedy graph coloring for parallel grouping
    - Candidate qubit filtering

    Direction Determination:
        - **Design-based (default)**: Infers direction from checkerboard frequency pattern
          based on qubit coordinates. Works without calibrated frequency data.
        - **Measured (fallback)**: Uses actual calibrated qubit frequencies when available.
          Automatically selected when frequency calibration data exists.

    Example:
        ```python
        # Works even without frequency calibration data
        scheduler = CRScheduler(username="alice", chip_id="64Qv3")
        schedule = scheduler.generate()  # Uses design-based inference

        # After frequency calibration, automatically uses measured data
        # (run frequency calibration first)
        schedule = scheduler.generate()  # Uses measured directionality

        # Or specify custom wiring config path
        scheduler = CRScheduler(
            username="alice",
            chip_id="64Qv3",
            wiring_config_path="/custom/path/to/wiring.yaml"
        )
        schedule = scheduler.generate()

        # Check which method was used
        print(f"Direction method: {schedule.metadata['direction_method']}")
        print(f"Generated {len(schedule.parallel_groups)} groups")
        for i, group in enumerate(schedule.parallel_groups, 1):
            print(f"Group {i}: {len(group)} pairs")
        ```
    """

    def __init__(
        self,
        username: str,
        chip_id: str,
        wiring_config_path: str | Path | None = None,
        *,
        project_id: str | None = None,
        chip_repo: ChipRepository | None = None,
        mux_mapping: MuxMapping | None = None,
        backend_name: str | None = None,
    ) -> None:
        """Initialize CR scheduler.

        Args:
            username: Username for chip data access
            chip_id: Chip ID
            wiring_config_path: Path to wiring.yaml configuration file.
                If None, uses the wiring file ``backend_name`` declares; a
                backend that declares none (database-only) schedules by the
                chip topology without hardware-derived cross-MUX conflicts.
            chip_repo: Repository for chip data access.
                If None, uses MongoChipRepository.
            mux_mapping: MUX membership resolved from the chip topology. If None,
                it is resolved from the chip's ``topology_id``.
            backend_name: Backend whose wiring file applies when
                ``wiring_config_path`` is None; the default backend if None.

        """
        self.username = username
        self.chip_id = chip_id
        self.project_id = project_id
        self.wiring_config_path = wiring_config_path
        self.backend_name = backend_name
        self._chip_repo = chip_repo
        self._chip: ChipModel | None = None
        self._wiring_config: list[dict[str, Any]] | None = None
        # False once the backend is found to declare no wiring file.
        self._wiring_declared = True
        # The backend's WiringIR, read only when it declares no wiring file.
        self._wiring_ir: WiringIR | None = None
        self._wiring_ir_loaded = False
        self._topology: TopologyDefinition | None = None
        self._mux_mapping = mux_mapping
        # Cached individual document data (scalable approach for 256+ qubits)
        self._qubit_models: Mapping[str, CalibrationEntity] | None = None
        self._coupling_ids: list[str] | None = None

    def _ensure_chip_repo(self) -> ChipRepository:
        """Ensure chip repository is initialized."""
        if self._chip_repo is None:
            from qdash.repository import MongoChipRepository

            self._chip_repo = MongoChipRepository()
        return self._chip_repo

    def _load_chip_data(self) -> ChipModel:
        """Load chip data from database."""
        if self._chip is None:
            chip_repo = self._ensure_chip_repo()
            if self.project_id is not None and self.project_id != "":
                chip = chip_repo.find_by_id(self.project_id, self.chip_id)
            else:
                chip = chip_repo.get_current_chip(self.username)
            if chip is None:
                scope = (
                    f"project {self.project_id}"
                    if self.project_id is not None and self.project_id != ""
                    else f"user {self.username}"
                )
                raise ValueError(f"Chip {self.chip_id} not found for {scope}")
            self._chip = chip
        return self._chip

    def _load_qubit_models(self) -> Mapping[str, CalibrationEntity]:
        """Load qubit models from individual QubitDocument collection (scalable)."""
        if self._qubit_models is None:
            chip_repo = self._ensure_chip_repo()
            # Get project_id from chip metadata
            chip = self._load_chip_data()
            project_id = chip.project_id
            if project_id is None:
                raise ValueError(f"Chip {self.chip_id} has no project_id")
            self._qubit_models = chip_repo.get_all_qubit_models(project_id, self.chip_id)
        return self._qubit_models

    def _load_coupling_ids(self) -> list[str]:
        """Load coupling IDs from individual CouplingDocument collection (scalable)."""
        if self._coupling_ids is None:
            chip_repo = self._ensure_chip_repo()
            # Get project_id from chip metadata
            chip = self._load_chip_data()
            project_id = chip.project_id
            if project_id is None:
                raise ValueError(f"Chip {self.chip_id} has no project_id")
            self._coupling_ids = chip_repo.get_coupling_ids(project_id, self.chip_id)
        return self._coupling_ids

    def _load_topology(self) -> TopologyDefinition | None:
        """Load topology from chip's topology_id."""
        if self._topology is None:
            chip = self._load_chip_data()
            if chip.topology_id is not None and chip.topology_id != "":
                try:
                    from qdash.common.config.topology import load_topology

                    self._topology = load_topology(chip.topology_id)
                except FileNotFoundError:
                    logger.warning(
                        "Topology %s not found, falling back to design-based", chip.topology_id
                    )
        return self._topology

    def _resolve_mux_mapping(self) -> MuxMapping:
        """MUX membership from the chip topology; legacy only without a topology_id.

        A configured topology that cannot be loaded raises rather than letting
        the schedule use a guessed MUX layout.
        """
        if self._mux_mapping is None:
            topology_id = self._load_chip_data().topology_id
            self._mux_mapping = resolve_topology_mux_mapping(
                topology_id if isinstance(topology_id, str) else None
            )
        return self._mux_mapping

    def _get_topology_direction_set(self, inverse: bool = False) -> set[str] | None:
        """Get set of valid coupling directions from topology.

        Returns None if topology doesn't have checkerboard_cr convention.
        """
        topology = self._load_topology()
        if topology is None or topology.direction_convention != "checkerboard_cr":
            return None
        if inverse:
            return {f"{c[1]}-{c[0]}" for c in topology.couplings}
        return {f"{c[0]}-{c[1]}" for c in topology.couplings}

    def _load_wiring_config(self) -> list[dict[str, Any]]:
        """Wiring rows; empty when the backend declares no wiring (cached per instance).

        Raises:
            FileNotFoundError: If an explicit or backend-declared wiring file is missing
        """
        if self._wiring_config is None:
            wiring_config = load_optional_wiring_config(
                self.chip_id, self.wiring_config_path, backend_name=self.backend_name
            )
            self._wiring_declared = wiring_config is not None
            self._wiring_config = wiring_config if wiring_config is not None else []
        return self._wiring_config

    def _load_optional_wiring_config(self) -> list[dict[str, Any]] | None:
        """Wiring rows, or None when the backend declares no wiring file."""
        wiring_config = self._load_wiring_config()
        return wiring_config if self._wiring_declared else None

    def _load_mux_wiring(self) -> list[dict[str, Any]] | None:
        """Wiring rows for the chip's MUXes; empty when the topology has no MUX.

        ``wiring.yaml`` maps only MUXes to hardware, so a chip whose topology
        declares no MUX needs no wiring to schedule its standalone qubits.
        None means the backend declares no wiring.
        """
        mapping = self._resolve_mux_mapping()
        if not mapping.unbounded and not mapping.mux_ids:
            return []
        return self._load_optional_wiring_config()

    def _load_backend_wiring_ir(self) -> WiringIR | None:
        """The backend's ``WiringIR`` of the chip (cached per instance)."""
        if not self._wiring_ir_loaded:
            self._wiring_ir = load_backend_wiring_ir(self.chip_id, backend_name=self.backend_name)
            self._wiring_ir_loaded = True
        return self._wiring_ir

    def _load_mux_context(self) -> _MuxContext:
        """MUX conflicts, qubit -> MUX map and standalone qubits of the chip.

        ``wiring.yaml`` rows, when the backend declares them, place the MUX
        qubits and give the MUX conflicts. Otherwise MUX membership follows the
        topology and conflicts come from the backend's ``WiringIR``: MUXes and
        qubits that share a resource never run in one group. A backend without
        either has no hardware-derived conflicts.
        """
        wiring_config = self._load_mux_wiring()
        mapping = self._resolve_mux_mapping()
        standalone = frozenset(mapping.standalone_qids)
        if wiring_config is None:
            qid_to_mux = self._topology_qid_to_mux(mapping)
            wiring_ir = self._load_backend_wiring_ir()
            if wiring_ir is None:
                logger.info(
                    "Backend declares no wiring for chip %s; MUXes follow %s without "
                    "hardware-derived cross-MUX conflicts",
                    self.chip_id,
                    mapping.label(),
                )
                return _MuxContext(
                    qid_to_mux=qid_to_mux, mux_conflict_map={}, standalone=standalone
                )
            logger.info(
                "Backend declares no wiring file for chip %s; MUXes follow %s with "
                "conflicts from the backend's WiringIR",
                self.chip_id,
                mapping.label(),
            )
            return _MuxContext(
                qid_to_mux=qid_to_mux,
                mux_conflict_map=wiring_ir.mux_conflict_map(),
                standalone=standalone,
                qubit_conflict_map=build_qubit_conflict_map(wiring_ir, qid_to_mux),
            )
        return _MuxContext(
            qid_to_mux=build_qubit_to_mux_map(wiring_config, mapping),
            mux_conflict_map=build_mux_conflict_map(wiring_config),
            standalone=standalone,
        )

    def _topology_qid_to_mux(self, mapping: MuxMapping) -> dict[str, int]:
        """Qubit -> MUX from the topology alone, for a backend without wiring.

        The unbounded legacy mapping lists no MUX, so its map covers the qubits
        of the chip's couplings instead.
        """
        if not mapping.unbounded:
            return mapping.qid_to_mux()
        return {
            qid: mapping.mux_of(qid)
            for pair in self._get_two_qubit_pair_list()
            for qid in pair.split("-")
            if mapping.find_mux(qid) is not None
        }

    def _get_two_qubit_pair_list(self) -> list[str]:
        """Extract all two-qubit coupling IDs from CouplingDocument collection."""
        coupling_ids = self._load_coupling_ids()
        return [
            coupling_id
            for coupling_id in coupling_ids
            if "-" in coupling_id and len(coupling_id.split("-")) == 2
        ]

    @property
    def _grid_size(self) -> int:
        """Side length of the chip's qubit grid, from its topology when it has one.

        The chip-ID heuristic only serves legacy chips without a topology.
        """
        topology = self._load_topology()
        if topology is not None:
            return topology.grid_size
        return 12 if "144Q" in self.chip_id else 8

    def _filter_by_direction(
        self,
        pairs: list[str],
        qubit_frequency: dict[str, float],
        inverse: bool,
    ) -> tuple[list[str], str]:
        """Keep the pairs whose control -> target order matches the CR direction.

        Topology couplings win, then the design checkerboard (without measured
        frequencies), then measured frequencies (control below target, or above
        with ``inverse``). Returns the kept pairs and the direction method.
        """
        topology_directions = self._get_topology_direction_set(inverse=inverse)
        if topology_directions is not None:
            logger.info("Using topology-based direction (inverse=%s)", inverse)
            return [p for p in pairs if p in topology_directions], "topology"

        if len(qubit_frequency) == 0:
            logger.info(
                "Using design-based frequency directionality (checkerboard pattern, inverse=%s)",
                inverse,
            )
            grid_size = self._grid_size
            return [
                pair
                for pair in pairs
                if (qubits := _split_pair(pair)) is not None
                and infer_direction_from_design(qubits[0], qubits[1], grid_size) != inverse
            ], "design_based"

        logger.info("Using measured frequency directionality")

        def measured_direction(control: str, target: str) -> bool:
            if control not in qubit_frequency or target not in qubit_frequency:
                return False
            if inverse:
                return qubit_frequency[control] > qubit_frequency[target]
            return qubit_frequency[control] < qubit_frequency[target]

        return [
            pair
            for pair in pairs
            if (qubits := _split_pair(pair)) is not None and measured_direction(*qubits)
        ], "measured"

    def generate_with_plugins(
        self,
        filters: list[Any] | None = None,
        scheduler: Any | None = None,
    ) -> CRScheduleResult:
        """Generate CR schedule using pluggable filters and schedulers.

        This method provides a flexible plugin architecture for customizing
        the filtering and scheduling pipeline. Filters are applied sequentially,
        and the scheduler determines parallel grouping.

        Args:
            filters: List of CRPairFilter instances to apply in order.
                If None, uses default filters (frequency directionality only).
                After the filters, pairs with a qubit that is neither a wired
                MUX member nor a standalone qubit of the topology are always
                dropped, as ``MuxMembershipFilter`` would.
            scheduler: CRSchedulingStrategy instance for scheduling.
                If None, uses default (IntraThenInterMuxScheduler with MuxConflictScheduler).

        Returns:
            CRScheduleResult containing parallel_groups and metadata

        Raises:
            FileNotFoundError: If wiring configuration not found
            ValueError: If no valid CR pairs after filtering

        Example:
            ```python
            from qdash.workflow.engine.scheduler.plugins import (
                CandidateQubitFilter,
                FrequencyDirectionalityFilter,
                FidelityFilter,
                IntraThenInterMuxScheduler,
                MuxConflictScheduler,
            )

            filters = [
                CandidateQubitFilter(["0", "1", "2", "3"]),
                FrequencyDirectionalityFilter(use_design_based=True),
                FidelityFilter(min_fidelity=0.95),
            ]
            scheduler = IntraThenInterMuxScheduler(
                inner_scheduler=MuxConflictScheduler(
                    max_parallel_ops=10,
                    coloring_strategy="saturation_largest_first"
                )
            )
            cr_scheduler = CRScheduler(username="alice", chip_id="64Qv3")
            schedule = cr_scheduler.generate_with_plugins(filters=filters, scheduler=scheduler)
            ```
        """
        from qdash.workflow.engine.scheduler.plugins import (
            FilterContext,
            FrequencyDirectionalityFilter,
            IntraThenInterMuxScheduler,
            MuxConflictScheduler,
            ScheduleContext,
        )

        logger.info(
            "Generating CR schedule (plugin mode) for chip_id=%s, username=%s",
            self.chip_id,
            self.username,
        )

        chip = self._load_chip_data()
        qubit_models = self._load_qubit_models()
        qubit_frequency = extract_qubit_frequency(qubit_models)
        mux = self._load_mux_context()
        grid_size = self._grid_size

        filter_context = FilterContext(
            chip=chip,
            grid_size=grid_size,
            qubit_frequency=qubit_frequency,
            qid_to_mux=mux.qid_to_mux,
            qubit_models=qubit_models,
            topology_directions=self._get_topology_direction_set(inverse=False),
            standalone_qids=mux.standalone,
        )
        if filters is None:
            filters = [FrequencyDirectionalityFilter(use_design_based=len(qubit_frequency) == 0)]

        all_pairs = self._get_two_qubit_pair_list()
        logger.info("Starting with %s coupling pairs", len(all_pairs))

        filtered_pairs = all_pairs
        filter_stats = []
        for i, filter_obj in enumerate(filters, 1):
            filtered_pairs = filter_obj.filter(filtered_pairs, filter_context)
            stats = filter_obj.get_stats()
            filter_stats.append(stats)
            logger.info(
                "  Filter %s (%s): %s → %s",
                i,
                stats["filter_name"],
                stats["input_pairs"],
                stats["output_pairs"],
            )

        # Whatever the filters, a pair runs only when both qubits are wired MUX
        # members or standalone qubits of the topology. Without this, a qubit the
        # topology does not define would have no MUX and be scheduled as a slow pair.
        pairs_before_mux_filter = len(filtered_pairs)
        filtered_pairs = mux.drop_unwired(filtered_pairs)
        _require_pairs(filtered_pairs, "No valid CR pairs after filtering")

        if scheduler is None:
            scheduler = IntraThenInterMuxScheduler(
                inner_scheduler=MuxConflictScheduler(
                    max_parallel_ops=10, coloring_strategy="largest_first"
                )
            )
        schedule_context = ScheduleContext(
            qid_to_mux=mux.qid_to_mux,
            mux_conflict_map=mux.mux_conflict_map,
            qubit_conflict_map=mux.qubit_conflict_map,
        )
        grouped = scheduler.schedule(filtered_pairs, schedule_context)
        scheduler_metadata = scheduler.get_metadata()
        parallel_groups = convert_to_parallel_groups(grouped)
        # The plugin scheduler does its own grouping; the split is metadata only.
        fast, slow = split_fast_slow_pairs(filtered_pairs, mux.qid_to_mux)
        _log_schedule(parallel_groups, fast, slow)

        metadata = _pair_count_metadata(filtered_pairs, parallel_groups, fast, slow) | {
            "grid_size": grid_size,
            "scheduler": scheduler_metadata,
            "filters": [repr(f) for f in filters],
        }
        filtering_stats = {
            "all_coupling_pairs": len(all_pairs),
            "final_filtered_pairs": len(filtered_pairs),
            "mux_filtered_out": pairs_before_mux_filter - len(filtered_pairs),
            "filter_pipeline": filter_stats,
        }
        return mux.result(parallel_groups, metadata, filtering_stats, filtered_pairs)

    def schedule_pairs(
        self,
        pairs: list[tuple[str, str]],
        max_parallel_ops: int = 10,
        coloring_strategy: str = "largest_first",
    ) -> CRScheduleResult:
        """Group explicit directed pairs into parallel groups under MUX constraints.

        Unlike :meth:`generate`, no pair is added, dropped or reversed: every
        ``(control, target)`` pair must be a chip coupling with that exact ID and
        both qubits must be wired MUX members or standalone qubits of the chip
        topology. Pairs sharing a qubit or conflicting MUXes run in different
        groups; a pair with a standalone qubit never shares a group.

        Raises:
            ValueError: If ``pairs`` is empty, duplicated, or names an unknown
                coupling or an unwired qubit.
        """
        cr_pairs = [f"{control}-{target}" for control, target in pairs]
        if not cr_pairs:
            raise ValueError("No coupling pairs to schedule")
        if len(cr_pairs) != len(set(cr_pairs)):
            raise ValueError("Coupling pairs must not contain duplicates")

        known = set(self._get_two_qubit_pair_list())
        unknown = [pair for pair in cr_pairs if pair not in known]
        if unknown:
            raise ValueError(f"Coupling pairs not found on chip {self.chip_id}: {unknown}")

        mux = self._load_mux_context()
        unwired = [pair for pair in cr_pairs if not mux.is_wired(pair)]
        if unwired:
            raise ValueError(f"Coupling pairs with qubits missing from the wiring: {unwired}")

        parallel_groups, fast, slow = mux.group_fast_then_slow(
            cr_pairs, max_parallel_ops, coloring_strategy
        )
        logger.info(
            "Scheduled %s selected pairs in %s groups (fast=%s, slow=%s)",
            len(cr_pairs),
            len(parallel_groups),
            len(fast),
            len(slow),
        )
        metadata = _pair_count_metadata(cr_pairs, parallel_groups, fast, slow) | {
            "max_parallel_ops": max_parallel_ops,
            "coloring_strategy": coloring_strategy,
            "direction_method": "explicit",
        }
        filtering_stats = {"selected_pairs": len(cr_pairs), "direction_method": "explicit"}
        return mux.result(parallel_groups, metadata, filtering_stats, cr_pairs)

    def generate(
        self,
        candidate_qubits: list[str] | None = None,
        max_parallel_ops: int = 10,
        coloring_strategy: str = "largest_first",
        inverse: bool = False,
    ) -> CRScheduleResult:
        """Generate CR execution schedule.

        Args:
            candidate_qubits: List of qubit IDs that are candidates for CR calibration.
                These should be qubits that passed Stage 1 calibration with sufficient quality.
                If None, uses all qubits from chip document.
            max_parallel_ops: Maximum parallel operations per step (default: 10)
            coloring_strategy: Graph coloring strategy for parallel grouping (default: "largest_first").
                Options:
                - "largest_first": Largest degree first (good general performance)
                - "smallest_last": Smallest degree last (often better quality)
                - "saturation_largest_first": DSATUR algorithm (often optimal, may be slower)
                - "random_sequential": Random order (non-deterministic)
                - "connected_sequential_bfs": BFS ordering
                - "connected_sequential_dfs": DFS ordering
            inverse: If True, select reverse-direction pairs (target→control).
                Only fully supported with topology-based direction. For measured
                directionality, inverts the frequency comparison.

        Returns:
            CRScheduleResult containing parallel_groups and metadata

        Raises:
            FileNotFoundError: If wiring configuration not found
            ValueError: If no valid CR pairs after filtering

        Example:
            ```python
            scheduler = CRScheduler("alice", "64Qv3")
            schedule = scheduler.generate()

            # Only qubits that passed Stage 1, reverse direction, DSATUR coloring
            schedule = scheduler.generate(
                candidate_qubits=["0", "1", "2", "3"],
                inverse=True,
                coloring_strategy="saturation_largest_first",
            )
            ```

        """
        logger.info(
            "Generating CR schedule for chip_id=%s, username=%s", self.chip_id, self.username
        )
        logger.info("  max_parallel_ops=%s, inverse=%s", max_parallel_ops, inverse)
        if candidate_qubits is not None:
            logger.info(
                "  Using %s candidate qubits from stage1: %s",
                len(candidate_qubits),
                candidate_qubits,
            )

        qubit_models = self._load_qubit_models()
        qubit_frequency = extract_qubit_frequency(qubit_models)
        logger.debug("  Total qubits in chip: %s", len(qubit_models))
        logger.debug("  Qubits with frequency data: %s", len(qubit_frequency))

        all_pairs = self._get_two_qubit_pair_list()
        if candidate_qubits is not None:
            candidate_set = set(candidate_qubits)
            all_pairs = [
                pair
                for pair in all_pairs
                if (qubits := _split_pair(pair)) is not None and set(qubits) <= candidate_set
            ]
            logger.info(
                "Filtered to %s pairs using %s candidate qubits",
                len(all_pairs),
                len(candidate_qubits),
            )

        directed_pairs, direction_method = self._filter_by_direction(
            all_pairs, qubit_frequency, inverse
        )
        logger.info(
            "Filtering: %s total → %s with freq directionality",
            len(all_pairs),
            len(directed_pairs),
        )
        _require_pairs(directed_pairs, "No valid CR pairs after filtering")

        # Pairs with qubits of unwired MUXes are dropped. Standalone qubits stay:
        # they are valid targets whose pairs are scheduled one at a time.
        mux = self._load_mux_context()
        cr_pairs = mux.drop_unwired(directed_pairs)
        _require_pairs(cr_pairs, "No valid CR pairs after MUX configuration filtering")

        parallel_groups, fast, slow = mux.group_fast_then_slow(
            cr_pairs, max_parallel_ops, coloring_strategy
        )
        _log_schedule(parallel_groups, fast, slow)

        metadata = _pair_count_metadata(cr_pairs, parallel_groups, fast, slow) | {
            "max_parallel_ops": max_parallel_ops,
            "coloring_strategy": coloring_strategy,
            "candidate_qubits_count": len(candidate_qubits)
            if candidate_qubits is not None
            else None,
            "direction_method": direction_method,
            "inverse": inverse,
            "grid_size": self._grid_size,
        }
        filtering_stats = {
            "all_coupling_pairs": len(all_pairs),
            "freq_directionality_filtered": len(directed_pairs),
            "mux_config_filtered": len(cr_pairs),
            "mux_filtered_out": len(directed_pairs) - len(cr_pairs),
            "used_candidate_qubits": candidate_qubits is not None,
            "direction_method": direction_method,
            "inverse": inverse,
        }
        return mux.result(parallel_groups, metadata, filtering_stats, cr_pairs)


@dataclass(frozen=True)
class _MuxContext:
    """MUX resources a CR schedule is checked and grouped against."""

    qid_to_mux: dict[str, int]
    mux_conflict_map: dict[int, set[int]]
    standalone: frozenset[str]
    # Per-qubit resource conflicts; only a backend WiringIR declares them.
    qubit_conflict_map: dict[str, set[str]] = field(default_factory=dict)

    def is_wired(self, pair: str) -> bool:
        """Whether both qubits are wired MUX members or standalone qubits."""
        return all(qid in self.qid_to_mux or qid in self.standalone for qid in pair.split("-"))

    def drop_unwired(self, pairs: list[str]) -> list[str]:
        """``pairs`` without those that have a qubit outside the wiring, with a warning."""
        wired = [pair for pair in pairs if self.is_wired(pair)]
        if len(wired) != len(pairs):
            logger.warning(
                "Filtered out %s pairs with qubits missing from MUX configuration",
                len(pairs) - len(wired),
            )
        return wired

    def group_fast_then_slow(
        self, cr_pairs: list[str], max_parallel_ops: int, coloring_strategy: str
    ) -> tuple[list[list[tuple[str, str]]], list[str], list[str]]:
        """Parallel groups of the fast (intra-MUX) pairs, then of the slow ones.

        Pairs with a standalone qubit are slow and never share a group.
        Returns the groups and the fast and slow pairs.
        """
        fast, slow = split_fast_slow_pairs(cr_pairs, self.qid_to_mux)
        grouped = [
            group
            for pairs in (fast, slow)
            for group in group_cr_pairs_by_conflict(
                pairs,
                self.qid_to_mux,
                self.mux_conflict_map,
                max_parallel_ops,
                coloring_strategy,
                self.qubit_conflict_map,
            )
        ]
        return convert_to_parallel_groups(grouped), fast, slow

    def result(
        self,
        parallel_groups: list[list[tuple[str, str]]],
        metadata: dict[str, Any],
        filtering_stats: dict[str, Any],
        cr_pairs: list[str],
    ) -> CRScheduleResult:
        return CRScheduleResult(
            parallel_groups=parallel_groups,
            metadata=metadata,
            filtering_stats=filtering_stats,
            cr_pairs_string=cr_pairs,
            qid_to_mux=self.qid_to_mux,
            mux_conflict_map=self.mux_conflict_map,
        )


def _split_pair(pair: str) -> tuple[str, str] | None:
    qubits = pair.split("-")
    return (qubits[0], qubits[1]) if len(qubits) == 2 else None


def _require_pairs(pairs: list[str], msg: str) -> None:
    if len(pairs) == 0:
        logger.error(msg)
        raise ValueError(msg)


def _pair_count_metadata(
    cr_pairs: list[str],
    parallel_groups: list[list[tuple[str, str]]],
    fast: list[str],
    slow: list[str],
) -> dict[str, Any]:
    return {
        "total_pairs": len(cr_pairs),
        "scheduled_pairs": sum(len(g) for g in parallel_groups),
        "fast_pairs": len(fast),
        "slow_pairs": len(slow),
        "num_groups": len(parallel_groups),
    }


def _log_schedule(
    parallel_groups: list[list[tuple[str, str]]], fast: list[str], slow: list[str]
) -> None:
    logger.info(
        "Generated schedule: %s pairs in %s groups",
        sum(len(g) for g in parallel_groups),
        len(parallel_groups),
    )
    logger.info("  Fast pairs (intra-MUX): %s, Slow pairs (inter-MUX): %s", len(fast), len(slow))
