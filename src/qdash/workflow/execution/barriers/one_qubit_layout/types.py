"""Type definitions for 1-Qubit Calibration Scheduler.

Contains box type constants and dataclasses used by OneQubitScheduler
and related components.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from typing_extensions import override

from qdash.plugin_sdk.wiring import BOX_A, BOX_B

__all__ = [
    "BOX_A",
    "BOX_B",
    "BOX_MIXED",
    "BOX_STANDALONE",
    "MuxBatchScheduleResult",
    "MuxBatchStepInfo",
    "ParallelBatchChunk",
    "ParallelBatchScheduleResult",
    "ParallelBatchStage",
]

BOX_MIXED = "MIXED"  # Uses both A and B
# Qubits outside every MUX. The wiring only maps MUXes to hardware, so their
# physical resources are unknown and they run one at a time, after the MUX stages.
BOX_STANDALONE = "STANDALONE"


@dataclass
class MuxBatchStepInfo:
    """Information about one MUX-batch execution step.

    Each batch contains qids from one MUX and should be executed by one
    Experiment/session. Batches within the same step can run in parallel.

    Attributes:
        step_index: Index of this step in the full schedule
        box_type: Type of box ("A", "B", or "MIXED")
        parallel_batches: MUX-based qid batches that can run in parallel
    """

    step_index: int
    box_type: str
    parallel_batches: list[list[str]]

    @property
    def parallel_qids(self) -> list[str]:
        """Flattened qids in this step."""
        return [qid for batch in self.parallel_batches for qid in batch]

    @override
    def __repr__(self) -> str:
        """String representation."""
        return (
            f"MuxBatchStep({self.step_index}, {self.box_type}, "
            f"batches={len(self.parallel_batches)})"
        )


@dataclass
class MuxBatchScheduleResult:
    """Result object for MUX-batch scheduling.

    This result format is intended for simultaneous spectroscopy tasks where
    one experiment call handles all selected qids in one MUX.
    """

    steps: list[MuxBatchStepInfo]
    metadata: dict[str, Any]
    mux_box_map: dict[int, set[str]]
    qid_to_mux: dict[str, int]

    @property
    def total_steps(self) -> int:
        """Total number of MUX-batch steps."""
        return len(self.steps)

    @property
    def total_batches(self) -> int:
        """Total number of MUX batches across all steps."""
        return sum(len(step.parallel_batches) for step in self.steps)

    @override
    def __repr__(self) -> str:
        """String representation."""
        total_qubits = sum(len(step.parallel_qids) for step in self.steps)
        return (
            f"MuxBatchScheduleResult(qubits={total_qubits}, "
            f"batches={self.total_batches}, steps={len(self.steps)})"
        )


@dataclass
class ParallelBatchChunk:
    """MUXes that one ``parallel_batch`` worker process runs together.

    Attributes:
        mux_ids: Sorted MUX IDs of the chunk; MUXes sharing a box are never split
        boxes: Sorted physical boxes or modules the chunk's MUXes drive
        parallel_groups: One qubit group per MUX, in ``mux_ids`` order
    """

    mux_ids: list[int]
    boxes: list[str]
    parallel_groups: list[list[str]]


@dataclass
class ParallelBatchStage:
    """One ``parallel_batch`` stage: chunks that run at the same time.

    The MUXes of a stage share no port (or module, for channels without a
    port); the stages run one after another.
    """

    box_type: str
    chunks: list[ParallelBatchChunk]

    @property
    def qids(self) -> list[str]:
        """Every qubit of the stage, chunk by chunk."""
        return [qid for chunk in self.chunks for group in chunk.parallel_groups for qid in group]


@dataclass
class ParallelBatchScheduleResult:
    """Stages of box-atomic MUX chunks for ``parallel_batch``.

    Attributes:
        stages: Stages in execution order
        max_workers: The worker cap the chunks were packed for
        metadata: Statistics about the schedule
        qid_to_mux: Mapping from qubit ID to MUX ID
    """

    stages: list[ParallelBatchStage]
    max_workers: int
    metadata: dict[str, Any]
    qid_to_mux: dict[str, int]
