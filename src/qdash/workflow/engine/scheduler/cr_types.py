"""Result and MUX-context types of the CR scheduler."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from typing_extensions import override

from qdash.workflow.engine.scheduler.cr_utils import (
    convert_to_parallel_groups,
    group_cr_pairs_by_conflict,
    split_fast_slow_pairs,
)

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


@dataclass(frozen=True)
class MuxContext:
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


def pair_count_metadata(
    cr_pairs: list[str],
    parallel_groups: list[list[tuple[str, str]]],
    fast: list[str],
    slow: list[str],
) -> dict[str, Any]:
    """Pair and group counts of a CR schedule, for its metadata."""
    return {
        "total_pairs": len(cr_pairs),
        "scheduled_pairs": sum(len(g) for g in parallel_groups),
        "fast_pairs": len(fast),
        "slow_pairs": len(slow),
        "num_groups": len(parallel_groups),
    }


def log_schedule(
    parallel_groups: list[list[tuple[str, str]]], fast: list[str], slow: list[str]
) -> None:
    """Log the size of a generated CR schedule."""
    logger.info(
        "Generated schedule: %s pairs in %s groups",
        sum(len(g) for g in parallel_groups),
        len(parallel_groups),
    )
    logger.info("  Fast pairs (intra-MUX): %s, Slow pairs (inter-MUX): %s", len(fast), len(slow))
