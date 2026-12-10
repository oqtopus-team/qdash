"""Calibration defaults shared by QDash and its backend plugins."""

from __future__ import annotations

from typing import Final

__all__ = ["DEFAULT_READOUT_DURATION"]

DEFAULT_READOUT_DURATION: Final = 1024
"""Readout duration in ns that a session starts from when a task does not override it."""
