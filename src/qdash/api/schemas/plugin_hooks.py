"""Schema definitions for the runtime delivery settings of plugin hooks."""

from datetime import UTC, datetime
from typing import Annotated

from pydantic import AfterValidator, AwareDatetime, BaseModel, Field


def _to_utc(value: datetime) -> datetime:
    try:
        return value.astimezone(UTC)
    except OverflowError as err:
        msg = "must be between the years 1 and 9999 in UTC"
        raise ValueError(msg) from err


class PluginHookSetting(BaseModel):
    """An event hook of an enabled plugin and the runtime settings that filter its events."""

    plugin_id: str = Field(description="ID of the plugin that declares the hook")
    plugin_name: str
    hook_name: str = Field(description="Hook name, unique within the plugin")
    subscribed_events: list[str] = Field(
        description=(
            "Event types the hook declares; every event type QDash emits when it subscribes to all"
        )
    )
    subscribes_to_all: bool = Field(description="Whether the hook receives every event type")
    enabled: bool = Field(description="Whether events are delivered at all; true by default")
    muted_until: datetime | None = Field(
        description="When a temporary mute ends, possibly in the past; null when none was set"
    )
    is_muted: bool = Field(description="Whether muted_until is still in the future")
    events: list[str] | None = Field(
        description="Only event types delivered; null leaves the choice to the plugin"
    )
    is_overridden: bool = Field(description="Whether a runtime override is stored")
    updated_at: datetime | None = Field(description="When the override last changed")
    updated_by: str | None = Field(description="Username of who last changed the override")


class ListPluginHooksResponse(BaseModel):
    """The event hooks of the enabled plugins, in plugin ID and hook name order."""

    hooks: list[PluginHookSetting]


class UpdatePluginHookRequest(BaseModel):
    """The complete new settings of a hook; an omitted optional field is cleared."""

    enabled: bool = Field(description="False stops every delivery to the hook")
    muted_until: Annotated[AwareDatetime, AfterValidator(_to_utc)] | None = Field(
        default=None,
        description="Deliver nothing before this time, given with a UTC offset; null unmutes",
    )
    events: list[str] | None = Field(
        default=None,
        description=(
            "Deliver only these event types, which the hook must subscribe to; an empty list "
            "delivers none, and null leaves the choice to the plugin"
        ),
    )
