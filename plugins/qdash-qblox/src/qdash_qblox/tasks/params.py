"""Calibration parameters the ``qblox`` tasks write to the QDash database.

The names, storage units, and descriptions match the QDash Qubex registry
(``qdash_qubex.tasks.params``) and the ``qm`` backend, so results from any backend land on the
same metrics. The Qubex registry is not imported because its package imports ``qubex``. The
task catalog reads this module statically, so every definition must stay a module-level
``name = ParameterDef(...)`` call with literal arguments.
"""

from __future__ import annotations

from qdash.plugin_sdk import ParameterDef, Unit

readout_frequency = ParameterDef(
    name="readout_frequency", unit=Unit.GHz, description="Readout frequency"
)
qubit_frequency = ParameterDef(
    name="qubit_frequency", unit=Unit.GHz, description="Qubit bare frequency"
)
rabi_amplitude = ParameterDef(
    name="rabi_amplitude", unit=Unit.au, description="Rabi oscillation amplitude"
)
pi_amplitude = ParameterDef(name="pi_amplitude", unit=Unit.au, description="PI pulse amplitude")
t1 = ParameterDef(name="t1", unit=Unit.us, description="T1 time")
t2_star = ParameterDef(name="t2_star", unit=Unit.us, description="T2* time")
ramsey_frequency = ParameterDef(
    name="ramsey_frequency", unit=Unit.MHz, description="Ramsey oscillation frequency"
)
