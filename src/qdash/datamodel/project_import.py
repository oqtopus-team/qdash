"""Domain models for selective cross-project imports and their audit trail."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from qdash.common.utils.datetime import now

ImportTargetType = Literal["chip", "qubit", "coupling"]
ImportParameterTargetType = Literal["qubit", "coupling"]
ImportAction = Literal["import", "unchanged", "conflict", "missing"]
ImportOutcome = Literal["applied", "skipped", "none"]
ImportConflictPolicy = Literal["skip", "overwrite"]
ImportStatus = Literal["completed", "failed"]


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
    """One imported or skipped item with its source identifiers."""

    target_type: ImportTargetType
    qid: str = ""
    parameter_name: str = ""
    action: ImportAction
    outcome: ImportOutcome
    source_value: Any = None
    destination_value: Any = None
    source_calibrated_at: datetime | None = None
    source_execution_id: str = ""
    source_task_id: str = ""
    source_entity_id: str = ""


class ProjectImportRecordModel(BaseModel):
    """Audit record of one cross-project import; ``project_id`` is the destination."""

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
