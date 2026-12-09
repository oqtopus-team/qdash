"""Calibration parameters the Qibocal tasks read from and write to the QDash database.

The names, storage units, and descriptions match the QDash Qubex registry
(``qdash.workflow.calibtasks.qubex.params``), so results from either backend land on
the same metrics. The Qubex registry is not imported because its package imports
``qubex``. The task catalog reads this module statically, so every definition must
stay a module-level ``name = ParameterDef(...)`` call with literal arguments.
"""

from __future__ import annotations

from qdash.common.units import Unit
from qdash.datamodel.parameter_spec import ParameterDef

readout_frequency = ParameterDef(
    name="readout_frequency", unit=Unit.GHz, description="Readout frequency"
)
qubit_frequency = ParameterDef(
    name="qubit_frequency", unit=Unit.GHz, description="Qubit bare frequency"
)
pi_amplitude = ParameterDef(name="pi_amplitude", unit=Unit.au, description="PI pulse amplitude")
pi_duration = ParameterDef(name="pi_duration", unit=Unit.ns, description="PI pulse duration")
t1 = ParameterDef(name="t1", unit=Unit.us, description="T1 time")
