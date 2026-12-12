"""``qdash.plugins`` spec of the frozen SDK 1.0.0 data plugin ``frozen-data``.

FROZEN FIXTURE for ``qdash-plugin-sdk`` API 1.0.0; never rewrite it to fit a core change.
"""

from __future__ import annotations

from typing import Final

from qdash.plugin_sdk import KnowledgeSpec, PluginSpec

__all__ = ["PLUGIN", "REQUIRED_SDK_API_VERSION"]

REQUIRED_SDK_API_VERSION: Final[str] = "1.0.0"

PLUGIN: Final = PluginSpec(
    id="frozen-data",
    name="Frozen SDK 1.0 knowledge",
    version="1.0.0",
    sdk_api_version=REQUIRED_SDK_API_VERSION,
    knowledge=(
        KnowledgeSpec(
            name="frozen-knowledge",
            root="tests.compatibility.plugins.sdk_v1_0.data_plugin.knowledge",
            backend="frozen_lab",
        ),
    ),
)
