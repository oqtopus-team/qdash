"""Calibration parameters the ``qm`` tasks write to the QDash database.

The names, storage units, and descriptions match the QDash Qubex registry
(``qdash_qubex.tasks.params``), so results from either backend land on the same metrics;
``pi_scale`` and ``readout_snr`` are the only ones Qubex does not define. The Qubex registry is
not imported because its package imports ``qubex``. The task catalog reads
this module statically, so every definition must stay a module-level
``name = ParameterDef(...)`` call with literal arguments.
"""

from __future__ import annotations

from qdash.plugin_sdk import ParameterDef, Unit

readout_frequency = ParameterDef(
    name="readout_frequency", unit=Unit.GHz, description="Readout frequency"
)
t1 = ParameterDef(name="t1", unit=Unit.us, description="T1 time")
qubit_frequency = ParameterDef(
    name="qubit_frequency", unit=Unit.GHz, description="Qubit bare frequency"
)
rabi_amplitude = ParameterDef(
    name="rabi_amplitude", unit=Unit.au, description="Rabi oscillation amplitude"
)
pi_amplitude = ParameterDef(name="pi_amplitude", unit=Unit.au, description="PI pulse amplitude")
# Not a Qubex parameter: the QuAM pulse stays as it is, so the scale that would calibrate it
# is stored next to the amplitude it implies.
pi_scale = ParameterDef(
    name="pi_scale",
    unit=Unit.none,
    description="Amplitude scale of the x180 pulse that makes a pi rotation",
)
t2_echo = ParameterDef(name="t2_echo", unit=Unit.us, description="T2 echo time")
t2_star = ParameterDef(name="t2_star", unit=Unit.us, description="T2* time")
ramsey_frequency = ParameterDef(
    name="ramsey_frequency", unit=Unit.MHz, description="Ramsey oscillation frequency"
)
average_readout_fidelity = ParameterDef(
    name="average_readout_fidelity", unit=Unit.au, description="Average readout fidelity"
)
readout_fidelity_0 = ParameterDef(
    name="readout_fidelity_0", unit=Unit.au, description="Readout fidelity with preparation state 0"
)
readout_fidelity_1 = ParameterDef(
    name="readout_fidelity_1", unit=Unit.au, description="Readout fidelity with preparation state 1"
)
# Not a Qubex parameter.
readout_snr = ParameterDef(
    name="readout_snr",
    unit=Unit.none,
    description="Separation of the projected |0> and |1> readout means over their spread",
)
