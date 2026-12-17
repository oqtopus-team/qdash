"""The virtual device simulated by the ``qubex_emulator`` backend.

The backend's simulator (``QubexEmulatorExperiment``) and the ``qubex_emulator`` configuration
preset that :mod:`qdash_qubex_emulator.manifest` publishes describe the same 16-qubit, 4-MUX
device. Both read its values from this module so the configuration a preset writes always names
the device the simulator runs. The module is pure Python, so the API loads the manifest without
the simulator or the workflow.

Per-qubit values are a pattern of ``EMULATOR_DEVICE_PATTERN_LENGTH`` entries indexed by physical
qubit number: qubit ``n`` takes entry ``n % EMULATOR_DEVICE_PATTERN_LENGTH``, so the four qubits of
every MUX share the same layout and a session on any subset of qubits sees each qubit with the
same parameters.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

EMULATOR_DEVICE_QUBITS = 16
EMULATOR_DEVICE_QUBITS_PER_MUX = 4
EMULATOR_DEVICE_MUXES = EMULATOR_DEVICE_QUBITS // EMULATOR_DEVICE_QUBITS_PER_MUX
EMULATOR_DEVICE_TOPOLOGY_ID = "square-lattice-mux-16"

EMULATOR_QUBIT_FREQUENCIES: tuple[float, ...] = (7.157231, 8.032295, 7.812112, 6.944337)
EMULATOR_QUBIT_ANHARMONICITIES: tuple[float, ...] = (-0.393715, -0.487412, -0.421337, -0.365884)
EMULATOR_READOUT_FREQUENCIES: tuple[float, ...] = (6.752, 6.903, 6.844, 6.711)
EMULATOR_DEVICE_PATTERN_LENGTH = len(EMULATOR_QUBIT_FREQUENCIES)
EMULATOR_READOUT_AMPLITUDE = 0.2
EMULATOR_CONTROL_AMPLITUDE = 0.0125


def emulator_device_value(values: Sequence[float], qubit: int) -> float:
    """The device value of physical qubit ``qubit``; the pattern repeats past its length."""
    return float(values[qubit % len(values)])
