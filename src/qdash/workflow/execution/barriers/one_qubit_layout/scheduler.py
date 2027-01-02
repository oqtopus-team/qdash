"""Hardware layout of the one-qubit steps that batch the hardware themselves.

``OneQubitScheduler`` groups a step's qubits for the two hardware execution modes:
:meth:`~OneQubitScheduler.generate_parallel_batch` for ``parallel_batch`` and
:meth:`~OneQubitScheduler.generate_simultaneous_spectroscopy_batches` for
``simultaneous_spectroscopy``.

Conflicts:
    The scheduler reads the channels (``ctrl``, ``read_out``, ``read_in`` and ``pump``) of
    every MUX from the wiring. A ``<box ID>:<port>`` channel conflicts on its port, any other
    (e.g. ``"Q73A-1"``) on its physical module. The conflict graph is colored into waves
    (stages) whose MUXes share none of them; a MUX without recognized channels runs in a stage
    of its own.

Box Labels:
    Module names ending with 'A' belong to Box A and with 'B' to Box B. A stage is labeled
    ``A`` or ``B`` when all its MUXes use only that box, else ``MIXED``. The label is
    informational; it does not constrain parallelism.

Backends Without Wiring:
    A backend that declares no ``wiring.yaml`` may describe its hardware as a ``WiringIR``
    instead. MUXes then follow the chip topology, and two MUXes conflict when qubits of both
    claim a common IR resource (their own or their MUX's); box labels come from the MUXes'
    ``A``/``B`` tags.

Standalone Qubits:
    Qubits that the chip topology lists in no MUX are standalone. The wiring maps only MUXes to
    hardware, so the resources a standalone qubit shares are unknown. They run after every MUX
    stage.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from qdash.common.mux_mapping import MuxMapping
from qdash.workflow.execution.barriers.one_qubit_layout.grouping import (
    box_atomic_blocks,
    build_mux_port_map,
    group_by_local_slot,
    mux_ids_of,
    pack_blocks,
    partition_muxes_by_conflict_map,
    partition_muxes_by_module_conflict,
)
from qdash.workflow.execution.barriers.one_qubit_layout.targets import (
    OneQubitTargetResolver,
    Targets,
)
from qdash.workflow.execution.barriers.one_qubit_layout.types import (
    BOX_A,
    BOX_B,
    BOX_MIXED,
    BOX_STANDALONE,
    MuxBatchScheduleResult,
    MuxBatchStepInfo,
    ParallelBatchChunk,
    ParallelBatchScheduleResult,
    ParallelBatchStage,
)
from qdash.workflow.planning.wiring import WiringResourceCache, expand_mux_targets

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)

# (box type, sorted MUX IDs, qubit IDs) of one box-conflict-free partition.
BoxPartition = tuple[str, list[int], list[str]]


class OneQubitScheduler:
    """Groups one-qubit targets by the hardware they share; see the module docstring."""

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
        self.mux_mapping = mux_mapping if mux_mapping is not None else MuxMapping.legacy()
        self._wiring = WiringResourceCache(chip_id, wiring_config_path, backend_name)
        self._targets = OneQubitTargetResolver(chip_id, self.mux_mapping, self._wiring)

    def _group_qids_by_mux(self, qids: list[str], qid_to_mux: dict[str, int]) -> list[list[str]]:
        """Group qubits by MUX, sorted by MUX ID; the qubits of one MUX by local slot."""
        mux_groups: dict[int, list[str]] = {}
        for qid in qids:
            mux_id = qid_to_mux.get(qid)
            if mux_id is None:
                mux_id = self.mux_mapping.mux_of(qid)
            mux_groups.setdefault(mux_id, []).append(qid)
        return [
            sorted(mux_groups[mux_id], key=self.mux_mapping.slot_of)
            for mux_id in sorted(mux_groups)
        ]

    def _box_partitions(self, targets: Targets) -> list[BoxPartition]:
        """MUX-qubit partitions (waves) in execution order.

        MUXes of one wave share no port or physical controller module (``ctrl``,
        ``read_out``, ``read_in`` or ``pump``), so a wave may mix Box A, Box B and MIXED MUXes;
        see :func:`partition_muxes_by_module_conflict`. A ``<box ID>:<port>`` channel
        conflicts only on its port, so MUXes on different ports of one box share a wave (see
        :func:`build_mux_port_map`); other channels conflict by module. A wave is labeled
        ``A`` or ``B`` when all its MUXes use only that box, else ``MIXED``. Qubits keep their
        input order; qubits without a wired MUX are in no partition. Without a wiring file, a
        backend ``WiringIR`` splits MUXes whose qubits claim a common resource (see
        :func:`partition_muxes_by_conflict_map`); without either no hardware is shared, so all
        MUXes form one ``MIXED`` wave.
        """
        qid_to_mux = targets.qid_to_mux
        wired_qids = [qid for qid in targets.muxed if qid in qid_to_mux]
        if not wired_qids:
            return []
        mux_ids = mux_ids_of(wired_qids, qid_to_mux)
        if targets.wired:
            waves = partition_muxes_by_module_conflict(
                mux_ids, build_mux_port_map(targets.wiring_config)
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
            "  Port-conflict waves: %s",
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

    def generate_parallel_batch(
        self, qids: list[str], max_workers: int
    ) -> ParallelBatchScheduleResult:
        """Generate the stages and worker chunks of a ``parallel_batch`` schedule.

        Stages are port-level conflict waves (see :meth:`_box_partitions`). Within a
        stage, MUXes sharing a physical box or module form indivisible blocks
        (:func:`box_atomic_blocks`), so no box is driven by two worker processes, and
        the blocks are packed into ``min(blocks, max_workers)`` balanced chunks
        (:func:`pack_blocks`).
        Each chunk lists one qubit group per MUX, in local slot order.
        Standalone qubits follow in a ``STANDALONE`` stage of one chunk.

        Raises:
            FileNotFoundError: If wiring configuration not found
            ValueError: If no valid qubits are provided or ``max_workers`` is below 1
        """
        if max_workers < 1:
            msg = f"max_workers must be at least 1, got {max_workers}"
            raise ValueError(msg)
        targets = self._targets.prepare(qids)
        qid_to_mux = targets.qid_to_mux
        module_map = self._targets.mux_module_map(targets.wiring_config) if targets.wired else {}
        stages: list[ParallelBatchStage] = []
        for box_type, wave, wave_qids in self._box_partitions(targets):
            groups = {
                qid_to_mux[group[0]]: group
                for group in self._group_qids_by_mux(wave_qids, qid_to_mux)
            }
            chunks = [
                ParallelBatchChunk(
                    mux_ids=chunk,
                    boxes=sorted({box for mux_id in chunk for box in module_map.get(mux_id, ())}),
                    parallel_groups=[groups[mux_id] for mux_id in chunk],
                )
                for chunk in pack_blocks(box_atomic_blocks(wave, module_map), max_workers)
            ]
            stages.append(ParallelBatchStage(box_type=box_type, chunks=chunks))
        if targets.standalone:
            chunk = ParallelBatchChunk(
                mux_ids=[], boxes=[], parallel_groups=[list(targets.standalone)]
            )
            stages.append(ParallelBatchStage(box_type=BOX_STANDALONE, chunks=[chunk]))

        metadata = targets.count_metadata(len(qids)) | {
            "num_stages": len(stages),
            "num_chunks": sum(len(stage.chunks) for stage in stages),
            "max_workers": max_workers,
            "chip_id": self.chip_id,
        }
        return ParallelBatchScheduleResult(
            stages=stages, max_workers=max_workers, metadata=metadata, qid_to_mux=qid_to_mux
        )

    def generate_parallel_batch_from_mux(
        self,
        mux_ids: list[int],
        max_workers: int,
        exclude_qids: list[str] | None = None,
        standalone_qids: list[str] | None = None,
        allowed_qids: list[str] | None = None,
    ) -> ParallelBatchScheduleResult:
        """Generate a ``parallel_batch`` schedule from MUX IDs.

        Converts MUX IDs to qubit IDs (members from the MUX mapping, minus
        ``exclude_qids``, plus ``standalone_qids``), keeps only ``allowed_qids`` when
        given, so chunks are packed for the qubits that will run, and calls
        :meth:`generate_parallel_batch`. A filter that leaves no qubit gives a
        schedule without stages.
        """
        qids = expand_mux_targets(self.mux_mapping, mux_ids, exclude_qids, standalone_qids)
        if allowed_qids is not None:
            allowed = set(allowed_qids)
            qids = [qid for qid in qids if qid in allowed]
            if not qids:
                return ParallelBatchScheduleResult(
                    stages=[], max_workers=max_workers, metadata={}, qid_to_mux={}
                )
        return self.generate_parallel_batch(qids=qids, max_workers=max_workers)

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

        targets = self._targets.prepare(qids)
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
        qids = expand_mux_targets(self.mux_mapping, mux_ids, exclude_qids, standalone_qids)
        return self.generate_simultaneous_spectroscopy_batches(qids=qids, mode=mode)
