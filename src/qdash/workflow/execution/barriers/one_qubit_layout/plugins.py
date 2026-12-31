"""Plugin interfaces and implementations for 1-Qubit Scheduler.

This module provides a pluggable architecture for 1-qubit calibration scheduling,
allowing users to customize the ordering of qubits within MUX groups.

Architecture:
    - MuxOrderingStrategy: Base class for MUX-internal qubit ordering strategies
    - OrderingContext: Context object passed to ordering strategies

Example:
    ```python
    from qdash.workflow.execution.barriers.one_qubit_layout import OneQubitScheduler
    from qdash.workflow.execution.barriers.one_qubit_layout.plugins import (
        CheckerboardOrderingStrategy,
    )

    scheduler = OneQubitScheduler(chip_id="64Qv3")

    # Use checkerboard ordering for frequency isolation
    ordering = CheckerboardOrderingStrategy()
    schedule = scheduler.generate_from_mux(
        mux_ids=[0, 1, 2, 3],
        ordering_strategy=ordering,
    )
    ```
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, ClassVar

from typing_extensions import override

from qdash.common.mux_mapping import MuxMapping

logger = logging.getLogger(__name__)


@dataclass
class OrderingContext:
    """Context object passed to MUX ordering strategies.

    Attributes:
        chip_id: Chip identifier (e.g., "64Qv3")
        grid_size: Grid dimension (8 for 64-qubit, 12 for 144-qubit)
        mux_grid_size: MUX grid dimension (4 for 64-qubit, 6 for 144-qubit)
        qid_to_mux: Mapping from qubit ID to MUX ID
        mux_mapping: MUX membership with local slots from the chip topology.
            If None, the legacy convention applies (MUX N = qubits 4N..4N+3).
    """

    chip_id: str
    grid_size: int
    mux_grid_size: int
    qid_to_mux: dict[str, int] = field(default_factory=dict)
    mux_mapping: MuxMapping | None = None

    def slot_members(self, mux_id: int) -> dict[int, str]:
        """Local slot -> qubit ID for ``mux_id``."""
        mapping = self.mux_mapping if self.mux_mapping is not None else MuxMapping.legacy()
        return mapping.slots_of(mux_id)


def _ordered_slots(slots: dict[int, str], preferred: list[int]) -> list[int]:
    """``preferred`` slots first, then any further slots of a larger MUX."""
    return [slot for slot in preferred if slot in slots] + sorted(
        slot for slot in slots if slot not in preferred
    )


class MuxOrderingStrategy(ABC):
    """Base class for MUX-internal qubit ordering strategies.

    Ordering strategies determine the execution order of qubits within
    each MUX group for parallel execution.
    """

    @abstractmethod
    def order_qids_in_mux(
        self,
        mux_id: int,
        qids: list[str],
        context: OrderingContext,
    ) -> list[str]:
        """Order qubits within a single MUX.

        Args:
            mux_id: MUX identifier
            qids: List of qubit IDs in this MUX (subset of its members)
            context: Context object containing chip configuration

        Returns:
            Ordered list of qubit IDs for sequential execution within this MUX
        """

    @abstractmethod
    def get_metadata(self) -> dict[str, Any]:
        """Return strategy metadata.

        Returns:
            Dictionary containing strategy-specific metadata
        """

    @abstractmethod
    def generate_rounds(
        self,
        mux_ids: list[int],
        qids: list[str],
        context: OrderingContext,
    ) -> list[list[str]]:
        """Generate ``parallel_by_round`` rounds across the given MUXes.

        A round lists qubits from different MUXes that run in parallel; each
        runs the step's full task list before the next round starts.

        Args:
            mux_ids: List of MUX IDs to include
            qids: List of all qubit IDs
            context: Context object containing chip configuration

        Returns:
            List of rounds, where each round is a list of qubit IDs that run
            in parallel
        """

    @override
    def __repr__(self) -> str:
        """String representation of the strategy."""
        return f"{self.__class__.__name__}()"


# ============================================================================
# Concrete Ordering Strategy Implementations
# ============================================================================


class DefaultOrderingStrategy(MuxOrderingStrategy):
    """Default ordering strategy - qubits in local slot order [0, 1, 2, 3].

    This is the simplest strategy that keeps the MUX's slot order. With the
    legacy mapping this is the natural qubit ID order.

    Example:
        ```python
        strategy = DefaultOrderingStrategy()
        # MUX 0: [0, 1, 2, 3] -> [0, 1, 2, 3]
        # MUX 1: [4, 5, 6, 7] -> [4, 5, 6, 7]
        ```
    """

    @override
    def order_qids_in_mux(
        self,
        mux_id: int,
        qids: list[str],
        context: OrderingContext,
    ) -> list[str]:
        """Return qubits in local slot order."""
        slot_of = {qid: slot for slot, qid in context.slot_members(mux_id).items()}
        return sorted(qids, key=lambda qid: (slot_of.get(qid, len(slot_of)), int(qid)))

    @override
    def get_metadata(self) -> dict[str, Any]:
        """Return strategy metadata."""
        return {
            "strategy_name": "default",
            "description": "Natural qubit ID order",
        }

    @override
    def generate_rounds(
        self,
        mux_ids: list[int],
        qids: list[str],
        context: OrderingContext,
    ) -> list[list[str]]:
        """Generate rounds in local slot order: round N holds slot N of every MUX.

        Example:
            For MUXes [0, 1] on the legacy layout: [0, 4], [1, 5], [2, 6], [3, 7]

        Args:
            mux_ids: List of MUX IDs to include
            qids: List of all qubit IDs
            context: Context object

        Returns:
            One non-empty round per occupied local slot (up to 4 for 2x2 MUXes)
        """
        qid_set = set(qids)
        rounds: dict[int, list[str]] = {}

        for mux_id in sorted(mux_ids):
            for slot, target_qid in sorted(context.slot_members(mux_id).items()):
                if target_qid in qid_set:
                    rounds.setdefault(slot, []).append(target_qid)

        return [rounds[slot] for slot in sorted(rounds)]

    @override
    def __repr__(self) -> str:
        """String representation."""
        return "DefaultOrderingStrategy()"


class CheckerboardOrderingStrategy(MuxOrderingStrategy):
    """Checkerboard ordering strategy for frequency isolation.

    This strategy orders qubits within each MUX such that when all MUXes
    execute in parallel, adjacent qubits (which have similar frequencies)
    are never calibrated simultaneously.

    MUX internal layout (2x2, by local slot):
        slot0 slot1
        slot2 slot3

    Ordering pattern (slots come from the chip topology's MUX mapping):
        - Even MUX (mux_id % 2 == 0): [0, 1, 2, 3] slot order
        - Odd MUX (mux_id % 2 == 1): [2, 3, 0, 1] slot order

    This creates a chip-wide checkerboard pattern where each round
    calibrates qubits that are spatially and frequency-separated.

    Example:
        ```python
        strategy = CheckerboardOrderingStrategy()

        # MUX 0 (even): offsets [0, 1, 2, 3] -> qids [0, 1, 2, 3]
        # MUX 1 (odd):  offsets [2, 3, 0, 1] -> qids [6, 7, 4, 5]
        # MUX 2 (even): offsets [0, 1, 2, 3] -> qids [8, 9, 10, 11]
        # MUX 3 (odd):  offsets [2, 3, 0, 1] -> qids [14, 15, 12, 13]

        # Round 1: qids 0, 6, 8, 14, ... (checkerboard pattern)
        # Round 2: qids 1, 7, 9, 15, ...
        # Round 3: qids 2, 4, 10, 12, ...
        # Round 4: qids 3, 5, 11, 13, ...
        ```
    """

    # Offset order for even MUXes: [0, 1, 2, 3]
    EVEN_MUX_ORDER: ClassVar[list[int]] = [0, 1, 2, 3]
    # Offset order for odd MUXes: [2, 3, 0, 1]
    ODD_MUX_ORDER: ClassVar[list[int]] = [2, 3, 0, 1]

    @override
    def order_qids_in_mux(
        self,
        mux_id: int,
        qids: list[str],
        context: OrderingContext,
    ) -> list[str]:
        """Order qubits for checkerboard pattern."""
        # Determine which slot order to use
        offset_order = self.EVEN_MUX_ORDER if mux_id % 2 == 0 else self.ODD_MUX_ORDER

        slots = context.slot_members(mux_id)
        qid_set = set(qids)
        return [
            slots[slot] for slot in _ordered_slots(slots, offset_order) if slots[slot] in qid_set
        ]

    @override
    def get_metadata(self) -> dict[str, Any]:
        """Return strategy metadata."""
        return {
            "strategy_name": "checkerboard",
            "description": "Frequency-aware checkerboard ordering",
            "even_mux_order": self.EVEN_MUX_ORDER,
            "odd_mux_order": self.ODD_MUX_ORDER,
        }

    @override
    def __repr__(self) -> str:
        """String representation."""
        return "CheckerboardOrderingStrategy()"

    @override
    def generate_rounds(
        self,
        mux_ids: list[int],
        qids: list[str],
        context: OrderingContext,
    ) -> list[list[str]]:
        """Generate checkerboard rounds across the given MUXes.

        Instead of ordering qubits within each MUX for sequential execution,
        this method generates up to 4 rounds where each round contains qubits
        from all participating MUXes that run in parallel.

        Args:
            mux_ids: List of MUX IDs to include
            qids: List of all qubit IDs (subset to be scheduled)
            context: Context object containing chip configuration

        Returns:
            Up to 4 rounds, where each round contains the qubit IDs that run
            in parallel across all MUXes in a checkerboard pattern.

        Example:
            For MUXes [0, 1, 2, 3]:
            - Round 0: [0, 6, 8, 14]  (checkerboard: non-adjacent)
            - Round 1: [1, 7, 9, 15]
            - Round 2: [2, 4, 10, 12]
            - Round 3: [3, 5, 11, 13]
        """
        qid_set = set(qids)
        rounds: dict[int, list[str]] = {}

        for mux_id in sorted(mux_ids):
            slots = context.slot_members(mux_id)

            # Determine slot order for this MUX
            offset_order = self.EVEN_MUX_ORDER if mux_id % 2 == 0 else self.ODD_MUX_ORDER

            # The round is the slot's position in the parity order, so a MUX that lacks a
            # slot leaves that round empty instead of shifting its later slots forward.
            # Slots beyond the 2x2 order of a larger MUX follow in slot order.
            for slot in _ordered_slots(slots, offset_order):
                target_qid = slots[slot]
                if target_qid in qid_set:
                    round_idx = offset_order.index(slot) if slot in offset_order else slot
                    rounds.setdefault(round_idx, []).append(target_qid)

        # Empty rounds are never created
        return [rounds[round_idx] for round_idx in sorted(rounds)]
