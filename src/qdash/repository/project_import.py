"""Persistence for selective cross-project imports.

Reads a chip's calibration targets in any project, writes imported parameters into the
destination project, and stores the import's audit record and per-parameter lineage.
Writes are always scoped to the destination project passed by the caller.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pymongo import ASCENDING, DESCENDING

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
from qdash.dbmodel.project_import import ProjectImportDocument, ProjectImportLineageDocument
from qdash.dbmodel.qubit import QubitDocument
from qdash.dbmodel.qubit_history import QubitHistoryDocument

if TYPE_CHECKING:
    from collections.abc import Callable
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

    def replace_parameters(
        self,
        *,
        project_id: str,
        chip_id: str,
        target_type: ImportParameterTargetType,
        qid: str,
        username: str,
        user_id: str | None,
        parameters: dict[str, dict[str, Any]],
        on_saved: Callable[[], None] | None = None,
    ) -> None:
        """Replace each named parameter of a target, creating the target when missing.

        Each parameter is replaced as a whole rather than merged, so no field of the previous
        destination value survives next to the imported one. A history snapshot is recorded
        like any other calibration update. ``on_saved`` runs once the values are stored and
        before the snapshot, so a caller can account for them even if the snapshot fails.
        """
        document = QubitDocument if target_type == "qubit" else CouplingDocument
        doc = document.find_one({"project_id": project_id, "chip_id": chip_id, "qid": qid}).run()
        if doc is None:
            doc = document(
                project_id=project_id,
                user_id=user_id,
                username=username,
                chip_id=chip_id,
                qid=qid,
                status="active",
                data={name: dict(value) for name, value in parameters.items()},
                system_info=SystemInfoModel(),
            )
            doc.insert()
        else:
            data = dict(doc.data or {})
            data.update({name: dict(value) for name, value in parameters.items()})
            doc.data = data
            doc.user_id = user_id
            doc.username = username
            doc.system_info.update_time()
            doc.save()
        if on_saved is not None:
            on_saved()
        if target_type == "qubit":
            QubitHistoryDocument.create_history(
                QubitModel(
                    project_id=project_id,
                    user_id=user_id,
                    qid=qid,
                    chip_id=chip_id,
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
                    data=doc.data,
                    username=username,
                )
            )

    def update_chip_metadata(
        self, *, project_id: str, chip_id: str, size: int, topology_id: str | None
    ) -> bool:
        """Set a destination chip's size and topology; False when the chip does not exist."""
        doc = ChipDocument.find_one({"project_id": project_id, "chip_id": chip_id}).run()
        if doc is None:
            return False
        doc.size = size
        doc.topology_id = topology_id
        doc.system_info.update_time()
        doc.save()
        return True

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
