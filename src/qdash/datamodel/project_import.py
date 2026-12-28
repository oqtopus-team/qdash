"""Domain models for selective cross-project imports and their audit trail."""

from datetime import datetime
from typing import Any, Literal, Self

from pydantic import BaseModel, Field

from qdash.common.utils.datetime import now

ImportTargetType = Literal["chip", "qubit", "coupling"]
ImportParameterTargetType = Literal["qubit", "coupling"]
ImportAction = Literal["import", "unchanged", "conflict", "missing"]
ImportOutcome = Literal["applied", "skipped", "none"]
ImportConflictPolicy = Literal["skip", "overwrite"]
ImportStatus = Literal["running", "completed", "failed"]
ImportSourceKind = Literal["project", "archive"]


class ProjectImportSelectionModel(BaseModel):
    """The resource selection an import was run with."""

    include_chip_metadata: bool = True
    include_parameters: bool = True
    qids: list[str] = Field(default_factory=list)
    coupling_ids: list[str] = Field(default_factory=list)
    parameter_names: list[str] = Field(default_factory=list)


class ProjectImportCountsModel(BaseModel):
    """How many preview items fell into each action and outcome."""

    import_count: int = 0
    unchanged_count: int = 0
    conflict_count: int = 0
    missing_count: int = 0
    applied_count: int = 0
    skipped_count: int = 0


class ProjectImportItemModel(BaseModel):
    """One imported or skipped item.

    Source values and identifiers are kept only for an applied item: a skipped item never
    reached the destination, so its record must not disclose source data to destination
    members who cannot view the source project.
    """

    target_type: ImportTargetType
    qid: str = ""
    parameter_name: str = ""
    action: ImportAction
    outcome: ImportOutcome
    reason: str = ""
    source_value: Any = None
    destination_value: Any = None
    source_calibrated_at: datetime | None = None
    source_execution_id: str | None = None
    source_task_id: str | None = None
    source_entity_id: str | None = None
    written_fingerprint: str | None = Field(
        None, description="Hash of the parameter as written; internal, never returned"
    )

    def redacted(self) -> Self:
        """This item without source data when it was skipped."""
        if self.outcome != "skipped":
            return self
        return self.model_copy(
            update={
                "source_value": None,
                "source_calibrated_at": None,
                "source_execution_id": None,
                "source_task_id": None,
                "source_entity_id": None,
                "written_fingerprint": None,
            }
        )


class ProjectImportRecordModel(BaseModel):
    """Audit record of one import; ``project_id`` is the destination.

    For an ``archive`` source, the source project and chip IDs name resources of the deployment
    that exported it, identified by ``source_namespace``. They are external metadata and never
    refer to a local project, even one with the same ID.
    """

    import_id: str
    project_id: str
    source_project_id: str
    source_chip_id: str
    target_chip_id: str
    actor: str
    actor_user_id: str | None = None
    imported_at: datetime = Field(default_factory=now)
    conflict_policy: ImportConflictPolicy
    selection: ProjectImportSelectionModel
    counts: ProjectImportCountsModel
    items: list[ProjectImportItemModel] = Field(default_factory=list)
    chip_created: bool = False
    provenance_activity_id: str = ""
    status: ImportStatus = "completed"
    source_kind: ImportSourceKind = "project"
    source_namespace: str | None = None
    archive_digest: str | None = None
    exported_at: datetime | None = None


class ProjectImportLineageModel(BaseModel):
    """Where a destination parameter was last imported from, and a hash of what was written."""

    project_id: str
    chip_id: str
    target_type: ImportParameterTargetType
    qid: str
    parameter_name: str
    source_project_id: str
    source_chip_id: str
    fingerprint: str
    import_id: str
    imported_at: datetime = Field(default_factory=now)
    lock_epoch: int | None = None
    source_kind: ImportSourceKind = "project"
    source_namespace: str | None = None
