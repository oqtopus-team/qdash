"""Helpers that turn a Tergite transmon record into the ``transmon_result`` tasks read.

They take plain mappings and import nothing from tergite-tuner, so they are tested without it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from collections.abc import Mapping

RXY_DURATION_PATH: Final = "rxy:duration"


def flatten_record(record: Mapping[str, Any], prefix: str = "") -> dict[str, Any]:
    """Return a nested Tergite record keyed by colon-separated paths."""
    flat: dict[str, Any] = {}
    for key, value in record.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            flat.update(flatten_record(value, f"{path}:"))
        else:
            flat[path] = value
    return flat


def with_effective_rxy_duration(record: Mapping[str, Any], default: float) -> dict[str, Any]:
    """Return a flattened transmon record with the drive pulse duration the node ran with.

    Tergite loads the applied QDash values, the device config, and (when recalibrating) the
    node config overrides into the session's state, so a duration any of them sets is already
    in ``record``, with Tergite's own precedence. When none sets it, the transmon used its
    built-in ``default`` without writing it to the state; that default is added here so
    ``pi_duration`` records what the pulses actually were.
    """
    effective = dict(record)
    if effective.get(RXY_DURATION_PATH) is None:
        effective[RXY_DURATION_PATH] = default
    return effective
