"""Persistence for selective cross-project imports.

Reads a chip's calibration targets in any project, writes imported parameters into the
destination project, and stores the import's audit record and per-parameter lineage.
Writes are always scoped to the destination project passed by the caller.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pymongo import ASCENDING, DESCENDING

from qdash.common.utils.datetime import now
from qdash.datamodel.coupling import CouplingModel
from qdash.datamodel.project_import import (
    ImportParameterTargetType,
    ProjectImportLineageModel,
    ProjectImportRecordModel,
)
from qdash.datamodel.qubit import QubitModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.chip import ChipDocument
from qdash.dbmodel.coupling import CouplingDocument
from qdash.dbmodel.coupling_history import CouplingHistoryDocument
from qdash.dbmodel.odm import encode_bson
from qdash.dbmodel.project_import import ProjectImportDocument, ProjectImportLineageDocument
from qdash.dbmodel.qubit import QubitDocument
from qdash.dbmodel.qubit_history import QubitHistoryDocument

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from datetime import datetime

LineageKey = tuple[ImportParameterTargetType, str, str]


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
        expected: Mapping[str, dict[str, Any] | None] | None,
        on_written: Callable[[str], None],
    ) -> set[str]:
        """Set each named parameter of a target atomically, creating the target when missing.

        Each parameter is replaced as a whole with its own ``$set``, so no field of the
        previous destination value survives next to the imported one and concurrent changes
        to other parameters are kept. With ``expected``, a parameter is written only while
        the destination still holds the value the caller observed (``None`` for absent);
        without it every parameter is written. ``on_written`` runs after each stored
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
            condition = dict(key)
            if expected is not None:
                # None matches a missing or null parameter; a dict matches it exactly.
                condition[f"data.{name}"] = encode_bson(expected.get(name))
            result = collection.update_one(
                condition,
                {
                    "$set": {
                        f"data.{name}": encode_bson(value),
                        "user_id": user_id,
                        "username": username,
                        "system_info.updated_at": now(),
                    }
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
        """Record the target's daily history snapshot from its current stored state."""
        document = QubitDocument if target_type == "qubit" else CouplingDocument
        doc = document.find_one({"project_id": project_id, "chip_id": chip_id, "qid": qid}).run()
        if doc is None:
            return
        if target_type == "qubit":
            QubitHistoryDocument.create_history(
                QubitModel(
                    project_id=project_id,
                    user_id=user_id,
                    qid=qid,
                    chip_id=chip_id,
                    status=doc.status,
                    data=doc.data,
                    username=username,
                )
            )
        else:
            CouplingHistoryDocument.create_history(
                CouplingModel(
                    project_id=project_id,
                    user_id=user_id,
                    qid=qid,
                    chip_id=chip_id,
                    status=doc.status,
                    data=doc.data,
                    username=username,
                )
            )

    def update_chip_metadata(
        self, *, project_id: str, chip_id: str, size: int, topology_id: str | None
    ) -> bool:
        """Set a destination chip's size and topology; False when the chip does not exist."""
        result = ChipDocument.get_collection().update_one(
            {"project_id": project_id, "chip_id": chip_id},
            {"$set": {"size": size, "topology_id": topology_id, "system_info.updated_at": now()}},
        )
        return result.matched_count > 0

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

    def save_lineage(self, lineage: ProjectImportLineageModel) -> None:
        """Insert or replace the lineage of one destination parameter."""
        doc = ProjectImportLineageDocument.model_validate(lineage.model_dump())
        existing = ProjectImportLineageDocument.find_one(
            {
                "project_id": lineage.project_id,
                "chip_id": lineage.chip_id,
                "target_type": lineage.target_type,
                "qid": lineage.qid,
                "parameter_name": lineage.parameter_name,
            }
        ).run()
        if existing is not None:
            doc.id = existing.id
        doc.save()

    def latest_failed_writes(
        self,
        *,
        project_id: str,
        source_project_id: str,
        source_chip_id: str,
        target_chip_id: str,
    ) -> dict[LineageKey, tuple[str, datetime]]:
        """Parameters failed imports from one source wrote, with the latest such import.

        Maps each parameter to the ID and time of the most recent failed import from
        ``source_project_id``/``source_chip_id`` into the chip that recorded it as applied.
        """
        docs = ProjectImportDocument.find(
            {
                "project_id": project_id,
                "source_project_id": source_project_id,
                "source_chip_id": source_chip_id,
                "target_chip_id": target_chip_id,
                "status": "failed",
            },
            sort=[("imported_at", ASCENDING)],
        ).run()
        writes: dict[LineageKey, tuple[str, datetime]] = {}
        for doc in docs:
            for item in doc.items:
                if item.outcome == "applied" and item.target_type != "chip":
                    writes[(item.target_type, item.qid, item.parameter_name)] = (
                        doc.import_id,
                        doc.imported_at,
                    )
        return writes

    def insert_record(self, record: ProjectImportRecordModel) -> ProjectImportRecordModel:
        """Store an import audit record and return it as stored."""
        doc = ProjectImportDocument.model_validate(record.model_dump()).insert()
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
