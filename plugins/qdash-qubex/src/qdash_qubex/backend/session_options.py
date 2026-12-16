"""Session settings shared by the Qubex and Qubex emulator backends.

QDash hands a backend only generic session keys; Qubex-specific settings come from
``backend_options`` or, for a caller outside a QDash execution, from the session config's
own top-level keys, which win.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from qdash.plugin_sdk import RunParameterModel
from qdash_qubex.config.constants import DEFAULT_READOUT_DURATION

__all__ = ["resolve_readout_duration", "session_option"]


def session_option(config: Mapping[str, Any], key: str) -> Any:
    """The session config's own ``key`` when present, else ``backend_options[key]``."""
    if key in config:
        return config[key]
    options = config.get("backend_options")
    if isinstance(options, Mapping):
        return options.get(key)
    return None


def _run_value(entry: object) -> object:
    """The value of a shared run parameter, in canonical, model, or bare form."""
    if isinstance(entry, RunParameterModel):
        return entry.get_value()
    if isinstance(entry, Mapping):
        if "value" not in entry and "value_type" not in entry:
            return None
        return RunParameterModel.model_validate(dict(entry)).get_value()
    return entry


def resolve_readout_duration(config: Mapping[str, Any]) -> float:
    """The ``readout_duration`` in ns the Qubex session opens with.

    The session config's own ``readout_duration`` wins, then the shared
    ``default_run_parameters.readout_duration``, then ``backend_options``, then
    :data:`DEFAULT_READOUT_DURATION`. Every task that declares the run parameter defaults
    to that constant, so the session must start from it when nothing else is set;
    otherwise Qubex falls back to its own default and those tasks fail their session check.

    Raises:
        ValueError: The chosen value is not a finite positive number.
    """
    value = config.get("readout_duration")
    if value is None:
        shared = config.get("default_run_parameters")
        if isinstance(shared, Mapping):
            try:
                value = _run_value(shared.get("readout_duration"))
            except ValueError as err:
                raise ValueError("readout_duration must be finite and positive") from err
    if value is None:
        options = config.get("backend_options")
        if isinstance(options, Mapping):
            value = options.get("readout_duration")
    if value is None:
        return float(DEFAULT_READOUT_DURATION)
    duration = _positive_duration(value)
    if duration is None:
        raise ValueError("readout_duration must be finite and positive")
    return duration


def _positive_duration(value: object) -> float | None:
    """``value`` as a finite positive float, or ``None`` when it is not one."""
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        duration = float(value)
    except ValueError:
        return None
    return duration if math.isfinite(duration) and duration > 0 else None
