"""The daily history snapshots of qubits and couplings.

A snapshot keyed by project, chip, qid, and ``recorded_date`` holds a target's ``data`` as of
one write. Writers can record their snapshots out of order, and a target can be deleted and
recreated on the same day while its history is kept, so each snapshot carries its
``SnapshotSource``: the target document it was taken from and that document's
``data_revision``. A snapshot replaces the stored one only when its source supersedes the
stored source:

- the same document at a higher revision, or
- a later document: one created later, or created at the same time with a greater ID.

A stored snapshot without a source (a legacy record) is always replaced.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import local_now
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.hardware.coupling_history import CouplingHistoryDocument
from qdash.dbmodel.hardware.qubit_history import QubitHistoryDocument
from qdash.repository.lookups import current_cooldown_id, user_id_for_username

if TYPE_CHECKING:
    from datetime import datetime

    from qdash.datamodel.coupling import CouplingModel
    from qdash.datamodel.qubit import QubitModel
    from qdash.dbmodel.odm import Document

DAILY_KEY = ("project_id", "chip_id", "qid", "recorded_date")
# A first-insert race can raise DuplicateKeyError once; after that the snapshot exists.
_ATTEMPTS = 3


@dataclass(frozen=True)
class SnapshotSource:
    """The target document a snapshot was taken from, and its ``data_revision`` then.

    ``document_id`` must order as the documents were created when two share ``created_at``;
    a MongoDB ``ObjectId`` in hexadecimal does.
    """

    document_id: str
    created_at: datetime
    revision: int

    def supersedes(self, stored: SnapshotSource | None) -> bool:
        """Whether a snapshot from this source replaces one from ``stored``."""
        if stored is None:
            return True
        if stored.document_id == self.document_id:
            return stored.revision < self.revision
        return (stored.created_at, stored.document_id) < (self.created_at, self.document_id)

    def superseded_query(self) -> dict[str, Any]:
        """The MongoDB query matching a stored snapshot this source supersedes."""
        return {
            "$or": [
                {"source_revision": None},
                {"source_document_id": None},
                {"source_document_id": self.document_id, "source_revision": {"$lt": self.revision}},
                {
                    "source_document_id": {"$ne": self.document_id},
                    "source_created_at": {"$lt": self.created_at},
                },
                {
                    "source_document_id": {"$lt": self.document_id},
                    "source_created_at": self.created_at,
                },
            ]
        }


def upsert_newer_daily_snapshot(history: Document, source: SnapshotSource) -> dict[str, Any] | None:
    """Store ``history`` as today's snapshot unless the stored one is as new or newer.

    ``history`` carries ``source`` in its ``source_*`` fields. Returns the stored row, or
    None when the stored snapshot was kept. ``system_info`` is written only when the
    snapshot is created.
    """
    row = history.to_bson(include_id=False)
    key = {field: row.pop(field) for field in DAILY_KEY}
    insert_only = {"system_info": row.pop("system_info")}
    update: dict[str, Any] = {"$set": row, "$setOnInsert": insert_only}
    superseded = {**key, **source.superseded_query()}
    collection = type(history).get_collection()
    for _ in range(_ATTEMPTS):
        try:
            return collection.find_one_and_update(
                superseded, update, upsert=True, return_document=ReturnDocument.AFTER
            )
        except DuplicateKeyError:
            # Either the stored snapshot is as new or newer (the guard missed, so the upsert
            # tried to insert), or a concurrent first writer inserted it; retry for the latter.
            if collection.find_one(superseded, {"_id": 1}) is None:
                return None
    return None


def _qubit_snapshot(qubit: QubitModel, source: SnapshotSource | None) -> QubitHistoryDocument:
    """Today's snapshot of ``qubit``, not yet stored."""
    username = qubit.username
    if username is None:
        msg = "QubitDocument.username is required to create history"
        raise ValueError(msg)
    return QubitHistoryDocument(
        project_id=qubit.project_id,
        user_id=qubit.user_id or user_id_for_username(username),
        username=username,
        qid=qubit.qid,
        status=qubit.status,
        chip_id=qubit.chip_id,
        data=qubit.data,
        cooldown_id=current_cooldown_id(project_id=qubit.project_id, chip_id=qubit.chip_id),
        system_info=SystemInfoModel(),
        recorded_date=local_now().strftime("%Y%m%d"),
        source_revision=source.revision if source is not None else None,
        source_document_id=source.document_id if source is not None else None,
        source_created_at=source.created_at if source is not None else None,
    )


def create_qubit_history(qubit: QubitModel) -> QubitHistoryDocument:
    """Record today's history for a QubitDocument with one atomic upsert.

    The first call of the day creates the record with fresh ``system_info``; later
    calls refresh its data and keep that ``system_info``. Concurrent first writers
    of the same qid never race on the unique daily key.
    """
    return _qubit_snapshot(qubit, None).upsert_by(DAILY_KEY, insert_only=("system_info",))


def create_qubit_history_at_revision(
    qubit: QubitModel, *, source: SnapshotSource
) -> QubitHistoryDocument | None:
    """Record today's history as taken from ``source``, unless a newer one is stored.

    Like :func:`create_qubit_history`, but a snapshot whose source does not supersede the
    stored one's is skipped and None is returned, so snapshots recorded out of order,
    or by a document deleted and recreated the same day, never regress.
    """
    stored = upsert_newer_daily_snapshot(_qubit_snapshot(qubit, source), source)
    if stored is None:
        return None
    return cast("QubitHistoryDocument", QubitHistoryDocument.model_validate(stored))


def _coupling_snapshot(
    coupling: CouplingModel, source: SnapshotSource | None
) -> CouplingHistoryDocument:
    """Today's snapshot of ``coupling``, not yet stored."""
    username = coupling.username
    if username is None:
        msg = "CouplingDocument.username is required to create history"
        raise ValueError(msg)
    return CouplingHistoryDocument(
        project_id=coupling.project_id,
        user_id=coupling.user_id or user_id_for_username(username),
        username=username,
        qid=coupling.qid,
        status=coupling.status,
        chip_id=coupling.chip_id,
        data=coupling.data,
        cooldown_id=current_cooldown_id(project_id=coupling.project_id, chip_id=coupling.chip_id),
        system_info=SystemInfoModel(),
        recorded_date=local_now().strftime("%Y%m%d"),
        source_revision=source.revision if source is not None else None,
        source_document_id=source.document_id if source is not None else None,
        source_created_at=source.created_at if source is not None else None,
    )


def create_coupling_history(coupling: CouplingModel) -> CouplingHistoryDocument:
    """Record today's history for a CouplingDocument with one atomic upsert.

    The first call of the day creates the record with fresh ``system_info``; later
    calls refresh its data and keep that ``system_info``. Concurrent first writers
    of the same qid never race on the unique daily key.
    """
    return _coupling_snapshot(coupling, None).upsert_by(DAILY_KEY, insert_only=("system_info",))


def create_coupling_history_at_revision(
    coupling: CouplingModel, *, source: SnapshotSource
) -> CouplingHistoryDocument | None:
    """Record today's history as taken from ``source``, unless a newer one is stored.

    Like :func:`create_coupling_history`, but a snapshot whose source does not supersede the
    stored one's is skipped and None is returned, so snapshots recorded out of order,
    or by a document deleted and recreated the same day, never regress.
    """
    stored = upsert_newer_daily_snapshot(_coupling_snapshot(coupling, source), source)
    if stored is None:
        return None
    return cast("CouplingHistoryDocument", CouplingHistoryDocument.model_validate(stored))
