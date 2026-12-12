"""Malformed ``qdash.plugins`` targets: a mismatched id, a non-spec, and a broken factory.

FROZEN FIXTURE; never rewrite it to fit a core change.
"""

from __future__ import annotations

from typing import Final

from qdash.plugin_sdk import PluginSpec

__all__ = ["MISMATCHED_ID", "NOT_A_SPEC", "malformed_version"]

MISMATCHED_ID: Final = PluginSpec(
    id="frozen-someone-else",
    name="Mismatched id",
    version="1.0.0",
    sdk_api_version="1.0.0",
)
"""Published under an entry point name that differs from its ``id``."""

NOT_A_SPEC: Final = {"id": "frozen-not-a-spec", "sdk_api_version": "1.0.0"}
"""A mapping that looks like a spec but is not a ``PluginSpec``."""


def malformed_version() -> PluginSpec:
    """A factory whose spec declares a version that is not ``MAJOR.MINOR.PATCH``."""
    return PluginSpec(
        id="frozen-malformed-version", name="Malformed", version="1", sdk_api_version="1.0"
    )
