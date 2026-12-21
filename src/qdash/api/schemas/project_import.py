"""Schemas for selective cross-project imports."""

from datetime import datetime
from typing import Annotated, Any, Self

from pydantic import BaseModel, BeforeValidator, Field, field_validator, model_validator

from qdash.common.utils.datetime import ensure_timezone
from qdash.datamodel.project_import import (
    ImportAction,
    ImportConflictPolicy,
    ImportOutcome,
    ImportStatus,
    ImportTargetType,
)

_ID_PATTERN = r"^[A-Za-z0-9_.-]+$"
_MAX_SELECTION = 2048


def _as_utc(value: object) -> object:
    # MongoDB returns naive UTC datetimes; attach the zone so clients get an aware value.
    if isinstance(value, datetime):
        return ensure_timezone(value)
    return value


UtcDatetime = Annotated[datetime, BeforeValidator(_as_utc)]
OptionalUtcDatetime = Annotated[datetime | None, BeforeValidator(_as_utc)]


def _dedupe(values: list[str]) -> list[str]:
    return list(dict.fromkeys(value.strip() for value in values if value.strip()))


class ProjectImportRequest(BaseModel):
    """What to import from a source project into the destination project in the path.

    Empty ``qids`` and ``coupling_ids`` select every qubit and coupling of the source chip;
    an empty ``parameter_names`` selects every current parameter of each selected target.
    """

    source_project_id: str = Field(..., min_length=1, description="Project to import from")
    source_chip_id: str = Field(
        ..., min_length=1, max_length=128, pattern=_ID_PATTERN, description="Source chip"
    )
    target_chip_id: str | None = Field(
        None,
        min_length=1,
        max_length=128,
        pattern=_ID_PATTERN,
        description="Destination chip; defaults to the source chip ID",
    )
    include_chip_metadata: bool = Field(
        True, description="Compare and import chip size and topology"
    )
    include_parameters: bool = Field(True, description="Import calibration parameters")
    qids: list[str] = Field(
        default_factory=list, max_length=_MAX_SELECTION, description="Qubit IDs to import"
    )
    coupling_ids: list[str] = Field(
        default_factory=list, max_length=_MAX_SELECTION, description="Coupling IDs to import"
    )
    parameter_names: list[str] = Field(
        default_factory=list, max_length=_MAX_SELECTION, description="Parameter names to import"
    )
    conflict_policy: ImportConflictPolicy = Field(
        "skip", description="Whether to overwrite destination values that differ"
    )

    @field_validator("qids", "coupling_ids", "parameter_names")
    @classmethod
    def _normalize_list(cls, values: list[str]) -> list[str]:
        return _dedupe(values)

    @model_validator(mode="after")
    def _selects_something(self) -> Self:
        if not (self.include_chip_metadata or self.include_parameters):
            msg = "Select chip metadata, calibration parameters, or both"
            raise ValueError(msg)
        return self

    @property
    def resolved_target_chip_id(self) -> str:
        """The destination chip ID."""
        return self.target_chip_id or self.source_chip_id


class ProjectImportPreviewItem(BaseModel):
    """One chip, qubit parameter, or coupling parameter and what an import does with it."""

    target_type: ImportTargetType
    qid: str = Field("", description="Qubit or coupling ID; empty for the chip")
    parameter_name: str = Field("", description="Parameter name; empty for the chip")
    action: ImportAction
    source_value: Any = None
    destination_value: Any = None
    source_unit: str = ""
    destination_unit: str = ""
    source_calibrated_at: OptionalUtcDatetime = None
    destination_calibrated_at: OptionalUtcDatetime = None
    reason: str = Field("", description="Why the item has this action")


class ProjectImportCounts(BaseModel):
    """How many items fall into each action, and after an import, each outcome."""

    import_count: int = 0
    unchanged_count: int = 0
    conflict_count: int = 0
    missing_count: int = 0
    applied_count: int = 0
    skipped_count: int = 0


class ProjectImportPreviewResponse(BaseModel):
    """A deterministic preview of an import; nothing is written."""

    destination_project_id: str
    source_project_id: str
    source_chip_id: str
    target_chip_id: str
    target_chip_exists: bool
    conflict_policy: ImportConflictPolicy
    counts: ProjectImportCounts
    items: list[ProjectImportPreviewItem]


class ProjectImportResultItem(BaseModel):
    """One applied or skipped item of an import."""

    target_type: ImportTargetType
    qid: str = ""
    parameter_name: str = ""
    action: ImportAction
    outcome: ImportOutcome
    source_value: Any = None
    destination_value: Any = None
    source_calibrated_at: OptionalUtcDatetime = None
    source_execution_id: str = ""
    source_task_id: str = ""
    source_entity_id: str = ""


class ProjectImportSelection(BaseModel):
    """The resource selection an import was run with."""

    include_chip_metadata: bool
    include_parameters: bool
    qids: list[str]
    coupling_ids: list[str]
    parameter_names: list[str]


class ProjectImportSummary(BaseModel):
    """An import audit record without its items."""

    import_id: str
    destination_project_id: str
    source_project_id: str
    source_chip_id: str
    target_chip_id: str
    actor: str
    imported_at: UtcDatetime
    conflict_policy: ImportConflictPolicy
    selection: ProjectImportSelection
    counts: ProjectImportCounts
    chip_created: bool
    provenance_activity_id: str
    status: ImportStatus = Field(
        "completed", description="failed when the import stopped after writing some items"
    )


class ProjectImportRecordResponse(ProjectImportSummary):
    """An import audit record with its applied and skipped items."""

    items: list[ProjectImportResultItem]


class ProjectImportListResponse(BaseModel):
    """Recent imports into a project, newest first."""

    imports: list[ProjectImportSummary]
    total: int
