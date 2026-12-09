"""Declare task parameter specs from shared parameter definitions.

The definitions live in ``qdash.plugin_sdk.parameter_spec`` so that plugins and the server
share them; this module re-exports them for server code.
"""

from qdash.plugin_sdk.parameter_spec import (
    DatabaseResolution,
    InputOverrides,
    ParameterDef,
    ParameterEntry,
    ParameterRef,
    inputs,
    outputs,
)

__all__ = [
    "DatabaseResolution",
    "InputOverrides",
    "ParameterDef",
    "ParameterEntry",
    "ParameterRef",
    "inputs",
    "outputs",
]
