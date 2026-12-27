"""Calibration parameters the ``minimal_lab`` tasks read from and write to the QDash database.

This backend owns its parameter vocabulary. The plugin SDK provides ``ParameterDef`` and
``Unit``, not a fixed catalog of parameters, so each backend names its parameters and their
storage units for its own physics and control software. ``qubit_frequency`` and ``t1`` below
use the names, units, and descriptions the other QDash backends use, so results from this
backend land on the same database metrics; add the parameters only this backend has next to
them, such as ``flux_bias = ParameterDef(name="flux_bias", unit="mV", description="Flux bias")``.

The QDash task catalog can read this module without importing it, so keep every definition a
module-level ``name = ParameterDef(...)`` call with literal arguments.
"""

from __future__ import annotations

from qdash.plugin_sdk import ParameterDef, Unit

qubit_frequency = ParameterDef(
    name="qubit_frequency", unit=Unit.GHz, description="Qubit bare frequency"
)
t1 = ParameterDef(name="t1", unit=Unit.us, description="T1 time")
