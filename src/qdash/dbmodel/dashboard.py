"""Dashboard document."""

from typing import Annotated, ClassVar
from uuid import uuid4

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, IndexModel

from qdash.datamodel.dashboard import DashboardPanelModel, DashboardVisibility
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.odm import Document


def _new_dashboard_id() -> str:
    return f"dash_{uuid4().hex[:12]}"


class DashboardDocument(Document):
    """A dashboard composed of panels by a project member."""

    project_id: Annotated[str, Field(description="Owning project identifier")]
    dashboard_id: Annotated[
        str,
        Field(default_factory=_new_dashboard_id, description="Project-unique dashboard identifier"),
    ]
    user_id: Annotated[str | None, Field(default=None, description="Owner user ID")]
    username: Annotated[str, Field(description="Owner username snapshot")]
    name: Annotated[str, Field(description="Display name")]
    description: Annotated[str, Field(default="", description="Free-form description")]
    visibility: Annotated[
        DashboardVisibility,
        Field(
            default="private",
            description="'private' (owner only) or 'project' (all project members)",
        ),
    ]
    chip_id: Annotated[str | None, Field(default=None, description="Default chip the panels read")]
    panels: Annotated[list[DashboardPanelModel], Field(default_factory=list, description="Panels")]
    version: Annotated[
        int, Field(default=0, description="Write counter; incremented by every save")
    ]
    system_info: Annotated[
        SystemInfoModel,
        Field(default_factory=SystemInfoModel, description="Created/updated timestamps"),
    ]

    class Settings:
        """Settings for the document."""

        name = "dashboard"
        indexes: ClassVar = [
            IndexModel(
                [("project_id", ASCENDING), ("dashboard_id", ASCENDING)],
                unique=True,
                name="project_dashboard_unique",
            ),
            IndexModel([("project_id", ASCENDING), ("visibility", ASCENDING)]),
            IndexModel([("project_id", ASCENDING), ("user_id", ASCENDING)]),
        ]

    model_config = ConfigDict(from_attributes=True)
