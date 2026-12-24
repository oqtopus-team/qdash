"""Specs requiring SDK API ``2.0.0`` and ``1.99.0``, contracts this QDash cannot honor.

FROZEN FIXTURE; never rewrite it to fit a core change. Every target names
:mod:`.heavy`, which raises on import, so QDash proves it rejects the specs from their
declared version alone, before it imports anything they name.
"""

from __future__ import annotations

from typing import Final

from qdash.plugin_sdk import BackendManifest, BackendSpec, HookSpec, PluginSpec

__all__ = ["NEXT_MAJOR", "NEXT_MINOR"]

_HEAVY: Final = "tests.compatibility.plugins.sdk_v1_0.incompatible_future.heavy"

NEXT_MAJOR: Final = PluginSpec(
    id="frozen-future-major",
    name="Plugin for SDK API 2",
    version="2.0.0",
    sdk_api_version="2.0.0",
    backends=(
        BackendSpec(
            name="frozen_future_lab",
            adapter=f"{_HEAVY}:FutureBackend",
            manifest=BackendManifest(name="frozen_future_lab", sdk_api_version="2.0.0"),
            task_modules=(_HEAVY,),
        ),
    ),
    hooks=(HookSpec(name="future-hook", target=f"{_HEAVY}:hook"),),
)

NEXT_MINOR: Final = PluginSpec(
    id="frozen-future-minor",
    name="Plugin for SDK API 1.99",
    version="1.99.0",
    sdk_api_version="1.99.0",
    hooks=(HookSpec(name="future-minor-hook", target=f"{_HEAVY}:hook"),),
)
