"""Resolve a stored chip's MUX mapping from its ``topology_id``."""

from __future__ import annotations

import logging

from qdash.common.mux_mapping import MuxMapping, MuxMappingError, resolve_topology_mux_mapping
from qdash.dbmodel.hardware.chip import ChipDocument

logger = logging.getLogger(__name__)


def resolve_chip_mux_mapping(project_id: str | None, chip_id: str) -> MuxMapping:
    """Mapping for a chip via its ``topology_id``, scoped to ``project_id``.

    Chips without a topology (or without project context) keep the legacy
    convention; a configured but unusable topology raises ``MuxMappingError``.
    """
    if project_id is None or project_id == "" or chip_id == "":
        logger.warning(
            "No project context for chip %r; using the legacy qid // 4 MUX mapping", chip_id
        )
        return MuxMapping.legacy()
    try:
        chip = ChipDocument.find_one({"project_id": project_id, "chip_id": chip_id}).run()
    except Exception as exc:
        raise MuxMappingError(f"Could not load chip {chip_id!r}: {exc}") from exc
    if chip is None:
        logger.warning(
            "Chip %r not found in project %r; using the legacy qid // 4 MUX mapping",
            chip_id,
            project_id,
        )
        return MuxMapping.legacy()
    return resolve_topology_mux_mapping(chip.topology_id)
