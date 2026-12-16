"""Calibration defaults of the Qubex backend that import neither ``qubex`` nor QDash core."""

from __future__ import annotations

from typing import Final

__all__ = ["DEFAULT_READOUT_DURATION"]

DEFAULT_READOUT_DURATION: Final = 1024
"""Readout duration in ns that a Qubex session starts from when no run value sets it."""
