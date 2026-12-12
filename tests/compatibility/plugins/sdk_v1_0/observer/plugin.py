"""``qdash.plugins`` spec of the frozen SDK 1.0.0 observer plugin ``frozen-observer``.

FROZEN FIXTURE for ``qdash-plugin-sdk`` API 1.0.0; never rewrite it to fit a core change.
The spec names its targets by string, so loading it imports none of them.
"""

from __future__ import annotations

from typing import Final

from qdash.plugin_sdk import BeforeHookSpec, ExporterSpec, HookSpec, PluginSpec

__all__ = ["PLUGIN", "REQUIRED_SDK_API_VERSION"]

REQUIRED_SDK_API_VERSION: Final[str] = "1.0.0"
_HOOKS: Final = "tests.compatibility.plugins.sdk_v1_0.observer.hooks"

PLUGIN: Final = PluginSpec(
    id="frozen-observer",
    name="Frozen SDK 1.0 observer",
    version="1.0.0",
    sdk_api_version=REQUIRED_SDK_API_VERSION,
    hooks=(
        HookSpec(
            name="frozen-recorder",
            target=f"{_HOOKS}:FrozenRecorder",
            events=("execution.started", "task.completed", "task.failed"),
        ),
    ),
    before_hooks=(
        BeforeHookSpec(name="frozen-gate", target=f"{_HOOKS}:gate", events=("task.before_run",)),
    ),
    exporters=(ExporterSpec(name="frozen-exporter", target=f"{_HOOKS}:FrozenExporter"),),
)
