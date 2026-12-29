"""Document model for the runtime delivery settings of plugin hooks."""

from datetime import datetime
from typing import Annotated, ClassVar

from pydantic import AfterValidator, ConfigDict, Field
from pymongo import ASCENDING, IndexModel

from qdash.common.utils.datetime import ensure_timezone, now
from qdash.datamodel.field_types import TimezoneAwareDatetime
from qdash.dbmodel.odm import Document


class PluginHookSettingDocument(Document):
    """An administrator's runtime override of the events one plugin hook receives.

    It holds no secret: credentials stay in the deployment configuration.
    """

    plugin_id: Annotated[str, Field(description="ID of the plugin that declares the hook")]
    hook_name: Annotated[str, Field(description="Name of the hook within the plugin")]
    enabled: Annotated[bool, Field(default=True, description="False stops every delivery")]
    muted_until: Annotated[
        TimezoneAwareDatetime,
        Field(default=None, description="No delivery before this time; None when not muted"),
    ]
    events: Annotated[
        list[str] | None,
        Field(default=None, description="Only event types delivered; None defers to the plugin"),
    ]
    updated_at: Annotated[
        datetime,
        AfterValidator(ensure_timezone),
        Field(default_factory=now, description="Last change"),
    ]
    updated_by: Annotated[
        str | None, Field(default=None, description="Username of who changed it last")
    ]

    model_config = ConfigDict(from_attributes=True)

    class Settings:
        """Mongo metadata."""

        name = "plugin_hook_settings"
        indexes: ClassVar = [
            IndexModel(
                [("plugin_id", ASCENDING), ("hook_name", ASCENDING)],
                unique=True,
                name="plugin_hook_unique_idx",
            )
        ]
