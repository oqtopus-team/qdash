"""Audit and lineage documents for selective cross-project imports."""

from datetime import datetime
from typing import Annotated, ClassVar

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, DESCENDING, IndexModel

from qdash.common.utils.datetime import now
from qdash.datamodel.project_import import (
    ImportConflictPolicy,
    ImportParameterTargetType,
    ImportSourceKind,
    ImportStatus,
    ProjectImportCountsModel,
    ProjectImportItemModel,
    ProjectImportSelectionModel,
)
from qdash.dbmodel.odm import Document


class ProjectImportDocument(Document):
    """Audit record of one cross-project import into the destination project."""

    import_id: Annotated[str, Field(description="Import identifier")]
    project_id: Annotated[str, Field(description="Destination project identifier")]
    source_project_id: Annotated[str, Field(description="Source project identifier")]
    source_chip_id: Annotated[str, Field(description="Source chip identifier")]
    target_chip_id: Annotated[str, Field(description="Destination chip identifier")]
    actor: Annotated[str, Field(description="Username of the user who ran the import")]
    actor_user_id: Annotated[str | None, Field(default=None, description="Actor user ID")]
    imported_at: Annotated[datetime, Field(default_factory=now, description="Import time")]
    conflict_policy: Annotated[ImportConflictPolicy, Field(description="Conflict policy")]
    selection: Annotated[ProjectImportSelectionModel, Field(description="Resource selection")]
    counts: Annotated[ProjectImportCountsModel, Field(description="Summary counts")]
    items: Annotated[
        list[ProjectImportItemModel],
        Field(default_factory=list, description="Applied and skipped items"),
    ]
    pending_writes: Annotated[
        list[ProjectImportItemModel],
        Field(
            default_factory=list,
            description="Writes a running import planned; internal, cleared when it finishes",
        ),
    ]
    chip_created: Annotated[bool, Field(default=False, description="Destination chip created")]
    provenance_activity_id: Annotated[
        str, Field(default="", description="Provenance activity recorded in the destination")
    ]
    status: Annotated[
        ImportStatus,
        Field(
            default="completed",
            description="running until the import finishes, then completed or failed",
        ),
    ]
    source_kind: Annotated[
        ImportSourceKind,
        Field(default="project", description="Local project or uploaded archive"),
    ]
    source_namespace: Annotated[
        str | None,
        Field(default=None, description="Deployment an archive was exported from"),
    ]
    archive_digest: Annotated[
        str | None, Field(default=None, description="SHA-256 of the imported archive file")
    ]
    exported_at: Annotated[
        datetime | None, Field(default=None, description="When the archive was exported")
    ]

    model_config = ConfigDict(from_attributes=True)

    class Settings:
        """Mongo metadata."""

        name = "project_import"
        indexes: ClassVar = [
            IndexModel([("import_id", ASCENDING)], unique=True),
            IndexModel([("project_id", ASCENDING), ("imported_at", DESCENDING)]),
        ]


class ProjectImportLineageDocument(Document):
    """The source of a destination parameter's last import.

    ``fingerprint`` hashes the parameter as it was written. A destination parameter whose
    current fingerprint still matches has not been changed locally since the import, so a
    newer source value can replace it without a conflict.
    """

    project_id: Annotated[str, Field(description="Destination project identifier")]
    chip_id: Annotated[str, Field(description="Destination chip identifier")]
    target_type: Annotated[ImportParameterTargetType, Field(description="Target type")]
    qid: Annotated[str, Field(description="Qubit or coupling identifier")]
    parameter_name: Annotated[str, Field(description="Parameter name")]
    source_project_id: Annotated[str, Field(description="Source project identifier")]
    source_chip_id: Annotated[str, Field(description="Source chip identifier")]
    fingerprint: Annotated[str, Field(description="Hash of the imported parameter")]
    import_id: Annotated[str, Field(description="Import that wrote the parameter")]
    imported_at: Annotated[datetime, Field(default_factory=now, description="Import time")]
    lock_epoch: Annotated[
        int | None,
        Field(default=None, description="Epoch of the import lock the lineage was written under"),
    ]
    source_kind: Annotated[
        ImportSourceKind,
        Field(default="project", description="Local project or uploaded archive"),
    ]
    source_namespace: Annotated[
        str | None,
        Field(default=None, description="Deployment an archive was exported from"),
    ]

    model_config = ConfigDict(from_attributes=True)

    class Settings:
        """Mongo metadata."""

        name = "project_import_lineage"
        indexes: ClassVar = [
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("chip_id", ASCENDING),
                    ("target_type", ASCENDING),
                    ("qid", ASCENDING),
                    ("parameter_name", ASCENDING),
                ],
                unique=True,
            ),
        ]


class ProjectImportLockDocument(Document):
    """Holds a destination chip for one running import at a time.

    Imports into the same destination chip would otherwise interleave their values, lineage,
    and provenance. ``expires_at`` lets an interrupted import's lock be taken over. The
    document of a chip is kept after release, so ``epoch`` grows with every acquisition and
    fences the writes of an import whose lock was taken over.
    """

    project_id: Annotated[str, Field(description="Destination project identifier")]
    chip_id: Annotated[str, Field(description="Destination chip identifier")]
    import_id: Annotated[str, Field(description="Import holding the lock")]
    expires_at: Annotated[datetime, Field(description="When the lock lapses")]
    epoch: Annotated[int, Field(default=0, description="Acquisitions so far; fences old holders")]

    model_config = ConfigDict(from_attributes=True)

    class Settings:
        """Mongo metadata."""

        name = "project_import_lock"
        indexes: ClassVar = [
            IndexModel([("project_id", ASCENDING), ("chip_id", ASCENDING)], unique=True),
        ]
