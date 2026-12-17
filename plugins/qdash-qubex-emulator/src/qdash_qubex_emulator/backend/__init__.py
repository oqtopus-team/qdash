"""Simulation backend that runs Qubex-compatible tasks without hardware.

Importing this package does not import ``qubex``; the simulator imports it when a session
connects.
"""

from qdash_qubex_emulator.backend.adapter import QubexEmulatorBackend
from qdash_qubex_emulator.backend.faults import EmulatorValidationFault

__all__ = ["EmulatorValidationFault", "QubexEmulatorBackend"]
