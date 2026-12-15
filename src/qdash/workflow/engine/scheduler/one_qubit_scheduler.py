"""1-Qubit Calibration Scheduler for Workflow Engine.

This module provides scheduling for 1-qubit calibration based on physical
controller module constraints: one module accepts commands from one process at
a time.

Module Conflicts:
    The scheduler reads the physical modules (e.g. "Q73A", "R21B") of every
    MUX's ``ctrl``, ``read_out``, ``read_in`` and ``pump`` channels from the
    wiring. MUXes that share a module conflict. The conflict graph is colored
    into waves (stages) so that the MUXes of one stage share no module; a MUX
    without recognized modules runs in a stage of its own.

Box Labels:
    Module names ending with 'A' belong to Box A and with 'B' to Box B. A stage
    is labeled ``A`` or ``B`` when all its MUXes use only that box, else
    ``MIXED``. The label is informational; it does not constrain parallelism.

Standalone Qubits:
    A backend that declares no ``wiring.yaml`` may describe its hardware as a
    ``WiringIR`` instead. MUXes then follow the chip topology, and two MUXes
    conflict when qubits of both claim a common IR resource (their own or
    their MUX's); box labels come from the MUXes' ``A``/``B`` tags.

Standalone Qubits:
    Qubits that the chip topology lists in no MUX are standalone. The wiring
    maps only MUXes to hardware, so the resources a standalone qubit shares
    are unknown. They are scheduled conservatively: after every MUX stage, in
    a ``STANDALONE`` stage (or one step each), one qubit at a time.

Parallel Groups:
    Within each stage, qubits are grouped by MUX for parallel execution:
    - Qubits on different MUXes can run in parallel
    - Qubits on the same MUX run sequentially (due to hardware constraints)
    - The `parallel_groups` field contains these MUX-based groups

Example:
    Basic usage in a calibration flow:

    ```python
    from qdash.workflow.engine.scheduler import OneQubitScheduler

    scheduler = OneQubitScheduler(chip_id="64Qv3")

    # Generate schedule from qubit IDs
    schedule = scheduler.generate(qids=["0", "1", "2", "3", "16", "17"])

    # Access results with parallel groups
    for stage in schedule.stages:
        print(f"Stage {stage.box_type}: {len(stage.parallel_groups)} parallel groups")
        # Execute parallel groups concurrently
        for group in stage.parallel_groups:
            # Qubits within each group run sequentially
            for qid in group:
                calibrate_qubit(qid)
    ```
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from qdash.common.mux_mapping import (
    MuxMapping,
    MuxMappingError,
    canonical_qid,
    normalize_qid,
)
from qdash.plugin_sdk.wiring import channel_box_type
from qdash.workflow.engine.scheduler.cr_utils import build_qubit_to_mux_map
from qdash.workflow.engine.scheduler.one_qubit_grouping import (
    build_box_b_module_map,
    build_mux_box_map,
    build_mux_module_map,
    classify_qubits,
    group_by_local_slot,
    group_mixed_muxes_by_box_b,
    mux_ids_of,
    partition_muxes_by_conflict_map,
    partition_muxes_by_module_conflict,
    wiring_ir_mux_box_map,
    wiring_ir_mux_conflicts,
)
from qdash.workflow.engine.scheduler.one_qubit_types import (
    BOX_A,
    BOX_B,
    BOX_MIXED,
    BOX_STANDALONE,
    MuxBatchScheduleResult,
    MuxBatchStepInfo,
    OneQubitRound,
    OneQubitRoundScheduleResult,
    OneQubitScheduleResult,
    OneQubitStageInfo,
)
from qdash.workflow.engine.scheduler.wiring import (
    load_backend_wiring_ir,
    load_optional_wiring_config,
)

if TYPE_CHECKING:
    from pathlib import Path

    from qdash.plugin_sdk import WiringIR
    from qdash.workflow.engine.scheduler.one_qubit_plugins import (
        MuxOrderingStrategy,
        OrderingContext,
    )

logger = logging.getLogger(__name__)

# (box type, sorted MUX IDs, qubit IDs) of one box-conflict-free partition.
BoxPartition = tuple[str, list[int], list[str]]


@dataclass(frozen=True)
class _MuxResources:
    """What the wiring says about the MUX qubits of one schedule.

    ``wiring_config`` is None when no wiring file was read;
    ``ir_mux_conflicts`` is set only when a backend ``WiringIR`` stood in for it.
    """

    wiring_config: list[dict[str, Any]] | None
    mux_box_map: dict[int, set[str]]
    qid_to_mux: dict[str, int]
    ir_mux_conflicts: dict[int, set[int]] | None


@dataclass(frozen=True)
class _Targets:
    """Target qubits split by box type, with the wiring maps they were classified by.

    ``wired`` is True when wiring rows placed the MUX qubits. It is False when
    no wiring was read: the backend declares no wiring (MUX membership then
    comes from the chip topology alone and no hardware module is known), or
    the targets are all standalone, which never read the wiring.
    ``ir_mux_conflicts`` holds the MUX conflicts of a backend ``WiringIR``
    when the backend declares no wiring file but describes one; else None.
    """

    wiring_config: list[dict[str, Any]]
    wired: bool
    ir_mux_conflicts: dict[int, set[int]] | None
    mux_box_map: dict[int, set[str]]
    qid_to_mux: dict[str, int]
    muxed: list[str]  # box_a + box_b + mixed, in input order
    box_a: list[str]
    box_b: list[str]
    mixed: list[str]
    standalone: list[str]

    def count_metadata(self, total_qubits: int) -> dict[str, Any]:
        return {
            "total_qubits": total_qubits,
            "box_a_count": len(self.box_a),
            "box_b_count": len(self.box_b),
            "mixed_count": len(self.mixed),
            "standalone_count": len(self.standalone),
            "wired": self.wired,
        }


class OneQubitScheduler:
    """1-Qubit Calibration Scheduler.

    Generates scheduling for 1-qubit calibration operations: MUXes run in
    parallel within a stage unless they share a physical controller module.

    Example:
        ```python
        scheduler = OneQubitScheduler(chip_id="64Qv3")

        # Generate schedule for specific qubits
        schedule = scheduler.generate(qids=["0", "1", "2", "3"])

        # Access stages
        for stage in schedule.stages:
            print(f"Box {stage.box_type}: {stage.qids}")

        # Check metadata
        print(f"Box A qubits: {schedule.metadata['box_a_count']}")
        print(f"Box B qubits: {schedule.metadata['box_b_count']}")
        ```
    """

    def __init__(
        self,
        chip_id: str,
        wiring_config_path: str | Path | None = None,
        mux_mapping: MuxMapping | None = None,
        *,
        backend_name: str | None = None,
    ) -> None:
        """Initialize 1-qubit scheduler.

        Args:
            chip_id: Chip ID (e.g., "64Qv3", "144Qv2")
            wiring_config_path: Path to wiring.yaml configuration file.
                If None, uses the wiring file ``backend_name`` declares; a
                backend that declares none (database-only) schedules MUXes by
                the chip topology without hardware module constraints.
            mux_mapping: MUX membership resolved from the chip topology. If None,
                the legacy convention applies (MUX N owns qubits 4N..4N+3).
            backend_name: Backend whose wiring file applies when
                ``wiring_config_path`` is None; the default backend if None.
        """
        self.chip_id = chip_id
        self.wiring_config_path = wiring_config_path
        self.backend_name = backend_name
        self.mux_mapping = mux_mapping if mux_mapping is not None else MuxMapping.legacy()
        self._wiring_config: list[dict[str, Any]] | None = None
        # False once the backend is found to declare no wiring file.
        self._wiring_declared = True
        self._mux_box_map: dict[int, set[str]] | None = None
        self._qid_to_mux: dict[str, int] | None = None
        self._box_b_module_to_muxes: dict[str, list[int]] | None = None
        self._mux_module_map: dict[int, set[str]] | None = None
        # The backend's WiringIR, read only when it declares no wiring file.
        self._wiring_ir: WiringIR | None = None
        self._wiring_ir_loaded = False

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

    def _load_backend_wiring_ir(self) -> WiringIR | None:
        """The backend's ``WiringIR`` of the chip (cached per instance)."""
        if not self._wiring_ir_loaded:
            self._wiring_ir = load_backend_wiring_ir(self.chip_id, backend_name=self.backend_name)
            self._wiring_ir_loaded = True
        return self._wiring_ir

    @staticmethod
    def _extract_box_type(module_name: str) -> str | None:
        """``"A"`` or ``"B"`` from a module name such as ``"Q73A-1"``, else None."""
        return channel_box_type(module_name)

    def _build_mux_box_map(self, wiring_config: list[dict[str, Any]]) -> dict[int, set[str]]:
        """MUX ID -> box types it uses (cached per instance)."""
        if self._mux_box_map is None:
            self._mux_box_map = build_mux_box_map(wiring_config)
        return self._mux_box_map

    def _build_qubit_to_mux_map(self, wiring_config: list[dict[str, Any]]) -> dict[str, int]:
        """Qubit ID -> MUX ID for the wired MUXes (cached per instance).

        Membership comes from ``mux_mapping`` (the chip topology); wiring rows
        are joined by MUX ID. Wired MUXes the topology does not define have no
        qubits.

        Raises:
            MuxMappingError: If a member slot has no control port in the wiring
        """
        if self._qid_to_mux is None:
            self._qid_to_mux = build_qubit_to_mux_map(wiring_config, self.mux_mapping)
        return self._qid_to_mux

    def _build_box_b_module_map(self, wiring_config: list[dict[str, Any]]) -> dict[str, list[int]]:
        """Box B module -> MUX IDs using it (cached per instance)."""
        if self._box_b_module_to_muxes is None:
            self._box_b_module_to_muxes = build_box_b_module_map(wiring_config)
        return self._box_b_module_to_muxes

    def _build_mux_module_map(self, wiring_config: list[dict[str, Any]]) -> dict[int, set[str]]:
        """MUX ID -> physical modules it uses (cached per instance)."""
        if self._mux_module_map is None:
            self._mux_module_map = build_mux_module_map(wiring_config)
        return self._mux_module_map

    def _group_mixed_muxes_by_box_b(
        self,
        mixed_mux_ids: list[int],
        box_b_module_map: dict[str, list[int]],
    ) -> list[list[int]]:
        """Sequential groups of MIXED MUXes; see :func:`group_mixed_muxes_by_box_b`."""
        return group_mixed_muxes_by_box_b(mixed_mux_ids, box_b_module_map)

    def _grid_size(self) -> int:
        """Side length of the chip's qubit grid, from its topology when it has one.

        The chip-ID heuristic only serves legacy chips without a topology.
        """
        topology_id = self.mux_mapping.topology_id
        if topology_id is not None and topology_id != "":
            from qdash.common.config.topology import load_topology

            try:
                return load_topology(topology_id).grid_size
            except FileNotFoundError:
                logger.warning(
                    "Topology %s not found, falling back to chip-ID grid size", topology_id
                )
        return 12 if "144" in self.chip_id else 8

    def _ordering_context(self, qid_to_mux: dict[str, int]) -> OrderingContext:
        from qdash.workflow.engine.scheduler.one_qubit_plugins import OrderingContext

        grid_size = self._grid_size()
        return OrderingContext(
            chip_id=self.chip_id,
            grid_size=grid_size,
            mux_grid_size=grid_size // 2,
            qid_to_mux=qid_to_mux,
            mux_mapping=self.mux_mapping,
        )

    def _group_qids_by_mux(
        self,
        qids: list[str],
        qid_to_mux: dict[str, int],
        ordering_strategy: MuxOrderingStrategy | None = None,
    ) -> list[list[str]]:
        """Group qubits by MUX, sorted by MUX ID.

        Qubits on different MUXes run in parallel; qubits of one MUX run in
        order, by ``ordering_strategy`` or else by local slot.
        """
        mux_groups: dict[int, list[str]] = {}
        for qid in qids:
            mux_id = qid_to_mux.get(qid)
            if mux_id is None:
                mux_id = self.mux_mapping.mux_of(qid)
            mux_groups.setdefault(mux_id, []).append(qid)

        if ordering_strategy is not None:
            context = self._ordering_context(qid_to_mux)
            for mux_id, mux_qids in mux_groups.items():
                mux_groups[mux_id] = ordering_strategy.order_qids_in_mux(mux_id, mux_qids, context)
        else:
            for mux_id, mux_qids in mux_groups.items():
                mux_groups[mux_id] = sorted(mux_qids, key=self.mux_mapping.slot_of)

        return [mux_groups[mux_id] for mux_id in sorted(mux_groups)]

    def _split_standalone(self, qids: list[str]) -> tuple[list[str], list[str]]:
        """Split ``qids`` into multiplexed and standalone qubits.

        Accepted aliases are normalized first (``"Q07"`` becomes ``"7"``, the
        form the MUX mapping and the wiring use), and duplicates are dropped.
        Order is kept for multiplexed qubits; standalone qubits come back in
        ascending ID order.

        Raises:
            MuxMappingError: If a qubit is not defined by the chip topology
        """
        unknown = [qid for qid in qids if not self.mux_mapping.is_known(qid)]
        if unknown:
            topology_id = self.mux_mapping.topology_id
            suffix = f" {topology_id}" if topology_id is not None and topology_id != "" else ""
            raise MuxMappingError(f"Qubits {unknown} are not defined by the chip topology{suffix}")
        qids = list(dict.fromkeys(normalize_qid(qid) for qid in qids))
        muxed = [qid for qid in qids if self.mux_mapping.find_mux(qid) is not None]
        standalone = sorted(
            {qid for qid in qids if self.mux_mapping.find_mux(qid) is None}, key=int
        )
        return muxed, standalone

    def _load_mux_resources(self, muxed_qids: list[str]) -> _MuxResources:
        """Wiring, MUX box map, qubit -> MUX map and any ``WiringIR`` MUX conflicts.

        A run of only standalone qubits does not read the wiring: it maps no
        hardware for them. When the backend declares no wiring file, every MUX
        qubit maps to its topology MUX, and the backend's ``WiringIR`` (if it
        describes one) gives the MUX conflicts and box tags; without one no
        box or conflict is known.
        """
        if not muxed_qids:
            return _MuxResources(None, {}, {}, None)
        wiring_config = self._load_optional_wiring_config()
        if wiring_config is None:
            qid_to_mux = {qid: self.mux_mapping.mux_of(qid) for qid in muxed_qids}
            wiring_ir = self._load_backend_wiring_ir()
            if wiring_ir is None:
                logger.info(
                    "Backend declares no wiring for chip %s; MUXes follow %s without "
                    "hardware module constraints",
                    self.chip_id,
                    self.mux_mapping.label(),
                )
                return _MuxResources(None, {}, qid_to_mux, None)
            logger.info(
                "Backend declares no wiring file for chip %s; MUXes follow %s with "
                "conflicts from the backend's WiringIR",
                self.chip_id,
                self.mux_mapping.label(),
            )
            return _MuxResources(
                None,
                wiring_ir_mux_box_map(wiring_ir),
                qid_to_mux,
                wiring_ir_mux_conflicts(wiring_ir, muxed_qids, qid_to_mux),
            )
        qid_to_mux = self._build_qubit_to_mux_map(wiring_config)
        if not self.mux_mapping.unbounded:
            # A targeted MUX of the topology without a wiring row has no hardware:
            # fail instead of silently scheduling none of its qubits. Legacy chips
            # keep their historical behavior of skipping MUXes outside the wiring.
            unwired = sorted(
                {self.mux_mapping.mux_of(qid) for qid in muxed_qids if qid not in qid_to_mux}
            )
            if unwired:
                raise MuxMappingError(
                    f"MUXes {unwired} of {self.mux_mapping.label()} have no row in the "
                    f"wiring of chip {self.chip_id}; add them to wiring.yaml or leave them "
                    "out of the targets"
                )
        return _MuxResources(
            wiring_config, self._build_mux_box_map(wiring_config), qid_to_mux, None
        )

    def _prepare_targets(self, qids: list[str]) -> _Targets:
        """Validate ``qids``, load the wiring they need and classify them by box.

        Raises:
            ValueError: If ``qids`` is empty
            MuxMappingError: If a qubit or its MUX is unknown or unwired
        """
        if len(qids) == 0:
            msg = "No qubits provided"
            raise ValueError(msg)
        muxed_qids, standalone_qids = self._split_standalone(qids)
        resources = self._load_mux_resources(muxed_qids)
        wiring_config = resources.wiring_config
        mux_box_map = resources.mux_box_map
        qid_to_mux = resources.qid_to_mux
        if wiring_config is None and not mux_box_map:
            # No box is known (no wiring read, or a WiringIR without box tags):
            # every MUX qubit is MIXED; skip the per-qubit "no detected box
            # types" warnings of classify_qubits.
            box_a, box_b, mixed = [], [], list(muxed_qids)
        else:
            box_a, box_b, mixed = classify_qubits(muxed_qids, qid_to_mux, mux_box_map)
        return _Targets(
            wiring_config=wiring_config if wiring_config is not None else [],
            wired=wiring_config is not None,
            ir_mux_conflicts=resources.ir_mux_conflicts,
            mux_box_map=mux_box_map,
            qid_to_mux=qid_to_mux,
            muxed=muxed_qids,
            box_a=box_a,
            box_b=box_b,
            mixed=mixed,
            standalone=standalone_qids,
        )

    def _box_partitions(self, targets: _Targets) -> list[BoxPartition]:
        """MUX-qubit partitions (waves) in execution order.

        MUXes of one wave share no physical controller module (``ctrl``,
        ``read_out``, ``read_in`` or ``pump``), so a wave may mix Box A, Box B
        and MIXED MUXes; see :func:`partition_muxes_by_module_conflict`. A wave
        is labeled ``A`` or ``B`` when all its MUXes use only that box, else
        ``MIXED``. Qubits keep their input order; qubits without a wired MUX
        are in no partition. Without a wiring file, a backend ``WiringIR``
        splits MUXes whose qubits claim a common resource (see
        :func:`partition_muxes_by_conflict_map`); without either no module is
        shared, so all MUXes form one ``MIXED`` wave.
        """
        qid_to_mux = targets.qid_to_mux
        wired_qids = [qid for qid in targets.muxed if qid in qid_to_mux]
        if not wired_qids:
            return []
        mux_ids = mux_ids_of(wired_qids, qid_to_mux)
        if targets.wired:
            waves = partition_muxes_by_module_conflict(
                mux_ids, self._build_mux_module_map(targets.wiring_config)
            )
        elif targets.ir_mux_conflicts is not None:
            waves = partition_muxes_by_conflict_map(mux_ids, targets.ir_mux_conflicts)
        else:
            waves = [mux_ids]
        partitions: list[BoxPartition] = []
        for wave in waves:
            wave_set = set(wave)
            box_type = self._wave_box_type(wave, targets.mux_box_map)
            wave_qids = [qid for qid in wired_qids if qid_to_mux[qid] in wave_set]
            partitions.append((box_type, wave, wave_qids))
        logger.info(
            "  Module-conflict waves: %s",
            [f"{box_type}:{mux_ids}" for box_type, mux_ids, _ in partitions],
        )
        return partitions

    @staticmethod
    def _wave_box_type(wave: list[int], mux_box_map: dict[int, set[str]]) -> str:
        """``A`` or ``B`` when every MUX uses only that box, else ``MIXED``.

        A MUX with no recognized box counts as MIXED, so it never lets a wave
        pass as single-box.
        """
        for box_type in (BOX_A, BOX_B):
            if all(mux_box_map.get(mux_id) == {box_type} for mux_id in wave):
                return box_type
        return BOX_MIXED

    def _mux_ids_to_qids(
        self,
        mux_ids: list[int],
        exclude_qids: list[str] | None = None,
        standalone_qids: list[str] | None = None,
    ) -> list[str]:
        """Convert MUX IDs to qubit IDs, optionally excluding specified qubits.

        Members come from ``mux_mapping`` in local slot order. A MUX the
        mapping does not define is an error, never an arithmetic guess.
        ``standalone_qids`` are appended after the MUX members.

        Raises:
            ValueError: If no MUX IDs or standalone qubits are provided, a MUX is
                undefined, a ``standalone_qids`` entry is not standalone, or all
                qubits are excluded
        """
        standalone = [str(qid) for qid in standalone_qids or []]
        if len(mux_ids) == 0 and not standalone:
            msg = "No MUX IDs provided"
            raise ValueError(msg)
        not_standalone = [qid for qid in standalone if not self.mux_mapping.is_standalone(qid)]
        if not_standalone:
            raise MuxMappingError(
                f"Qubits {not_standalone} are not standalone qubits of the chip topology"
            )
        qids = self.mux_mapping.qids_for_muxes(mux_ids)
        qids += [qid for qid in dict.fromkeys(standalone) if qid not in qids]
        if exclude_qids is not None and len(exclude_qids) > 0:
            exclude_set = {canonical_qid(qid) for qid in exclude_qids}
            original_count = len(qids)
            qids = [qid for qid in qids if qid not in exclude_set]
            excluded_count = original_count - len(qids)
            if excluded_count > 0:
                logger.info("Excluded %s qubits from %s MUXes", excluded_count, len(mux_ids))
            if len(qids) == 0:
                msg = "All qubits were excluded"
                raise ValueError(msg)
        logger.info("Converting %s MUX IDs to %s qubit IDs", len(mux_ids), len(qids))
        return qids

    def generate(
        self,
        qids: list[str],
        ordering_strategy: MuxOrderingStrategy | None = None,
    ) -> OneQubitScheduleResult:
        """Generate 1-qubit execution schedule.

        Stages run in order: one per module-conflict wave (see
        :meth:`_box_partitions`), then standalone qubits. Within a stage, ``parallel_groups`` holds
        one group per MUX; groups run in parallel and the qubits of a group run
        in order (``ordering_strategy``, e.g. ``CheckerboardOrderingStrategy``,
        or local slot order when None).

        Raises:
            FileNotFoundError: If wiring configuration not found
            ValueError: If no valid qubits provided

        Example:
            ```python
            scheduler = OneQubitScheduler(chip_id="64Qv3")
            schedule = scheduler.generate(qids=["0", "1", "4", "5", "16", "17"])
            for stage in schedule.stages:
                for qid in stage.qids:
                    calibrate_qubit(qid)
            ```
        """
        logger.info("Generating 1-qubit schedule for chip_id=%s", self.chip_id)
        logger.info("  Input qubits: %s", qids)

        targets = self._prepare_targets(qids)
        logger.info("  Box A qubits: %s", targets.box_a)
        logger.info("  Box B qubits: %s", targets.box_b)
        logger.info("  Mixed qubits: %s", targets.mixed)

        stages = [
            OneQubitStageInfo(
                box_type=box_type,
                qids=part_qids,
                mux_ids=set(mux_ids),
                parallel_groups=self._group_qids_by_mux(
                    part_qids, targets.qid_to_mux, ordering_strategy
                ),
            )
            for box_type, mux_ids, part_qids in self._box_partitions(targets)
        ]

        # Standalone qubits have no known hardware mapping: run them last, one
        # at a time (a single sequential group).
        if targets.standalone:
            logger.info("  Standalone qubits: %s", targets.standalone)
            stages.append(
                OneQubitStageInfo(
                    box_type=BOX_STANDALONE,
                    qids=targets.standalone,
                    mux_ids=set(),
                    parallel_groups=[list(targets.standalone)],
                )
            )

        logger.info("Generated %s stages", len(stages))
        for i, stage in enumerate(stages, 1):
            logger.info(
                "  Stage %s (%s): %s qubits, %s parallel groups",
                i,
                stage.box_type,
                len(stage.qids),
                len(stage.parallel_groups),
            )

        metadata = targets.count_metadata(len(qids)) | {
            "num_stages": len(stages),
            "chip_id": self.chip_id,
        }
        return OneQubitScheduleResult(
            stages=stages,
            metadata=metadata,
            mux_box_map=targets.mux_box_map,
            qid_to_mux=targets.qid_to_mux,
        )

    def generate_from_mux(
        self,
        mux_ids: list[int],
        exclude_qids: list[str] | None = None,
        ordering_strategy: MuxOrderingStrategy | None = None,
        standalone_qids: list[str] | None = None,
    ) -> OneQubitScheduleResult:
        """Generate 1-qubit execution schedule from MUX IDs.

        Convenience method that converts MUX IDs to qubit IDs (members from
        the MUX mapping, minus ``exclude_qids``, plus ``standalone_qids``) and
        calls :meth:`generate`.

        Raises:
            FileNotFoundError: If wiring configuration not found
            ValueError: If no valid MUX IDs provided or all qubits excluded

        Example:
            ```python
            scheduler = OneQubitScheduler(chip_id="64Qv3")

            # Schedule MUXes 0, 1 but exclude qubits 2 and 5
            schedule = scheduler.generate_from_mux(mux_ids=[0, 1], exclude_qids=["2", "5"])
            # Results in qids: ["0", "1", "3", "4", "6", "7"]
            ```
        """
        qids = self._mux_ids_to_qids(mux_ids, exclude_qids, standalone_qids)
        return self.generate(qids=qids, ordering_strategy=ordering_strategy)

    def get_mux_info(self) -> dict[int, dict[str, Any]]:
        """MUX ID -> ``box_types``, ``qids`` (slot order) and ``box_label`` ("A", "B", "A+B").

        Useful for debugging and visualization.
        """
        wiring_config = self._load_wiring_config()
        mux_box_map = self._build_mux_box_map(wiring_config)
        qid_to_mux = self._build_qubit_to_mux_map(wiring_config)

        mux_to_qids: dict[int, list[str]] = {}
        for qid, mux_id in qid_to_mux.items():
            mux_to_qids.setdefault(mux_id, []).append(qid)

        result = {}
        for mux_id, box_types in mux_box_map.items():
            if len(box_types) == 1:
                label = next(iter(box_types))
            elif len(box_types) == 2:
                label = "A+B"
            else:
                label = "?"
            result[mux_id] = {
                "box_types": box_types,
                "qids": sorted(mux_to_qids.get(mux_id, []), key=self.mux_mapping.slot_of),
                "box_label": label,
            }
        return result

    def generate_rounds(
        self,
        qids: list[str],
        use_checkerboard: bool = True,
    ) -> OneQubitRoundScheduleResult:
        """Generate the rounds of a ``parallel_by_round`` 1-qubit schedule.

        A round is a set of qubits from different MUXes that run in parallel.
        Each qubit of a round runs the step's full task list, and every qubit
        of round N finishes before any qubit of round N+1 starts. Unlike
        `generate()`, where each MUX advances to its next qubit independently,
        MUXes wait for each other between rounds. A round is not a per-task
        barrier and does not synchronize pulse timing.

        Execution pattern (with checkerboard strategy), per module-conflict wave:
            Wave 0 (4 rounds):
                Round 0: [0, 6, 8, 14, 16, 22, ...] - in parallel
                Round 1: [1, 7, 9, 15, 17, 23, ...] - in parallel
                Round 2: [2, 4, 10, 12, 18, 20, ...] - in parallel
                Round 3: [3, 5, 11, 13, 19, 21, ...] - in parallel

            Wave 1 (4 rounds):
                Round 4-7: Similar pattern for the MUXes of the next wave

            Standalone qubits follow, one round each.

        Args:
            qids: List of qubit IDs to schedule
            use_checkerboard: If True, uses CheckerboardOrderingStrategy for
                frequency isolation. If False, uses natural order.

        Returns:
            OneQubitRoundScheduleResult containing rounds and metadata

        Raises:
            FileNotFoundError: If wiring configuration not found
            ValueError: If no valid qubits provided

        Example:
            ```python
            scheduler = OneQubitScheduler(chip_id="64Qv3")
            schedule = scheduler.generate_rounds(qids=[str(i) for i in range(64)])

            # Run the rounds one after another
            for round_ in schedule.rounds:
                # Run all qubits of the round in parallel; wait for all of them
                execute_parallel(round_.parallel_qids)
            ```
        """
        from qdash.workflow.engine.scheduler.one_qubit_plugins import (
            CheckerboardOrderingStrategy,
            DefaultOrderingStrategy,
        )

        logger.info("Generating 1-qubit rounds for chip_id=%s", self.chip_id)
        logger.info("  Input qubits: %s qubits", len(qids))
        logger.info("  Checkerboard: %s", use_checkerboard)

        targets = self._prepare_targets(qids)
        context = self._ordering_context(targets.qid_to_mux)
        strategy: MuxOrderingStrategy = (
            CheckerboardOrderingStrategy() if use_checkerboard else DefaultOrderingStrategy()
        )
        logger.info("  Box A qubits: %s", len(targets.box_a))
        logger.info("  Box B qubits: %s", len(targets.box_b))
        logger.info("  Mixed qubits: %s", len(targets.mixed))

        rounds: list[OneQubitRound] = []
        for box_type, mux_ids, part_qids in self._box_partitions(targets):
            for parallel_qids in strategy.generate_rounds(mux_ids, part_qids, context):
                rounds.append(
                    OneQubitRound(
                        round_index=len(rounds), box_type=box_type, parallel_qids=parallel_qids
                    )
                )
        # Standalone qubits have no known hardware mapping: one round each, last.
        for qid in targets.standalone:
            rounds.append(
                OneQubitRound(round_index=len(rounds), box_type=BOX_STANDALONE, parallel_qids=[qid])
            )

        logger.info("Generated %s rounds", len(rounds))
        for r in rounds:
            logger.info(
                "  Round %s (%s): %s qubits", r.round_index, r.box_type, len(r.parallel_qids)
            )

        metadata = targets.count_metadata(len(qids)) | {
            "num_rounds": len(rounds),
            "chip_id": self.chip_id,
            "use_checkerboard": use_checkerboard,
            "strategy": strategy.get_metadata()["strategy_name"],
        }
        return OneQubitRoundScheduleResult(
            rounds=rounds,
            metadata=metadata,
            mux_box_map=targets.mux_box_map,
            qid_to_mux=targets.qid_to_mux,
        )

    def generate_rounds_from_mux(
        self,
        mux_ids: list[int],
        exclude_qids: list[str] | None = None,
        use_checkerboard: bool = True,
        standalone_qids: list[str] | None = None,
    ) -> OneQubitRoundScheduleResult:
        """Generate the rounds of a ``parallel_by_round`` schedule from MUX IDs.

        Convenience method that converts MUX IDs to qubit IDs (see
        :meth:`generate_from_mux`) and calls :meth:`generate_rounds`.

        Raises:
            FileNotFoundError: If wiring configuration not found
            ValueError: If no valid MUX IDs provided or all qubits excluded
        """
        qids = self._mux_ids_to_qids(mux_ids, exclude_qids, standalone_qids)
        return self.generate_rounds(qids=qids, use_checkerboard=use_checkerboard)

    def generate_simultaneous_spectroscopy_batches(
        self,
        qids: list[str],
        mode: str = "local_index",
    ) -> MuxBatchScheduleResult:
        """Generate a schedule for simultaneous qubit spectroscopy.

        Supported modes:

        - ``local_index``: one step per local MUX slot across selected MUXes.
        - ``all``: one step containing all selected multiplexed qids.

        In both modes standalone qubits follow in steps of their own, one
        qubit per step, because their hardware sharing is unknown.

        The returned ``parallel_batches`` contains one batch per step so the
        step can be submitted as one simultaneous spectroscopy call. Wiring
        classification is returned in metadata for observability, but this
        simple mode does not split steps by A/B resource conflicts.

        Raises:
            FileNotFoundError: If wiring configuration not found
            ValueError: If no valid qubits provided or ``mode`` is unsupported
        """
        logger.info("Generating %s simultaneous spectroscopy schedule for %s", mode, self.chip_id)
        logger.info("  Input qubits: %s", qids)

        if mode not in {"local_index", "all"}:
            msg = f"Unsupported simultaneous spectroscopy schedule mode: {mode}"
            raise ValueError(msg)

        targets = self._prepare_targets(qids)
        sorted_qids = sorted([*targets.box_a, *targets.box_b, *targets.mixed], key=int)
        steps: list[MuxBatchStepInfo] = []
        if not sorted_qids:
            pass
        elif mode == "all":
            steps = [MuxBatchStepInfo(step_index=0, box_type="ALL", parallel_batches=[sorted_qids])]
        else:
            # One step per local slot: the same slot of every MUX runs together.
            steps = [
                MuxBatchStepInfo(
                    step_index=step_index, box_type="LOCAL_INDEX", parallel_batches=[step]
                )
                for step_index, step in enumerate(
                    group_by_local_slot(sorted_qids, self.mux_mapping.slot_of)
                )
                if step
            ]

        next_index = steps[-1].step_index + 1 if steps else 0
        for offset, qid in enumerate(targets.standalone):
            steps.append(
                MuxBatchStepInfo(
                    step_index=next_index + offset,
                    box_type=BOX_STANDALONE,
                    parallel_batches=[[qid]],
                )
            )

        metadata = targets.count_metadata(len(qids)) | {
            "num_steps": len(steps),
            "num_batches": sum(len(step.parallel_batches) for step in steps),
            "chip_id": self.chip_id,
            "strategy": f"simultaneous_spectroscopy_{mode}",
            "schedule_mode": mode,
        }
        return MuxBatchScheduleResult(
            steps=steps,
            metadata=metadata,
            mux_box_map=targets.mux_box_map,
            qid_to_mux=targets.qid_to_mux,
        )

    def generate_simultaneous_spectroscopy_batches_from_mux(
        self,
        mux_ids: list[int],
        exclude_qids: list[str] | None = None,
        mode: str = "local_index",
        standalone_qids: list[str] | None = None,
    ) -> MuxBatchScheduleResult:
        """Generate simultaneous spectroscopy MUX-batch schedule from MUX IDs."""
        qids = self._mux_ids_to_qids(mux_ids, exclude_qids, standalone_qids)
        return self.generate_simultaneous_spectroscopy_batches(qids=qids, mode=mode)
