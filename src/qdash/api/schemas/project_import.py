"""Schemas for selective cross-project imports."""

from datetime import datetime
from typing import Annotated, Any, Self

from pydantic import BaseModel, BeforeValidator, Field, field_validator, model_validator

from qdash.common.utils.chip_id import validate_chip_id
from qdash.common.utils.datetime import ensure_timezone
from qdash.datamodel.project_import import (
    ImportAction,
    ImportConflictPolicy,
    ImportOutcome,
    ImportSourceKind,
    ImportStatus,
    ImportTargetType,
)

_ID_PATTERN = r"^[A-Za-z0-9_.-]+$"
_MAX_SELECTION = 2048
MAX_IMPORT_ITEMS = 10_000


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

    @model_validator(mode="after")
    def _valid_destination_chip(self) -> Self:
        # The destination chip may be created, and a chip ID names configuration directories,
        # so it must be a safe chip ID; "." or "template" never is.
        validate_chip_id(self.resolved_target_chip_id)
        return self

    @property
    def resolved_target_chip_id(self) -> str:
        """The destination chip ID."""
        return self.target_chip_id or self.source_chip_id


class ProjectImportApplyRequest(ProjectImportRequest):
    """An import request, optionally bound to the preview it was reviewed from."""

    preview_token: str | None = Field(
        None,
        max_length=128,
        description=(
            "The preview_token of the reviewed preview; the import is refused with 409 when "
            "the source or destination has changed since"
        ),
    )

    def selection(self) -> ProjectImportRequest:
        """The request without its preview binding."""
        return ProjectImportRequest.model_validate(self.model_dump(exclude={"preview_token"}))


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
    blocked: bool = Field(
        False,
        description=(
            "Never written under any conflict policy, for example for an incompatible unit"
        ),
    )
    problem: str | None = Field(
        None,
        description=(
            "Why the source value cannot be imported, such as NaN; an import that would "
            "write it is refused"
        ),
    )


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
    repair_count: int = Field(
        0,
        description=(
            "Unchanged values whose records an earlier interrupted import left unfinished; "
            "an import completes them"
        ),
    )
    preview_token: str = Field(
        ..., description="Digest of the previewed state; pass it to apply to detect changes"
    )


class ProjectImportResultItem(BaseModel):
    """One applied or skipped item of an import.

    A skipped item carries no source value or identifiers, since it never reached the
    destination and destination members may not be able to view the source project.
    """

    target_type: ImportTargetType
    qid: str = ""
    parameter_name: str = ""
    action: ImportAction
    outcome: ImportOutcome
    reason: str = ""
    source_value: Any = None
    destination_value: Any = None
    source_calibrated_at: OptionalUtcDatetime = None
    source_execution_id: str | None = None
    source_task_id: str | None = None
    source_entity_id: str | None = None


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
        "completed",
        description=(
            "running while the import writes, failed when it stopped after writing some items"
        ),
    )
    source_kind: ImportSourceKind = Field(
        "project",
        description=(
            "project for a local project, archive for an uploaded archive, whose source "
            "project and chip IDs belong to the deployment that exported it"
        ),
    )
    source_namespace: str | None = Field(
        None, description="Deployment an archive was exported from"
    )
    archive_digest: str | None = Field(None, description="SHA-256 of the imported archive")
    exported_at: OptionalUtcDatetime = Field(None, description="When the archive was exported")


class ProjectImportRecordResponse(ProjectImportSummary):
    """An import audit record with its applied and skipped items."""

    items: list[ProjectImportResultItem]


class ProjectImportListResponse(BaseModel):
    """Recent imports into a project, newest first."""

    imports: list[ProjectImportSummary]
    total: int


class _CalibrationSelection(BaseModel):
    """The resource selection shared by archive exports and imports."""

    include_chip_metadata: bool = Field(True, description="Include chip size and topology")
    include_parameters: bool = Field(True, description="Include calibration parameters")
    qids: list[str] = Field(
        default_factory=list, max_length=_MAX_SELECTION, description="Qubit IDs to include"
    )
    coupling_ids: list[str] = Field(
        default_factory=list, max_length=_MAX_SELECTION, description="Coupling IDs to include"
    )
    parameter_names: list[str] = Field(
        default_factory=list, max_length=_MAX_SELECTION, description="Parameter names to include"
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


class ProjectExportRequest(_CalibrationSelection):
    """What to export from the project in the path as a calibration archive.

    Empty ``qids`` and ``coupling_ids`` select every qubit and coupling of the chip; an empty
    ``parameter_names`` selects every current parameter of each selected target. The archive
    always names the chip's size and topology, which an import needs to check compatibility.
    """

    chip_id: str = Field(
        ..., min_length=1, max_length=128, pattern=_ID_PATTERN, description="Chip to export"
    )

    @field_validator("chip_id")
    @classmethod
    def _valid_chip_id(cls, value: str) -> str:
        return validate_chip_id(value)

    def to_import_request(self, project_id: str) -> ProjectImportRequest:
        """The same selection as an import reading from ``project_id``."""
        return ProjectImportRequest(
            source_project_id=project_id,
            source_chip_id=self.chip_id,
            **self.model_dump(exclude={"chip_id"}),
        )


class ProjectArchiveImportOptions(_CalibrationSelection):
    """What to import from an uploaded archive, and how to treat conflicts.

    Empty lists select everything the archive holds.
    """

    target_chip_id: str | None = Field(
        None,
        min_length=1,
        max_length=128,
        pattern=_ID_PATTERN,
        description="Destination chip; defaults to the archive's chip ID",
    )
    conflict_policy: ImportConflictPolicy = Field(
        "skip", description="Whether to overwrite destination values that differ"
    )

    @field_validator("target_chip_id")
    @classmethod
    def _valid_target_chip_id(cls, value: str | None) -> str | None:
        return value if value is None else validate_chip_id(value)

    def to_import_request(
        self, *, source_project_id: str, source_chip_id: str
    ) -> ProjectImportRequest:
        """The same selection as an import reading from the archive's project and chip."""
        return ProjectImportRequest(
            source_project_id=source_project_id,
            source_chip_id=source_chip_id,
            **self.model_dump(include=set(ProjectArchiveImportOptions.model_fields)),
        )


class ProjectArchiveImportApplyRequest(ProjectArchiveImportOptions):
    """An import of a previewed archive, bound to the reviewed preview."""

    archive_id: str = Field(
        ..., min_length=1, max_length=64, description="The archive_id of the preview"
    )
    preview_token: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description=(
            "The preview_token of the reviewed preview; the import is refused with 409 when "
            "the selection or destination has changed since"
        ),
    )


class ProjectArchiveImportPreviewResponse(ProjectImportPreviewResponse):
    """A preview of an archive import; the archive stays staged for a short time.

    The source project and chip IDs belong to the deployment that exported the archive.
    """

    archive_id: str = Field(
        ..., description="Identifies the staged archive to preview again or apply"
    )
    source_kind: ImportSourceKind = "archive"
    source_namespace: str | None = Field(
        None, description="Deployment the archive was exported from"
    )
    archive_digest: str = Field(..., description="SHA-256 of the uploaded archive")
    exported_at: UtcDatetime
    source_qdash_version: str = Field(..., description="QDash version that wrote the archive")
