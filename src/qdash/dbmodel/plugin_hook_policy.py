"""Apply the stored plugin hook settings to the events this process delivers.

:func:`install_hook_delivery_policy` hands the policy to the process-wide event bus once the
documents are bound, in the API and in every workflow worker. The settings are read at most once
per ``HOOK_SETTINGS_TTL_SECONDS``, so a change made in another process applies within that time.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Final

import pymongo

from qdash.common.plugins import describe_error, get_event_bus
from qdash.common.utils.datetime import now
from qdash.dbmodel.workspace.plugin_hook_setting import PluginHookSettingDocument

__all__ = [
    "HOOK_SETTINGS_TTL_SECONDS",
    "allows_hook_delivery",
    "install_hook_delivery_policy",
    "invalidate_hook_settings_cache",
]

logger = logging.getLogger(__name__)

HOOK_SETTINGS_TTL_SECONDS: Final = 5.0
# Bounds how long an unreachable MongoDB can hold up the task or request that emits an event.
_READ_TIMEOUT_SECONDS: Final = 2.0

_Settings = dict[tuple[str, str], PluginHookSettingDocument]


def _clock() -> float:
    """Monotonic seconds; a seam so tests can expire the cache without waiting."""
    return time.monotonic()


class _SettingsCache:
    """All hook settings, read again once they are older than the TTL.

    The lock is held during the read, so concurrent events share one query and an invalidation
    never lets settings read before it survive.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._settings: _Settings = {}
        self._expires_at: float | None = None

    def get(self) -> _Settings:
        with self._lock:
            if self._expires_at is None or self._expires_at <= _clock():
                self._settings = _read_settings()
                self._expires_at = _clock() + HOOK_SETTINGS_TTL_SECONDS
            return self._settings

    def invalidate(self) -> None:
        with self._lock:
            self._expires_at = None


def _read_settings() -> _Settings:
    """Read every setting, or none when MongoDB cannot answer, so that events are delivered.

    The empty answer is cached like any other, so an outage costs one attempt per TTL.
    """
    try:
        with pymongo.timeout(_READ_TIMEOUT_SECONDS):
            documents = PluginHookSettingDocument.find_all().to_list()
    except Exception as error:
        logger.warning(
            "Cannot read the plugin hook settings; delivering every event: %s",
            describe_error(error),
        )
        return {}
    return {(document.plugin_id, document.hook_name): document for document in documents}


_cache = _SettingsCache()


def _reset_after_fork() -> None:
    """Drop the parent's cache, whose lock another parent thread may have held."""
    global _cache
    _cache = _SettingsCache()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_after_fork)


def allows_hook_delivery(plugin_id: str, hook_name: str, event_type: str) -> bool:
    """Whether the stored settings let the plugin hook receive the event."""
    setting = _cache.get().get((plugin_id, hook_name))
    if setting is None:
        return True
    if not setting.enabled:
        return False
    if setting.muted_until is not None and setting.muted_until > now():
        return False
    return setting.events is None or event_type in setting.events


def invalidate_hook_settings_cache() -> None:
    """Read the settings again on the next event in this process."""
    _cache.invalidate()


def install_hook_delivery_policy() -> None:
    """Make the process-wide event bus follow the stored hook settings."""
    invalidate_hook_settings_cache()
    get_event_bus().set_hook_filter(allows_hook_delivery)
