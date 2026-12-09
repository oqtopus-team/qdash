"""Control layout selection shared by the Qubex and Qubex-compatible fake backends."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

CONFIGURATION_MODE_ENV = "QUBEX_CONFIGURATION_MODE"
"""Environment variable naming the deployment's default Qubex control layout."""

# Single-task runs of these tasks need a layout that drives the higher levels.
TASK_CONFIGURATION_MODES: Mapping[str, str] = {
    "CheckEFChevron": "ge-ef-cr",
    "CheckFHChevron": "ge-ef-fh",
}


def env_configuration_mode() -> str | None:
    """The layout ``QUBEX_CONFIGURATION_MODE`` sets, or ``None`` when it is unset or empty."""
    value = os.environ.get(CONFIGURATION_MODE_ENV)
    return value or None


def session_configuration_mode(config: Mapping[str, Any]) -> str | None:
    """The layout a session config selects.

    The top-level ``configuration_mode`` key wins, then
    ``backend_options["configuration_mode"]``, then the environment default.
    """
    mode = config.get("configuration_mode")
    if isinstance(mode, str):
        return mode
    options = config.get("backend_options")
    if isinstance(options, Mapping):
        option = options.get("configuration_mode")
        if isinstance(option, str):
            return option
    return env_configuration_mode()
