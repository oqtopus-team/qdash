"""MongoDB implementation of ChipHistoryRepository.

This module provides the concrete MongoDB implementation for chip
history snapshot operations.
"""

import logging
from typing import Any

from pymongo import DESCENDING

from qdash.common.utils.datetime import local_now
from qdash.dbmodel.hardware.chip import ChipDocument
from qdash.dbmodel.hardware.chip_history import ChipHistoryDocument

logger = logging.getLogger(__name__)


def create_chip_history(chip_doc: ChipDocument) -> ChipHistoryDocument:
    """Record today's history for ``chip_doc`` with one atomic upsert.

    The first call of the day creates the record; later calls refresh its chip
    metadata and keep the creator ``username`` instead of adding another record.
    The declared unique ``(project_id, chip_id, recorded_date)`` index is shadowed by
    ``init_odm`` (see ``_created_indexes``), so two first-of-day calls that run at the
    same instant can still each insert; executions call this once, when they finish.

    Args:
        chip_doc: The ChipDocument to create history from

    Returns:
        ChipHistoryDocument: The created or updated history record
    """
    today = local_now().strftime("%Y%m%d")
    history = ChipHistoryDocument(
        project_id=chip_doc.project_id,
        chip_id=chip_doc.chip_id,
        user_id=chip_doc.user_id,
        username=chip_doc.username,
        size=chip_doc.size,
        topology_id=chip_doc.topology_id,
        installed_at=chip_doc.installed_at,
        system_info=chip_doc.system_info,
        recorded_date=today,
    )
    return history.upsert_by(("project_id", "chip_id", "recorded_date"), insert_only=("username",))


class MongoChipHistoryRepository:
    """MongoDB implementation of ChipHistoryRepository.

    This class handles creating point-in-time snapshots of chip configurations
    for historical tracking and audit purposes.

    Example
    -------
        >>> repo = MongoChipHistoryRepository()
        >>> repo.create_history(username="alice", chip_id="64Qv3")

    """

    def create_history(
        self,
        username: str,
        chip_id: str | None = None,
        project_id: str | None = None,
    ) -> None:
        """Create a chip history snapshot.

        Parameters
        ----------
        username : str
            The username to look up the chip
        chip_id : str, optional
            The specific chip ID to create history for.
            If None, uses the current (most recently installed) chip.
        project_id : str, optional
            The owning project ID. When both project_id and chip_id are set,
            the chip is resolved by project and chip instead of by username.

        """
        if project_id is not None and chip_id is not None:
            chip_doc = ChipDocument.find_one({"project_id": project_id, "chip_id": chip_id}).run()
        elif chip_id is not None:
            chip_doc = ChipDocument.find_one({"username": username, "chip_id": chip_id}).run()
        else:
            chip_doc = ChipDocument.find_one(
                {"username": username}, sort=[("installed_at", DESCENDING)]
            ).run()

        if chip_doc is not None:
            create_chip_history(chip_doc)

    def find_one(self, query: dict[str, Any]) -> ChipHistoryDocument | None:
        """Find a single chip history document by query.

        Parameters
        ----------
        query : dict[str, Any]
            MongoDB query dict

        Returns
        -------
        ChipHistoryDocument | None
            The matching document, or None if not found

        """
        return ChipHistoryDocument.find_one(query).run()
