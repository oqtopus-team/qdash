"""Where an import reads from: a local project, or a validated calibration archive."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from datetime import datetime

    from qdash.datamodel.chip import ChipModel
    from qdash.datamodel.project_import import ImportParameterTargetType, ImportSourceKind

TargetData = dict[str, dict[str, Any]]

# (qid, parameter name) -> the source's current version entity, or None when unknown.
SourceEntities = dict[tuple[str, str], str | None]


@dataclass(frozen=True)
class LineageRef:
    """Where a destination parameter was last imported from, and what was written."""

    source_project_id: str
    source_chip_id: str
    fingerprint: str
    import_id: str = ""
    imported_at: datetime | None = None
    source_kind: ImportSourceKind = "project"
    source_namespace: str | None = None


@dataclass(frozen=True)
class ImportSource:
    """The identity of an import's source.

    The project and chip IDs of an ``archive`` belong to the deployment that exported it, so
    they are recorded as metadata and never used to look up or authorize a local project.
    """

    source_kind: ImportSourceKind
    source_project_id: str
    source_chip_id: str
    source_namespace: str | None = None
    archive_digest: str | None = None
    exported_at: datetime | None = None

    def is_origin_of(self, lineage: LineageRef) -> bool:
        """Whether an earlier import recorded in ``lineage`` read from this same source.

        Two archives have the same source only when both name the same deployment. Without a
        namespace, equal project IDs may belong to unrelated projects, so nothing matches.
        """
        if (lineage.source_kind, lineage.source_project_id, lineage.source_chip_id) != (
            self.source_kind,
            self.source_project_id,
            self.source_chip_id,
        ):
            return False
        if self.source_kind == "archive":
            return bool(self.source_namespace) and (
                lineage.source_namespace == self.source_namespace
            )
        return True


@dataclass(frozen=True)
class LoadedSource:
    """The chip and parameters read from a source.

    ``external_entities`` holds the parameter version IDs an archive carries. It is None for a
    local project, whose versions are looked up in its provenance instead.
    """

    source: ImportSource
    chip: ChipModel
    targets: dict[ImportParameterTargetType, TargetData]
    external_entities: SourceEntities | None = None
