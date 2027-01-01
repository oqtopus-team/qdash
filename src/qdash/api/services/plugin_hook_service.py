"""Read and change which events the hooks of enabled plugins receive at run time."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from qdash.api.lib.errors import NotFoundError, ValidationError
from qdash.api.schemas.plugin_hooks import ListPluginHooksResponse, PluginHookSetting
from qdash.common.plugins import ALL_EVENTS, discover_plugins_with_errors
from qdash.common.utils.datetime import now
from qdash.plugin_sdk import (
    AgentInterventionEvent,
    AgentSessionEvent,
    ExecutionCompletedEvent,
    ExecutionStartedEvent,
    ForumPostCreatedEvent,
    ForumReplyCreatedEvent,
    ForumStatusChangedEvent,
    ParametersUpdatedEvent,
    TaskCompletedEvent,
    TaskFailedEvent,
)

if TYPE_CHECKING:
    from qdash.api.schemas.plugin_hooks import UpdatePluginHookRequest
    from qdash.plugin_sdk import HookSpec, PluginEvent, PluginSpec
    from qdash.repository.plugin_hook_setting import (
        MongoPluginHookSettingRepository,
        PluginHookOverride,
    )

_EMITTED_EVENTS: Final[tuple[type[PluginEvent], ...]] = (
    ExecutionStartedEvent,
    ExecutionCompletedEvent,
    TaskCompletedEvent,
    TaskFailedEvent,
    ParametersUpdatedEvent,
    ForumPostCreatedEvent,
    ForumReplyCreatedEvent,
    ForumStatusChangedEvent,
    AgentInterventionEvent,
    AgentSessionEvent,
)
"""The events after-hooks receive, listed for a hook that subscribes to all of them."""


def _subscribes_to_all(hook: HookSpec) -> bool:
    return not hook.events or ALL_EVENTS in hook.events


def _subscribed_events(hook: HookSpec) -> list[str]:
    if _subscribes_to_all(hook):
        return [event.event_type for event in _EMITTED_EVENTS]
    return list(dict.fromkeys(hook.events))


def _setting(
    plugin: PluginSpec, hook: HookSpec, override: PluginHookOverride | None
) -> PluginHookSetting:
    muted_until = override.muted_until if override is not None else None
    return PluginHookSetting(
        plugin_id=plugin.id,
        plugin_name=plugin.name,
        hook_name=hook.name,
        subscribed_events=_subscribed_events(hook),
        subscribes_to_all=_subscribes_to_all(hook),
        enabled=override.enabled if override is not None else True,
        muted_until=muted_until,
        is_muted=muted_until is not None and muted_until > now(),
        events=override.events if override is not None else None,
        is_overridden=override is not None,
        updated_at=override.updated_at if override is not None else None,
        updated_by=override.updated_by if override is not None else None,
    )


def _enabled_hooks() -> list[tuple[PluginSpec, HookSpec]]:
    """The hooks of the enabled plugins that load; plugin diagnostics report the others."""
    plugins, _ = discover_plugins_with_errors()
    return sorted(
        ((plugin, hook) for plugin in plugins for hook in plugin.hooks),
        key=lambda pair: (pair[0].id, pair[1].name),
    )


def _find_hook(plugin_id: str, hook_name: str) -> tuple[PluginSpec, HookSpec]:
    for plugin, hook in _enabled_hooks():
        if (plugin.id, hook.name) == (plugin_id, hook_name):
            return plugin, hook
    msg = f"No enabled plugin declares the hook {plugin_id}/{hook_name}"
    raise NotFoundError(msg)


class PluginHookService:
    """Runtime delivery settings of the hooks that enabled plugins declare."""

    def __init__(self, repository: MongoPluginHookSettingRepository) -> None:
        """Store overrides through ``repository``."""
        self._repository = repository

    def list_hooks(self) -> ListPluginHooksResponse:
        """Return every hook of the enabled plugins with its effective settings."""
        overrides = {
            (override.plugin_id, override.hook_name): override
            for override in self._repository.list_overrides()
        }
        return ListPluginHooksResponse(
            hooks=[
                _setting(plugin, hook, overrides.get((plugin.id, hook.name)))
                for plugin, hook in _enabled_hooks()
            ]
        )

    def update_hook(
        self,
        plugin_id: str,
        hook_name: str,
        request: UpdatePluginHookRequest,
        *,
        admin_username: str,
    ) -> PluginHookSetting:
        """Replace the hook's override.

        Raises:
            NotFoundError: No enabled plugin declares the hook.
            ValidationError: ``events`` names an event the hook does not subscribe to.
        """
        plugin, hook = _find_hook(plugin_id, hook_name)
        events = None if request.events is None else list(dict.fromkeys(request.events))
        if events is not None and not _subscribes_to_all(hook):
            unknown = [event for event in events if event not in hook.events]
            if unknown:
                msg = f"Hook {plugin_id}/{hook_name} does not subscribe to: {', '.join(unknown)}"
                raise ValidationError(msg)
        override = self._repository.upsert(
            plugin_id,
            hook_name,
            enabled=request.enabled,
            muted_until=request.muted_until,
            events=events,
            updated_by=admin_username,
        )
        return _setting(plugin, hook, override)

    def reset_hook(self, plugin_id: str, hook_name: str) -> PluginHookSetting:
        """Remove the hook's override and return its default settings.

        Raises:
            NotFoundError: No enabled plugin declares the hook.
        """
        plugin, hook = _find_hook(plugin_id, hook_name)
        self._repository.delete(plugin_id, hook_name)
        return _setting(plugin, hook, None)
