"""Persistence for selective cross-project imports.

Reads a chip's calibration targets in any project, writes imported parameters into the
destination project, and stores the import's audit record and per-parameter lineage.
Writes are always scoped to the destination project passed by the caller.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from pymongo import ASCENDING, DESCENDING, ReturnDocument
from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import now
from qdash.datamodel.coupling import CouplingModel
from qdash.datamodel.project_import import (
    ImportParameterTargetType,
    ImportSourceKind,
    ProjectImportItemModel,
    ProjectImportLineageModel,
    ProjectImportRecordModel,
)
from qdash.datamodel.qubit import QubitModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.daily_history import SnapshotSource
from qdash.dbmodel.hardware.coupling import CouplingDocument
from qdash.dbmodel.hardware.coupling_history import CouplingHistoryDocument
from qdash.dbmodel.hardware.qubit import QubitDocument
from qdash.dbmodel.hardware.qubit_history import QubitHistoryDocument
from qdash.dbmodel.identity.project_import import (
    ProjectImportDocument,
    ProjectImportLineageDocument,
    ProjectImportLockDocument,
)
from qdash.dbmodel.odm import encode_bson

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from datetime import datetime


LineageKey = tuple[ImportParameterTargetType, str, str]

IMPORT_LOCK_TTL = timedelta(minutes=30)
_LINEAGE_KEY = ("project_id", "chip_id", "target_type", "qid", "parameter_name")


@dataclass(frozen=True)
class FailedWrite:
    """A parameter an unfinished import wrote, and the hash of what it wrote."""

    import_id: str
    imported_at: datetime
    fingerprint: str | None


class MongoProjectImportRepository:
    """MongoDB access for cross-project import previews, writes, and audit records."""

    def get_target_data(
        self, *, project_id: str, chip_id: str, target_type: ImportParameterTargetType
    ) -> dict[str, dict[str, Any]]:
        """The current calibration data of every stored qubit or coupling, keyed by ID."""
        document = QubitDocument if target_type == "qubit" else CouplingDocument
        docs = document.find({"project_id": project_id, "chip_id": chip_id}).run()
        return {doc.qid: dict(doc.data or {}) for doc in docs}

    def write_parameters(
        self,
        *,
        project_id: str,
        chip_id: str,
        target_type: ImportParameterTargetType,
        qid: str,
        username: str,
        user_id: str | None,
        parameters: dict[str, dict[str, Any]],
        expected: Mapping[str, dict[str, Any] | None],
        on_written: Callable[[str], None],
    ) -> set[str]:
        """Set each named parameter of a target atomically, creating the target when missing.

        Each parameter is replaced as a whole with its own ``$set``, so no field of the
        previous destination value survives next to the imported one and concurrent changes
        to other parameters are kept. A parameter is written only while the destination
        still holds the value in ``expected`` the caller observed (``None`` for absent), so a
        concurrent local edit is never overwritten. ``on_written`` runs after each stored
        parameter, so a caller can account for it even if a later step fails.

        Returns the names of the parameters that were written.
        """
        document = QubitDocument if target_type == "qubit" else CouplingDocument
        collection = document.get_collection()
        key = {"project_id": project_id, "chip_id": chip_id, "qid": qid}
        template = document(
            **key,
            user_id=user_id,
            username=username,
            status="active",
            data={},
            system_info=SystemInfoModel(),
        ).to_bson(include_id=False)
        for field in key:
            template.pop(field, None)
        collection.update_one(key, {"$setOnInsert": template}, upsert=True)

        written: set[str] = set()
        for name, value in parameters.items():
            # None matches a missing or null parameter; a dict matches it exactly.
            condition = {**key, f"data.{name}": encode_bson(expected.get(name))}
            result = collection.update_one(
                condition,
                {
                    "$set": {
                        f"data.{name}": encode_bson(value),
                        "user_id": user_id,
                        "username": username,
                        "system_info.updated_at": now(),
                    },
                    # Revisions order this write against calibration state store writes, so
                    # their rollbacks and daily history snapshots never undo it. The import is
                    # settled at once and is the latest value, so it supersedes the writes of
                    # the parameter still awaiting their history snapshot; dropping their
                    # bookkeeping in this same update keeps their rollbacks off the value.
                    "$inc": {"data_revision": 1, f"data_revisions.{name}": 1},
                    "$unset": {f"data_unsettled.{name}": ""},
                },
            )
            if result.matched_count:
                written.add(name)
                on_written(name)
        return written

    def record_history(
        self,
        *,
        project_id: str,
        chip_id: str,
        target_type: ImportParameterTargetType,
        qid: str,
        username: str,
        user_id: str | None,
    ) -> None:
        """Record the target's daily history snapshot from its current stored state.

        The snapshot carries the destination target's own status; the history models
        default to ``pending``, which would misreport an active target. It carries the
        target document and its ``data_revision`` too, so it never replaces a newer snapshot.
        """
        document = QubitDocument if target_type == "qubit" else CouplingDocument
        doc = document.find_one({"project_id": project_id, "chip_id": chip_id, "qid": qid}).run()
        if doc is None:
            return
        source = SnapshotSource(
            document_id=str(doc.id),
            created_at=doc.system_info.created_at,
            revision=doc.data_revision,
        )
        if target_type == "qubit":
            QubitHistoryDocument.create_history_at_revision(
                QubitModel(
                    project_id=project_id,
                    user_id=user_id,
                    qid=qid,
                    chip_id=chip_id,
                    status=doc.status,
                    data=doc.data,
                    username=username,
                ),
                source=source,
            )
        else:
            CouplingHistoryDocument.create_history_at_revision(
                CouplingModel(
                    project_id=project_id,
                    user_id=user_id,
                    qid=qid,
                    chip_id=chip_id,
                    status=doc.status,
                    data=doc.data,
                    username=username,
                ),
                source=source,
            )

    def get_lineage(
        self, *, project_id: str, chip_id: str
    ) -> dict[LineageKey, ProjectImportLineageModel]:
        """The last-import lineage of every imported parameter of a destination chip."""
        docs = ProjectImportLineageDocument.find(
            {"project_id": project_id, "chip_id": chip_id}
        ).run()
        return {
            (
                doc.target_type,
                doc.qid,
                doc.parameter_name,
            ): ProjectImportLineageModel.model_validate(doc.model_dump(exclude={"id"}))
            for doc in docs
        }

    def save_lineage(self, lineage: ProjectImportLineageModel) -> bool:
        """Insert or replace the lineage of one destination parameter in one atomic upsert.

        Two imports that write the same parameter cannot both insert it: the unique key
        turns the losing upsert into an update instead of a duplicate-key error. A lineage
        with a ``lock_epoch`` is fenced: it never replaces one written under a later epoch,
        so an import that lost its lock cannot overwrite the lineage of the import that took
        the lock over, even if it checked the lock just before the lock lapsed.

        Returns False when the stored lineage belongs to a later epoch and was kept.
        """
        row = ProjectImportLineageDocument.model_validate(lineage.model_dump()).to_bson(
            include_id=False
        )
        query: dict[str, Any] = {field: row.pop(field) for field in _LINEAGE_KEY}
        if lineage.lock_epoch is not None:
            query["$or"] = [
                {"lock_epoch": None},
                {"lock_epoch": {"$lte": lineage.lock_epoch}},
            ]
        try:
            ProjectImportLineageDocument.get_collection().find_one_and_update(
                query, {"$set": row}, upsert=True, return_document=ReturnDocument.AFTER
            )
        except DuplicateKeyError:
            # The key exists with a later epoch, so the fenced filter missed it and the
            # upsert collided with it.
            return False
        return True

    def lineage_epoch(
        self,
        *,
        project_id: str,
        chip_id: str,
        target_type: ImportParameterTargetType,
        qid: str,
        name: str,
    ) -> int | None:
        """The lock epoch a destination parameter's lineage was written under, if any."""
        stored = ProjectImportLineageDocument.get_collection().find_one(
            {
                "project_id": project_id,
                "chip_id": chip_id,
                "target_type": target_type,
                "qid": qid,
                "parameter_name": name,
            },
            {"lock_epoch": 1},
        )
        if stored is None or stored.get("lock_epoch") is None:
            return None
        return int(stored["lock_epoch"])

    def latest_failed_writes(
        self,
        *,
        project_id: str,
        source_project_id: str,
        source_chip_id: str,
        target_chip_id: str,
        running_before: datetime,
        source_kind: ImportSourceKind = "project",
        source_namespace: str | None = None,
        archive_digest: str | None = None,
    ) -> dict[LineageKey, FailedWrite]:
        """Parameters unfinished imports from one source wrote, with the latest such import.

        An unfinished import is one that ``failed``, or one still ``running`` that started
        before ``running_before``: a caller that holds the destination's import lock knows
        no other import is running, so any ``running`` record it sees was interrupted. A
        ``running`` record's planned writes count too, since its process may have stopped
        right after storing one; the caller compares the fingerprint with the current value
        to tell a value that landed from one that did not.

        Local projects and archives never mix, and neither do archives exported from
        different deployments, even when their project and chip IDs are equal. An archive
        without a namespace does not say where it came from, so only an import of the
        identical file, by ``archive_digest``, counts as the same source.
        """
        source: dict[str, Any]
        if source_kind == "project":
            # Records stored before archives existed have no source kind.
            source = {"source_kind": {"$in": [None, "project"]}}
        elif source_namespace is not None:
            source = {"source_kind": source_kind, "source_namespace": source_namespace}
        elif archive_digest is not None:
            source = {
                "source_kind": source_kind,
                "source_namespace": None,
                "archive_digest": archive_digest,
            }
        else:
            return {}
        docs = ProjectImportDocument.find(
            {
                "project_id": project_id,
                "source_project_id": source_project_id,
                "source_chip_id": source_chip_id,
                "target_chip_id": target_chip_id,
                **source,
                "$or": [
                    {"status": "failed"},
                    {"status": "running", "imported_at": {"$lt": running_before}},
                ],
            },
            sort=[("imported_at", ASCENDING)],
        ).run()
        writes: dict[LineageKey, FailedWrite] = {}
        for doc in docs:
            # Planned writes come first: an applied item of the same parameter supersedes them.
            for item in [*doc.pending_writes, *doc.items]:
                if item.outcome == "applied" and item.target_type != "chip":
                    writes[(item.target_type, item.qid, item.parameter_name)] = FailedWrite(
                        import_id=doc.import_id,
                        imported_at=doc.imported_at,
                        fingerprint=item.written_fingerprint,
                    )
        return writes

    def acquire_import_lock(self, *, project_id: str, chip_id: str, import_id: str) -> int | None:
        """Take the destination chip's import lock and return its epoch.

        Returns None when another import holds an unexpired lock. An expired lock, left by an
        import that never released it, is taken over. The lock document of a chip is never
        deleted, so its epoch grows with every acquisition and fences writes of earlier holders.
        """
        current = now()
        try:
            stored = ProjectImportLockDocument.get_collection().find_one_and_update(
                {"project_id": project_id, "chip_id": chip_id, "expires_at": {"$lte": current}},
                {
                    "$set": {"import_id": import_id, "expires_at": current + IMPORT_LOCK_TTL},
                    "$inc": {"epoch": 1},
                },
                upsert=True,
                return_document=ReturnDocument.AFTER,
            )
        except DuplicateKeyError:
            return None
        if stored is None:
            # An upsert always returns the document it wrote.
            return None
        return int(stored["epoch"])

    def has_import_lock(self, *, project_id: str, chip_id: str, import_id: str, epoch: int) -> bool:
        """Whether this import still holds an unexpired lock of the destination chip."""
        return (
            ProjectImportLockDocument.find_one(
                {
                    "project_id": project_id,
                    "chip_id": chip_id,
                    "import_id": import_id,
                    "epoch": epoch,
                    "expires_at": {"$gt": now()},
                }
            ).run()
            is not None
        )

    def lock_held(self, *, project_id: str, chip_id: str) -> bool:
        """Whether an unexpired import lock holds the destination chip."""
        return (
            ProjectImportLockDocument.find_one(
                {"project_id": project_id, "chip_id": chip_id, "expires_at": {"$gt": now()}}
            ).run()
            is not None
        )

    def release_import_lock(
        self, *, project_id: str, chip_id: str, import_id: str, epoch: int
    ) -> None:
        """Release the lock this import holds; a lock another import took over is kept."""
        ProjectImportLockDocument.get_collection().update_one(
            {"project_id": project_id, "chip_id": chip_id, "import_id": import_id, "epoch": epoch},
            {"$set": {"expires_at": now()}},
        )

    def get_parameter(
        self,
        *,
        project_id: str,
        chip_id: str,
        target_type: ImportParameterTargetType,
        qid: str,
        name: str,
    ) -> Any:
        """The stored value of one destination parameter, or None when it is absent."""
        document = QubitDocument if target_type == "qubit" else CouplingDocument
        stored = document.get_collection().find_one(
            {"project_id": project_id, "chip_id": chip_id, "qid": qid},
            {f"data.{name}": 1},
        )
        if stored is None:
            return None
        return (stored.get("data") or {}).get(name)

    def insert_record(self, record: ProjectImportRecordModel) -> ProjectImportRecordModel:
        """Store an import audit record and return it as stored."""
        doc = ProjectImportDocument.model_validate(record.model_dump()).insert()
        return self._to_record(doc)

    def append_items(self, *, import_id: str, items: list[ProjectImportItemModel]) -> None:
        """Add written items to a running import's record as soon as they land.

        An import interrupted before its final update still records what it wrote, so a
        later import can complete that work.
        """
        if not items:
            return
        ProjectImportDocument.get_collection().update_one(
            {"import_id": import_id},
            {"$push": {"items": {"$each": [encode_bson(item) for item in items]}}},
        )

    def add_pending_writes(self, *, import_id: str, items: list[ProjectImportItemModel]) -> None:
        """Record the writes a running import is about to make, before it makes them.

        A process that stops right after storing a value, before it records it as applied,
        still leaves the value's fingerprint here for a later import to complete.
        """
        if not items:
            return
        ProjectImportDocument.get_collection().update_one(
            {"import_id": import_id},
            {"$push": {"pending_writes": {"$each": [encode_bson(item) for item in items]}}},
        )

    def finish_record(self, record: ProjectImportRecordModel) -> ProjectImportRecordModel:
        """Replace a running import's items, counts, and status with its final record."""
        doc = ProjectImportDocument.find_one({"import_id": record.import_id}).run()
        if doc is None:
            return self.insert_record(record)
        doc.set(
            {
                "items": record.items,
                "counts": record.counts,
                "chip_created": record.chip_created,
                "provenance_activity_id": record.provenance_activity_id,
                "status": record.status,
                # The final items say what landed; planned writes no longer matter.
                "pending_writes": [],
            }
        )
        return self._to_record(doc)

    def list_records(self, *, project_id: str, limit: int) -> list[ProjectImportRecordModel]:
        """The destination project's most recent import records, newest first."""
        docs = ProjectImportDocument.find(
            {"project_id": project_id},
            sort=[("imported_at", DESCENDING)],
            limit=limit,
        ).run()
        return [self._to_record(doc) for doc in docs]

    def find_record(self, *, project_id: str, import_id: str) -> ProjectImportRecordModel | None:
        """One import record of the destination project."""
        doc = ProjectImportDocument.find_one(
            {"project_id": project_id, "import_id": import_id}
        ).run()
        return self._to_record(doc) if doc is not None else None

    @staticmethod
    def _to_record(doc: ProjectImportDocument) -> ProjectImportRecordModel:
        return ProjectImportRecordModel.model_validate(doc.model_dump(exclude={"id"}))
