"""``qdash.plugins`` spec of the frozen SDK 1.0.0 task plugin ``frozen-task-pack``.

FROZEN FIXTURE for ``qdash-plugin-sdk`` API 1.0.0; never rewrite it to fit a core change.
"""

from __future__ import annotations

from typing import Final

from qdash.plugin_sdk import PluginSpec, TaskSpec

__all__ = ["PLUGIN", "REQUIRED_SDK_API_VERSION"]

REQUIRED_SDK_API_VERSION: Final[str] = "1.0.0"
_TASKS: Final = "tests.compatibility.plugins.sdk_v1_0.task_pack.tasks"

PLUGIN: Final = PluginSpec(
    id="frozen-task-pack",
    name="Frozen SDK 1.0 task pack",
    version="1.0.0",
    sdk_api_version=REQUIRED_SDK_API_VERSION,
    tasks=(TaskSpec(backend="frozen_lab", modules=(_TASKS,), catalog=f"{_TASKS}:TASK_CATALOG"),),
)
