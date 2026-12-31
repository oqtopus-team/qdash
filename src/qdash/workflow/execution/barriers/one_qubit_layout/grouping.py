"""Box and MUX grouping rules of the 1-qubit scheduler.

Pure functions over ``wiring.yaml`` MUX entries: which box types and physical
controller modules a MUX uses, how qubits split into Box A, Box B and MIXED,
and how MUXes are split into waves so that no physical module is driven by two
MUXes of one wave. ``parallel_batch`` splits waves by port instead, then packs
box-atomic blocks of MUXes into worker chunks.
"""

from __future__ import annotations

import logging
import re
from collections import deque
from typing import TYPE_CHECKING, Any

from qdash.common.mux_mapping import MuxMapping
from qdash.plugin_sdk.wiring import channel_module_id, mux_box_types
from qdash.workflow.execution.barriers.one_qubit_layout.types import BOX_A, BOX_B, BOX_MIXED

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from qdash.plugin_sdk import WiringIR

logger = logging.getLogger(__name__)

_OPTIONAL_CHANNEL_KEYS = ("read_out", "read_in", "pump")


def build_mux_box_map(wiring_config: list[dict[str, Any]]) -> dict[int, set[str]]:
    """MUX ID -> box types (``"A"``, ``"B"`` or both) of its ctrl, read and pump modules.

    A row repeating a MUX ID replaces the earlier row's box types.
    """
    return {mux_entry["mux"]: mux_box_types(mux_entry) for mux_entry in wiring_config}


# A QuEL-1 or older box ID (``Q73A``, ``S98R``, ``QT1``), or a QuEL-1 template
# spelling of Box A or B (``BOX_A``).
_WHOLE_MODULE_BOX = re.compile(r"[A-Za-z0-9]+|BOX_[AB]", re.IGNORECASE)


def _canonical_port(port: str) -> str:
    """``port`` as Qubex reads it: an integer in canonical form, else as written.

    Qubex parses the port with ``int()``, so ``"08"``, ``"+8"`` and ``" 8"`` all
    name port 8.
    """
    try:
        return str(int(port))
    except ValueError:
        return port.strip()


def _split_channel(channel: str) -> tuple[str, str]:
    """``(box ID, port)`` of a stripped wiring channel, split as Qubex splits it.

    The rightmost ``:`` separates them, else the rightmost ``-`` when the token
    after it is a port number or blank, so a box ID may contain hyphens
    (``"quel3-02-a01-1"`` -> ``("quel3-02-a01", "1")``). The port is canonical
    (``"08"`` -> ``"8"``). A channel without a port is its own box and has an
    empty port.
    """
    if ":" in channel:
        box_id, _, port = channel.rpartition(":")
    else:
        box_id, _, port = channel.rpartition("-")
        if port.strip():
            try:
                int(port)
            except ValueError:
                # Not a port number: the hyphen belongs to the box ID.
                return channel, ""
    box_id, port = box_id.strip(), port.strip()
    return box_id, _canonical_port(port) if port else ""


def _is_whole_module(box_id: str) -> bool:
    """Whether every port of ``box_id`` belongs to one module driven as a whole.

    QuEL-1 and earlier box IDs are a single alphanumeric token (``Q73A``,
    ``R21B``, ``S98R``, ``QT1``), and QuEL-1 templates spell Box A and B as
    ``BOX_A`` and ``BOX_B``. Such a box cannot drive two MUXes on different ports
    at once, whichever separator its channels use. Only other box IDs, such as
    QuEL-3's ``quel3-02-a01``, allow port-level concurrency.
    """
    return _WHOLE_MODULE_BOX.fullmatch(box_id) is not None


def channel_physical_module(channel: str) -> str | None:
    """Physical controller module of a wiring channel, or None for a blank one.

    ``R21B-5`` -> ``R21B``. Other forms name the box before the rightmost
    ``:``, else before the rightmost ``-`` followed by a port number, as Qubex
    parses ``<box ID>:<port>`` and legacy ``<box ID>-<port>``
    (``"quel3-02-a01-1"`` -> ``"quel3-02-a01"``); a channel without a port is
    its own module. Whitespace around the tokens is dropped, so ``"box :2"``
    and ``"box:1"`` name the same module.
    """
    channel = channel.strip()
    module_id = channel_module_id(channel)
    if module_id is not None:
        return module_id
    return _split_channel(channel)[0] or None


def _mux_channels(mux_entry: Mapping[str, Any]) -> list[str]:
    """The string channels of a MUX row's ``ctrl``, ``read_out``, ``read_in`` and ``pump``."""
    channels = [
        *(mux_entry.get("ctrl") or []),
        *(mux_entry.get(key) for key in _OPTIONAL_CHANNEL_KEYS),
    ]
    return [channel for channel in channels if isinstance(channel, str)]


def build_mux_module_map(wiring_config: list[dict[str, Any]]) -> dict[int, set[str]]:
    """MUX ID -> physical modules of its ``ctrl``, ``read_out``, ``read_in`` and ``pump``.

    One module accepts commands from one process at a time, so MUXes sharing a
    module cannot run together. A MUX whose set is empty has unknown hardware.
    Rows repeating a MUX ID add to its modules instead of replacing them.

    Example:
        ``{"mux": 0, "ctrl": ["R21B-5"], "read_out": "Q73A-1"}`` gives
        ``{0: {"R21B", "Q73A"}}``.
    """
    mux_module_map: dict[int, set[str]] = {}
    for mux_entry in wiring_config:
        modules = mux_module_map.setdefault(mux_entry["mux"], set())
        for channel in _mux_channels(mux_entry):
            module_id = channel_physical_module(channel)
            if module_id is not None:
                modules.add(module_id)
    return mux_module_map


def channel_port_resource(channel: str) -> str | None:
    """Resource a wiring channel occupies at port level, or None for a blank one.

    A port of a box that allows port-level concurrency occupies only that port,
    as ``<box ID>:<port>`` whichever separator the channel uses and with a
    canonical port (``"quel3-02-a01:08"``, ``"quel3-02-a01:+8"`` and
    ``"quel3-02-a01-8"`` -> ``"quel3-02-a01:8"``), so two MUXes on different
    ports of one box do not conflict. A QuEL-1 or older box occupies its whole
    module in either syntax (``"R21B:5"``, ``"BOX_A:4"``, ``"a01-8"`` and
    ``"a01:8"`` -> the box ID; see :func:`_is_whole_module`), as does a channel
    without a port.
    """
    box_id, port = _split_channel(channel.strip())
    if not box_id:
        return None
    if not port or _is_whole_module(box_id):
        return box_id
    return f"{box_id}:{port}"


def build_mux_port_map(wiring_config: list[dict[str, Any]]) -> dict[int, set[str]]:
    """MUX ID -> port-level resources of its ``ctrl``, ``read_out``, ``read_in`` and ``pump``.

    Like :func:`build_mux_module_map`, but a ``<box ID>:<port>`` channel adds
    its port instead of its box (see :func:`channel_port_resource`).

    Example:
        ``{"mux": 9, "ctrl": ["quel3-02-a01:4"], "read_out": "quel3-02-a01:1"}``
        gives ``{9: {"quel3-02-a01:4", "quel3-02-a01:1"}}``.
    """
    mux_port_map: dict[int, set[str]] = {}
    for mux_entry in wiring_config:
        resources = mux_port_map.setdefault(mux_entry["mux"], set())
        for channel in _mux_channels(mux_entry):
            resource = channel_port_resource(channel)
            if resource is not None:
                resources.add(resource)
    return mux_port_map


def box_atomic_blocks(mux_ids: list[int], mux_module_map: dict[int, set[str]]) -> list[list[int]]:
    """Group MUXes that share a physical box or module into indivisible blocks.

    A block is a connected component of the module-sharing graph, so two
    MUXes on one box always land in one block, and one worker process, even
    when they use different ports. A MUX without known modules is a block of
    its own. Each block is sorted; blocks are ordered by their smallest MUX ID.

    Example:
        ``[6, 9, 10]`` with 9 and 10 on ``quel3-02-a01`` gives ``[[6], [9, 10]]``.
    """
    targets = sorted(set(mux_ids))
    known = {mux_id: mux_module_map.get(mux_id, set()) for mux_id in targets}
    return _connected_components(targets, _conflict_graph(targets, known))


def pack_blocks(blocks: list[list[int]], max_chunks: int) -> list[list[int]]:
    """Pack blocks into ``min(len(blocks), max_chunks)`` balanced chunks of MUX IDs.

    Greedy least-loaded packing: the largest block first (ties by smallest MUX
    ID) goes into the chunk with the fewest MUXes so far (ties by chunk order).
    A block is never split. Each chunk is sorted; empty input gives no chunk.

    Raises:
        ValueError: If ``max_chunks`` is below 1.
    """
    if max_chunks < 1:
        msg = f"max_chunks must be at least 1, got {max_chunks}"
        raise ValueError(msg)
    blocks = [sorted(block) for block in blocks if block]
    chunks: list[list[int]] = [[] for _ in range(min(len(blocks), max_chunks))]
    for block in sorted(blocks, key=lambda b: (-len(b), b[0])):
        index = min(range(len(chunks)), key=lambda i: (len(chunks[i]), i))
        chunks[index].extend(block)
    return [sorted(chunk) for chunk in chunks]


def partition_muxes_by_module_conflict(
    mux_ids: list[int], mux_module_map: dict[int, set[str]]
) -> list[list[int]]:
    """Split MUXes into waves in which no two MUXes share a physical module.

    Two MUXes conflict when their module sets intersect. Each connected
    component of the conflict graph is colored on its own: a bipartite
    component by BFS 2-coloring, any other by DSATUR. Color classes then fill
    the global waves, the largest class first into the least loaded wave, so
    waves stay balanced. A MUX without known modules conflicts with every
    other MUX and gets a wave of its own, after the others.

    The result is deterministic; each wave lists MUX IDs in ascending order.

    Example:
        ``[0, 1, 4, 5]`` with 0-1 sharing ``Q73A``, 0-4 sharing ``R21B`` and
        4-5 sharing ``Q2A`` gives ``[[0, 5], [1, 4]]``.
    """
    targets = sorted(set(mux_ids))
    known = [mux_id for mux_id in targets if mux_module_map.get(mux_id, set())]
    unknown = [mux_id for mux_id in targets if not mux_module_map.get(mux_id, set())]
    if unknown:
        logger.warning("MUXes %s have no known modules; each runs alone", unknown)

    waves = _color_waves(known, _conflict_graph(known, mux_module_map))
    return waves + [[mux_id] for mux_id in unknown]


def partition_muxes_by_conflict_map(
    mux_ids: list[int], conflicts: Mapping[int, set[int]]
) -> list[list[int]]:
    """Split MUXes into waves in which no two MUXes conflict per ``conflicts``.

    Colors the conflict graph as :func:`partition_muxes_by_module_conflict`
    does. A MUX without an entry conflicts with none, so a map from a
    ``WiringIR`` that declares no shared resource gives a single wave.
    """
    targets = sorted(set(mux_ids))
    target_set = set(targets)
    adjacency = {
        mux_id: {other for other in conflicts.get(mux_id, set()) if other in target_set} - {mux_id}
        for mux_id in targets
    }
    return _color_waves(targets, adjacency)


def wiring_ir_mux_conflicts(
    wiring_ir: WiringIR, qids: list[str], qid_to_mux: Mapping[str, int]
) -> dict[int, set[int]]:
    """MUX ID -> other MUXes of ``qids`` that cannot run in the same wave.

    Two MUXes conflict when a qubit of one and a qubit of the other claim a
    common ``WiringIR`` resource, counting each qubit's own resources and those
    of its MUX. Every qubit of ``qids`` must be in ``qid_to_mux``.
    """
    conflicts: dict[int, set[int]] = {}
    for qid, others in wiring_ir.qubit_conflict_map(qids, qid_to_mux).items():
        mux_id = qid_to_mux[qid]
        for other in others:
            other_mux = qid_to_mux[other]
            if other_mux != mux_id:
                conflicts.setdefault(mux_id, set()).add(other_mux)
    return conflicts


def wiring_ir_mux_box_map(wiring_ir: WiringIR) -> dict[int, set[str]]:
    """MUX ID -> the box types (``"A"``, ``"B"``) among its ``WiringIR`` tags.

    MUXes without a box tag have no entry.
    """
    return {
        mux_id: boxes
        for mux_id, tags in wiring_ir.mux_tags.items()
        if (boxes := set(tags) & {BOX_A, BOX_B})
    }


def _color_waves(mux_ids: list[int], adjacency: dict[int, set[int]]) -> list[list[int]]:
    """Waves of ``mux_ids`` with no edge of ``adjacency`` inside a wave, each sorted."""
    waves: list[list[int]] = []
    for component in _connected_components(mux_ids, adjacency):
        _place_color_classes(_color_component(component, adjacency), waves)
    return [sorted(wave) for wave in waves if wave]


def _conflict_graph(mux_ids: list[int], mux_module_map: dict[int, set[str]]) -> dict[int, set[int]]:
    adjacency: dict[int, set[int]] = {mux_id: set() for mux_id in mux_ids}
    muxes_by_module: dict[str, list[int]] = {}
    for mux_id in mux_ids:
        for module_id in mux_module_map[mux_id]:
            muxes_by_module.setdefault(module_id, []).append(mux_id)
    for sharing in muxes_by_module.values():
        for mux_id in sharing:
            adjacency[mux_id].update(other for other in sharing if other != mux_id)
    return adjacency


def _connected_components(mux_ids: list[int], adjacency: dict[int, set[int]]) -> list[list[int]]:
    """Sorted components, ordered by their smallest MUX ID."""
    seen: set[int] = set()
    components: list[list[int]] = []
    for start in mux_ids:
        if start in seen:
            continue
        seen.add(start)
        component = [start]
        queue = deque([start])
        while queue:
            for neighbor in sorted(adjacency[queue.popleft()]):
                if neighbor not in seen:
                    seen.add(neighbor)
                    component.append(neighbor)
                    queue.append(neighbor)
        components.append(sorted(component))
    return components


def _two_color(component: list[int], adjacency: dict[int, set[int]]) -> dict[int, int] | None:
    """BFS 2-coloring from the smallest MUX ID, or None for a non-bipartite component."""
    colors: dict[int, int] = {component[0]: 0}
    queue = deque([component[0]])
    while queue:
        mux_id = queue.popleft()
        for neighbor in sorted(adjacency[mux_id]):
            if neighbor not in colors:
                colors[neighbor] = 1 - colors[mux_id]
                queue.append(neighbor)
            elif colors[neighbor] == colors[mux_id]:
                return None
    return colors


def _dsatur(component: list[int], adjacency: dict[int, set[int]]) -> dict[int, int]:
    """DSATUR: saturation, then degree, then the smallest MUX ID picks the next MUX."""
    colors: dict[int, int] = {}

    def neighbor_colors(mux_id: int) -> set[int]:
        return {colors[n] for n in adjacency[mux_id] if n in colors}

    while len(colors) < len(component):
        mux_id = min(
            (m for m in component if m not in colors),
            key=lambda m: (-len(neighbor_colors(m)), -len(adjacency[m]), m),
        )
        used = neighbor_colors(mux_id)
        colors[mux_id] = next(color for color in range(len(component)) if color not in used)
    return colors


def _color_component(component: list[int], adjacency: dict[int, set[int]]) -> list[list[int]]:
    """Color classes of one component, in color order."""
    colors = _two_color(component, adjacency)
    if colors is None:
        colors = _dsatur(component, adjacency)
    classes: dict[int, list[int]] = {}
    for mux_id in component:
        classes.setdefault(colors[mux_id], []).append(mux_id)
    return [classes[color] for color in sorted(classes)]


def _place_color_classes(classes: list[list[int]], waves: list[list[int]]) -> None:
    """Put each class of one component in a distinct wave, largest class into the lightest."""
    waves.extend([] for _ in range(len(classes) - len(waves)))
    free = set(range(len(waves)))
    for color_class in sorted(classes, key=lambda c: (-len(c), c[0])):
        wave_index = min(free, key=lambda i: (len(waves[i]), i))
        free.remove(wave_index)
        waves[wave_index].extend(color_class)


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


def build_qubit_to_mux_map(
    yaml_mux_list: list[dict[str, Any]], mux_mapping: MuxMapping | None = None
) -> dict[str, int]:
    """Build mapping from qubit ID to MUX ID for the wired MUXes.

    Membership comes from ``mux_mapping`` (the chip topology) and is joined to
    the wiring rows by MUX ID. Without a mapping the legacy convention applies:
    MUX_N controls qubits [4N, 4N+1, 4N+2, 4N+3].

    Raises:
        MuxMappingError: If a member slot has no control port in the wiring
    """
    mapping = mux_mapping if mux_mapping is not None else MuxMapping.legacy()
    mapping.check_wiring(yaml_mux_list)
    return mapping.qid_to_mux(
        entry["mux"] for entry in yaml_mux_list if mapping.has_mux(entry["mux"])
    )
