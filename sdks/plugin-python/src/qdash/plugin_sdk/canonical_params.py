"""Canonical calibration parameters shared by superconducting-qubit backends.

Each ``ParameterDef`` here fixes the database name, storage unit, value type, and
description of a calibration parameter that more than one backend reads or writes, so
results from every backend land on the same metric in the same unit. A backend imports
the definitions it uses instead of declaring its own copy::

    from qdash.plugin_sdk.canonical_params import qubit_frequency, t1

and keeps only its backend-specific parameters local. A task that declares a parameter
under one of these database names with another unit or value type fails
:func:`qdash.plugin_sdk.testing.assert_canonical_parameter_conformance`.

The QDash task catalog reads ``from qdash.plugin_sdk.canonical_params import <name>``
statically, so a backend's parameter registry module may re-export these definitions
without being imported. Every definition must stay a module-level
``name = ParameterDef(...)`` call with literal arguments.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from qdash.plugin_sdk.parameter_spec import ParameterDef
from qdash.plugin_sdk.units import Unit

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    "CANONICAL_PARAMETERS",
    "average_gate_fidelity",
    "average_readout_fidelity",
    "control_frequency",
    "hpi_amplitude",
    "pi_amplitude",
    "qubit_frequency",
    "rabi_amplitude",
    "ramsey_frequency",
    "readout_amplitude",
    "readout_fidelity_0",
    "readout_fidelity_1",
    "readout_frequency",
    "resonator_frequency",
    "t1",
    "t2_echo",
    "t2_star",
    "x90_gate_fidelity",
    "x180_gate_fidelity",
    "zx90_gate_fidelity",
]

# Frequencies
qubit_frequency = ParameterDef(
    name="qubit_frequency", unit=Unit.GHz, description="Qubit bare frequency"
)
control_frequency = ParameterDef(
    name="control_frequency", unit=Unit.GHz, description="Calibrated GE control frequency"
)
readout_frequency = ParameterDef(
    name="readout_frequency", unit=Unit.GHz, description="Readout frequency"
)
resonator_frequency = ParameterDef(
    name="resonator_frequency", unit=Unit.GHz, description="Readout resonator frequency"
)
ramsey_frequency = ParameterDef(
    name="ramsey_frequency", unit=Unit.MHz, description="Ramsey oscillation frequency"
)

# Pulse amplitudes
rabi_amplitude = ParameterDef(
    name="rabi_amplitude", unit=Unit.au, description="Rabi oscillation amplitude"
)
pi_amplitude = ParameterDef(name="pi_amplitude", unit=Unit.au, description="PI pulse amplitude")
hpi_amplitude = ParameterDef(name="hpi_amplitude", unit=Unit.au, description="HPI pulse amplitude")
readout_amplitude = ParameterDef(
    name="readout_amplitude", unit=Unit.au, description="Readout pulse amplitude"
)

# Coherence
t1 = ParameterDef(name="t1", unit=Unit.us, description="T1 time")
t2_star = ParameterDef(name="t2_star", unit=Unit.us, description="T2* time")
t2_echo = ParameterDef(name="t2_echo", unit=Unit.us, description="T2 echo time")

# Readout fidelity
average_readout_fidelity = ParameterDef(
    name="average_readout_fidelity", unit=Unit.au, description="Average readout fidelity"
)
readout_fidelity_0 = ParameterDef(
    name="readout_fidelity_0", unit=Unit.au, description="Readout fidelity with preparation state 0"
)
readout_fidelity_1 = ParameterDef(
    name="readout_fidelity_1", unit=Unit.au, description="Readout fidelity with preparation state 1"
)

# Gate fidelity
average_gate_fidelity = ParameterDef(
    name="average_gate_fidelity", unit=Unit.au, description="Average gate fidelity"
)
x90_gate_fidelity = ParameterDef(
    name="x90_gate_fidelity", unit=Unit.au, description="X90 gate fidelity"
)
x180_gate_fidelity = ParameterDef(
    name="x180_gate_fidelity", unit=Unit.au, description="X180 gate fidelity"
)
zx90_gate_fidelity = ParameterDef(
    name="zx90_gate_fidelity", unit=Unit.au, description="ZX90 gate fidelity"
)

CANONICAL_PARAMETERS: Final[Mapping[str, ParameterDef]] = MappingProxyType(
    {
        parameter.name: parameter
        for parameter in (
            qubit_frequency,
            control_frequency,
            readout_frequency,
            resonator_frequency,
            ramsey_frequency,
            rabi_amplitude,
            pi_amplitude,
            hpi_amplitude,
            readout_amplitude,
            t1,
            t2_star,
            t2_echo,
            average_readout_fidelity,
            readout_fidelity_0,
            readout_fidelity_1,
            average_gate_fidelity,
            x90_gate_fidelity,
            x180_gate_fidelity,
            zx90_gate_fidelity,
        )
    }
)
"""Every canonical parameter definition, keyed by its database name, read-only."""
