"""Box and MUX grouping rules of the 1-qubit scheduler.

Pure functions over ``wiring.yaml`` MUX entries: which box types a MUX uses,
which MUXes share a Box B control module, how qubits split into Box A, Box B
and MIXED, and how MIXED MUXes are staggered so no Box B module runs twice in
one stage.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from qdash.common.manual_rounds import channel_box_type, channel_module_id
from qdash.workflow.engine.scheduler.one_qubit_types import BOX_A, BOX_B, BOX_MIXED

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

_OPTIONAL_CHANNEL_KEYS = ("read_out", "read_in", "pump")


def build_mux_box_map(wiring_config: list[dict[str, Any]]) -> dict[int, set[str]]:
    """MUX ID -> box types (``"A"``, ``"B"`` or both) of its ctrl, read and pump modules."""
    mux_box_map: dict[int, set[str]] = {}
    for mux_entry in wiring_config:
        optional = [mux_entry.get(key) for key in _OPTIONAL_CHANNEL_KEYS]
        channels = [*mux_entry.get("ctrl", []), *(channel for channel in optional if channel)]
        mux_box_map[mux_entry["mux"]] = {
            box for channel in channels if (box := channel_box_type(channel)) is not None
        }
    return mux_box_map


def build_box_b_module_map(wiring_config: list[dict[str, Any]]) -> dict[str, list[int]]:
    """Box B ctrl module -> sorted IDs of the MUXes that use it.

    A Box B module drives two MUXes, which therefore cannot run in parallel.

    Example:
        ``{"R21B": [0, 4], "U10B": [3, 7], "U13B": [10, 14]}``
    """
    box_b_to_muxes: dict[str, list[int]] = {}
    for mux_entry in wiring_config:
        mux_id = mux_entry["mux"]
        for ctrl in mux_entry.get("ctrl", []):
            module_id = channel_module_id(ctrl)
            if module_id is None or not module_id.endswith("B"):
                continue
            mux_ids = box_b_to_muxes.setdefault(module_id, [])
            if mux_id not in mux_ids:
                mux_ids.append(mux_id)
    for mux_ids in box_b_to_muxes.values():
        mux_ids.sort()
    return box_b_to_muxes


def group_mixed_muxes_by_box_b(
    mixed_mux_ids: list[int], box_b_module_map: dict[str, list[int]]
) -> list[list[int]]:
    """Stagger MIXED MUXes so no two in a group share a Box B module.

    The N-th MIXED MUX of every Box B module goes to group N. Groups run in
    order; the MUXes of one group run in parallel. Without any Box B sharing
    all MUXes form one group.

    Example:
        ``[0, 3, 4, 7]`` with R21B -> [0, 4] and U10B -> [3, 7] gives
        ``[[0, 3], [4, 7]]``.
    """
    if not mixed_mux_ids:
        return []

    mixed_set = set(mixed_mux_ids)
    per_module = [[m for m in mux_ids if m in mixed_set] for mux_ids in box_b_module_map.values()]
    num_groups = max((len(muxes) for muxes in per_module), default=0)
    if num_groups == 0:
        return [list(mixed_mux_ids)]

    groups: list[list[int]] = [[] for _ in range(num_groups)]
    for muxes in per_module:
        for idx, mux_id in enumerate(muxes):
            groups[idx].append(mux_id)
    return [sorted(group) for group in groups if group]


def qubit_box_type(qid: str, qid_to_mux: dict[str, int], mux_box_map: dict[int, set[str]]) -> str:
    """``"A"`` or ``"B"`` for a qubit on one box type, else ``"MIXED"``.

    Unknown qubits and MUXes without a recognized box are ``"MIXED"``: they
    conservatively conflict with both boxes.
    """
    if qid not in qid_to_mux:
        logger.warning("Qubit %s not found in MUX mapping", qid)
        return BOX_MIXED

    mux_id = qid_to_mux[qid]
    box_types = mux_box_map.get(mux_id, set())
    if len(box_types) == 0:
        logger.warning("MUX %s has no detected box types", mux_id)
        return BOX_MIXED
    if len(box_types) == 1:
        return next(iter(box_types))
    return BOX_MIXED


def classify_qubits(
    qids: list[str], qid_to_mux: dict[str, int], mux_box_map: dict[int, set[str]]
) -> tuple[list[str], list[str], list[str]]:
    """Split ``qids`` into (Box A, Box B, MIXED) lists, keeping input order."""
    by_box: dict[str, list[str]] = {BOX_A: [], BOX_B: [], BOX_MIXED: []}
    for qid in qids:
        by_box[qubit_box_type(qid, qid_to_mux, mux_box_map)].append(qid)
    return by_box[BOX_A], by_box[BOX_B], by_box[BOX_MIXED]


def mux_ids_of(qids: list[str], qid_to_mux: dict[str, int]) -> list[int]:
    """Sorted distinct MUX IDs of the mapped ``qids``."""
    return sorted({qid_to_mux[qid] for qid in qids if qid in qid_to_mux})


def group_by_local_slot(qids: list[str], slot_of: Callable[[str], int]) -> list[list[str]]:
    """One list per local MUX slot (0..max slot); a slot without qubits is empty."""
    slot_qids: dict[int, list[str]] = {}
    for qid in qids:
        slot_qids.setdefault(slot_of(qid), []).append(qid)
    return [slot_qids.get(slot, []) for slot in range(max(slot_qids) + 1)]
