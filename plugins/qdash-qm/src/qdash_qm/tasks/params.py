"""Calibration parameters the ``qm`` tasks write to the QDash database.

The parameters every superconducting backend shares come from
``qdash.plugin_sdk.canonical_params``, so results from this backend and from Qubex land on the
same metrics in the same units. Only ``pi_scale`` and ``readout_snr``, which no other backend
defines, are declared here. The task catalog reads this module statically: it resolves the
canonical imports against the SDK, and every local definition must stay a module-level
``name = ParameterDef(...)`` call with literal arguments.
"""

from __future__ import annotations

from qdash.plugin_sdk import ParameterDef, Unit
from qdash.plugin_sdk.canonical_params import (
    average_readout_fidelity,
    pi_amplitude,
    qubit_frequency,
    rabi_amplitude,
    ramsey_frequency,
    readout_fidelity_0,
    readout_fidelity_1,
    readout_frequency,
    t1,
    t2_echo,
    t2_star,
)

__all__ = [
    "average_readout_fidelity",
    "pi_amplitude",
    "pi_scale",
    "qubit_frequency",
    "rabi_amplitude",
    "ramsey_frequency",
    "readout_fidelity_0",
    "readout_fidelity_1",
    "readout_frequency",
    "readout_snr",
    "t1",
    "t2_echo",
    "t2_star",
]

# The QuAM pulse stays as it is, so the scale that would calibrate it is stored next to the
# amplitude it implies.
pi_scale = ParameterDef(
    name="pi_scale",
    unit=Unit.none,
    description="Amplitude scale of the x180 pulse that makes a pi rotation",
)
readout_snr = ParameterDef(
    name="readout_snr",
    unit=Unit.none,
    description="Separation of the projected |0> and |1> readout means over their spread",
)
