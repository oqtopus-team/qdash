"""Runtime delivery settings of plugin hooks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from qdash.common.utils.datetime import now
from qdash.dbmodel.plugin_hook_policy import invalidate_hook_settings_cache
from qdash.dbmodel.workspace.plugin_hook_setting import PluginHookSettingDocument

if TYPE_CHECKING:
    from datetime import datetime


@dataclass(frozen=True, slots=True)
class PluginHookOverride:
    """The stored override of one plugin hook."""

    plugin_id: str
    hook_name: str
    enabled: bool
    muted_until: datetime | None
    events: list[str] | None
    updated_at: datetime
    updated_by: str | None


def _override(document: PluginHookSettingDocument) -> PluginHookOverride:
    return PluginHookOverride(
        plugin_id=document.plugin_id,
        hook_name=document.hook_name,
        enabled=document.enabled,
        muted_until=document.muted_until,
        events=document.events,
        updated_at=document.updated_at,
        updated_by=document.updated_by,
    )


class MongoPluginHookSettingRepository:
    """Read and write hook overrides; each write applies to this process's next event."""

    def list_overrides(self) -> list[PluginHookOverride]:
        """Every stored override, those of plugins no longer enabled included."""
        return [_override(document) for document in PluginHookSettingDocument.find_all().run()]

    def upsert(
        self,
        plugin_id: str,
        hook_name: str,
        *,
        enabled: bool,
        muted_until: datetime | None,
        events: list[str] | None,
        updated_by: str,
    ) -> PluginHookOverride:
        """Replace the hook's override, creating it on first use."""
        document = PluginHookSettingDocument(
            plugin_id=plugin_id,
            hook_name=hook_name,
            enabled=enabled,
            muted_until=muted_until,
            events=events,
            updated_at=now(),
            updated_by=updated_by,
        ).upsert_by(("plugin_id", "hook_name"))
        invalidate_hook_settings_cache()
        return _override(document)

    def delete(self, plugin_id: str, hook_name: str) -> None:
        """Remove the hook's override, if there is one."""
        PluginHookSettingDocument.find(
            {"plugin_id": plugin_id, "hook_name": hook_name}
        ).delete().run()
        invalidate_hook_settings_cache()
