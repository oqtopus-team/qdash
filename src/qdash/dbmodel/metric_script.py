"""Metric script document."""

from typing import Annotated, ClassVar
from uuid import uuid4

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, IndexModel

from qdash.datamodel.metric_script import (
    MetricInfo,
    MetricScriptRevision,
    MetricScriptStatus,
    MetricScriptVisibility,
    ScriptDiagnostic,
    ScriptPin,
)
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.odm import Document


def _new_script_id() -> str:
    return f"ms_{uuid4().hex[:12]}"


class MetricScriptDocument(Document):
    """A user-authored Python metric script with its revision history.

    ``source`` is the latest saved text. ``active_*`` describe the last revision that
    validated ("last good"); a failed save leaves them unchanged.

    ``pins`` is the authority on which revisions dashboards depend on: revision eviction,
    unsharing and deletion decide from it. ``version`` counts every write to the document,
    including pin changes, so a compare-and-set save on it fails when a dashboard pinned or
    unpinned a revision after the save read the script.
    """

    project_id: Annotated[str, Field(description="Owning project identifier")]
    script_id: Annotated[
        str, Field(default_factory=_new_script_id, description="Project-unique ID")
    ]
    user_id: Annotated[str | None, Field(default=None, description="Owner user ID")]
    username: Annotated[str, Field(description="Owner username snapshot")]
    name: Annotated[str, Field(description="Display name")]
    description: Annotated[str, Field(default="", description="Free-form description")]
    visibility: Annotated[
        MetricScriptVisibility,
        Field(
            default="private",
            description="'private' (owner only) or 'project' (all project members)",
        ),
    ]
    source: Annotated[str, Field(description="Latest saved source text")]
    revision: Annotated[
        int, Field(default=1, description="Latest revision; increments on every save")
    ]
    status: Annotated[MetricScriptStatus, Field(description="Validation status of the latest save")]
    diagnostics: Annotated[
        list[ScriptDiagnostic],
        Field(default_factory=list, description="Problems found in the latest save"),
    ]
    active_revision: Annotated[
        int | None,
        Field(default=None, description="Last revision that validated; None if none did"),
    ]
    active_source: Annotated[
        str | None, Field(default=None, description="Source of the active revision")
    ]
    metrics: Annotated[
        list[MetricInfo], Field(default_factory=list, description="Catalog of the active revision")
    ]
    revisions: Annotated[
        list[MetricScriptRevision],
        Field(default_factory=list, description="Saved revisions, oldest first"),
    ]
    pins: Annotated[
        dict[str, ScriptPin],
        Field(
            default_factory=dict,
            description="Revisions pinned by dashboards, keyed by dashboard ID",
        ),
    ]
    version: Annotated[
        int, Field(default=0, description="Write counter; incremented by every write")
    ]
    template_id: Annotated[
        str | None, Field(default=None, description="Template the script was created from, if any")
    ]
    system_info: Annotated[
        SystemInfoModel,
        Field(default_factory=SystemInfoModel, description="Created/updated timestamps"),
    ]

    class Settings:
        """Settings for the document."""

        name = "metric_script"
        indexes: ClassVar = [
            IndexModel(
                [("project_id", ASCENDING), ("script_id", ASCENDING)],
                unique=True,
                name="project_script_unique",
            ),
            IndexModel([("project_id", ASCENDING), ("visibility", ASCENDING)]),
            IndexModel([("project_id", ASCENDING), ("user_id", ASCENDING)]),
            IndexModel([("project_id", ASCENDING), ("template_id", ASCENDING)]),
        ]

    model_config = ConfigDict(from_attributes=True)

    def find_revision(self, revision: int) -> MetricScriptRevision | None:
        """Return a stored revision by number."""
        return next((item for item in self.revisions if item.revision == revision), None)

    def pinned_revisions(self) -> set[int]:
        """Every revision pinned by any dashboard."""
        return {revision for pin in self.pins.values() for revision in pin.revisions}
