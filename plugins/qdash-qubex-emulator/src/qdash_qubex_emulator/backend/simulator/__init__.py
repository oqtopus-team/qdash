"""Pulse-level emulation helpers for Qubex experiments."""

from .simulation import (
    QubexEmulatorExperiment,
    build_qxsimulator_system,
    filter_pulse_schedule_for_simulation,
    materialize_pulse_schedule_for_simulation,
)

try:
    from qubex import PulseSchedule, pulse
except ImportError:
    PulseSchedule = None
    pulse = None

Experiment = QubexEmulatorExperiment

__all__ = [
    "Experiment",
    "PulseSchedule",
    "QubexEmulatorExperiment",
    "build_qxsimulator_system",
    "filter_pulse_schedule_for_simulation",
    "materialize_pulse_schedule_for_simulation",
    "pulse",
]
