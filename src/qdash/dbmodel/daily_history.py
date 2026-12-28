"""The daily history snapshot shared by the qubit and coupling history documents.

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
from typing import TYPE_CHECKING, Any

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

if TYPE_CHECKING:
    from datetime import datetime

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
