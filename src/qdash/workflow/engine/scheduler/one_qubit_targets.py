"""Target qubits of a 1-qubit schedule and what the wiring says about them.

``OneQubitTargetResolver`` validates target qubits against the chip topology, splits off
standalone qubits, and classifies the MUX qubits by box from the wiring rows, or from the
backend's ``WiringIR`` when the backend declares no wiring file.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from qdash.common.mux_mapping import MuxMappingError, canonical_qid, normalize_qid
from qdash.workflow.engine.scheduler.cr_utils import build_qubit_to_mux_map
from qdash.workflow.engine.scheduler.one_qubit_grouping import (
    build_mux_box_map,
    build_mux_module_map,
    classify_qubits,
    wiring_ir_mux_box_map,
    wiring_ir_mux_conflicts,
)

if TYPE_CHECKING:
    from qdash.common.mux_mapping import MuxMapping
    from qdash.workflow.engine.scheduler.wiring import WiringResourceCache

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MuxResources:
    """What the wiring says about the MUX qubits of one schedule.

    ``wiring_config`` is None when no wiring file was read;
    ``ir_mux_conflicts`` is set only when a backend ``WiringIR`` stood in for it.
    """

    wiring_config: list[dict[str, Any]] | None
    mux_box_map: dict[int, set[str]]
    qid_to_mux: dict[str, int]
    ir_mux_conflicts: dict[int, set[int]] | None


@dataclass(frozen=True)
class Targets:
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


class OneQubitTargetResolver:
    """Resolve target qubits against the chip topology and its wiring (cached per instance)."""

    def __init__(self, chip_id: str, mux_mapping: MuxMapping, wiring: WiringResourceCache) -> None:
        self.chip_id = chip_id
        self.mux_mapping = mux_mapping
        self.wiring = wiring
        self._mux_box_map: dict[int, set[str]] | None = None
        self._qid_to_mux: dict[str, int] | None = None
        self._mux_module_map: dict[int, set[str]] | None = None

    def optional_wiring_rows(self) -> list[dict[str, Any]] | None:
        """Wiring rows, or None when the backend declares no wiring file."""
        rows = self.wiring.rows()
        return rows if self.wiring.declared else None

    def mux_box_map(self, wiring_config: list[dict[str, Any]]) -> dict[int, set[str]]:
        """MUX ID -> box types it uses."""
        if self._mux_box_map is None:
            self._mux_box_map = build_mux_box_map(wiring_config)
        return self._mux_box_map

    def qubit_to_mux_map(self, wiring_config: list[dict[str, Any]]) -> dict[str, int]:
        """Qubit ID -> MUX ID for the wired MUXes.

        Membership comes from ``mux_mapping`` (the chip topology); wiring rows
        are joined by MUX ID. Wired MUXes the topology does not define have no
        qubits.

        Raises:
            MuxMappingError: If a member slot has no control port in the wiring
        """
        if self._qid_to_mux is None:
            self._qid_to_mux = build_qubit_to_mux_map(wiring_config, self.mux_mapping)
        return self._qid_to_mux

    def mux_module_map(self, wiring_config: list[dict[str, Any]]) -> dict[int, set[str]]:
        """MUX ID -> physical modules it uses."""
        if self._mux_module_map is None:
            self._mux_module_map = build_mux_module_map(wiring_config)
        return self._mux_module_map

    def split_standalone(self, qids: list[str]) -> tuple[list[str], list[str]]:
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

    def load_mux_resources(self, muxed_qids: list[str]) -> MuxResources:
        """Wiring, MUX box map, qubit -> MUX map and any ``WiringIR`` MUX conflicts.

        A run of only standalone qubits does not read the wiring: it maps no
        hardware for them. When the backend declares no wiring file, every MUX
        qubit maps to its topology MUX, and the backend's ``WiringIR`` (if it
        describes one) gives the MUX conflicts and box tags; without one no
        box or conflict is known.
        """
        if not muxed_qids:
            return MuxResources(None, {}, {}, None)
        wiring_config = self.optional_wiring_rows()
        if wiring_config is None:
            qid_to_mux = {qid: self.mux_mapping.mux_of(qid) for qid in muxed_qids}
            wiring_ir = self.wiring.wiring_ir()
            if wiring_ir is None:
                logger.info(
                    "Backend declares no wiring for chip %s; MUXes follow %s without "
                    "hardware module constraints",
                    self.chip_id,
                    self.mux_mapping.label(),
                )
                return MuxResources(None, {}, qid_to_mux, None)
            logger.info(
                "Backend declares no wiring file for chip %s; MUXes follow %s with "
                "conflicts from the backend's WiringIR",
                self.chip_id,
                self.mux_mapping.label(),
            )
            return MuxResources(
                None,
                wiring_ir_mux_box_map(wiring_ir),
                qid_to_mux,
                wiring_ir_mux_conflicts(wiring_ir, muxed_qids, qid_to_mux),
            )
        qid_to_mux = self.qubit_to_mux_map(wiring_config)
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
        return MuxResources(wiring_config, self.mux_box_map(wiring_config), qid_to_mux, None)

    def prepare(self, qids: list[str]) -> Targets:
        """Validate ``qids``, load the wiring they need and classify them by box.

        Raises:
            ValueError: If ``qids`` is empty
            MuxMappingError: If a qubit or its MUX is unknown or unwired
        """
        if len(qids) == 0:
            msg = "No qubits provided"
            raise ValueError(msg)
        muxed_qids, standalone_qids = self.split_standalone(qids)
        resources = self.load_mux_resources(muxed_qids)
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
        return Targets(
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

    def mux_ids_to_qids(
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
