"""Qubex calibration parameters shared by the Qubex task declarations.

Each ``ParameterDef`` fixes the storage unit, value type, and description of one
calibration parameter that a Qubex task reads from or writes to the calibration
database. Tasks reference them as ``params.<name>`` in ``inputs(...)`` and
``outputs(...)``.

The parameters every superconducting backend shares, such as ``qubit_frequency``, ``t1``,
and the readout and gate fidelities, come from ``qdash.plugin_sdk.canonical_params`` and are
re-exported here; only the Qubex-specific ones are declared in this module. The task catalog
reads this module statically: it resolves the canonical imports against the SDK, and every
local definition must be a module-level ``name = ParameterDef(...)`` call with literal
arguments.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING

from qdash.plugin_sdk import ParameterDef, Unit
from qdash.plugin_sdk.canonical_params import (
    average_gate_fidelity,
    average_readout_fidelity,
    control_frequency,
    hpi_amplitude,
    pi_amplitude,
    qubit_frequency,
    rabi_amplitude,
    ramsey_frequency,
    readout_amplitude,
    readout_fidelity_0,
    readout_fidelity_1,
    readout_frequency,
    resonator_frequency,
    t1,
    t2_echo,
    t2_star,
    x90_gate_fidelity,
    x180_gate_fidelity,
    zx90_gate_fidelity,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    "ALL_PARAMS",
    "average_ef_readout_fidelity",
    "average_gate_fidelity",
    "average_readout_fidelity",
    "bell_state_fidelity",
    "cancel_amplitude",
    "cancel_beta",
    "cancel_phase",
    "capture_delay",
    "capture_delay_word",
    "charging_energy",
    "classical_xt_leakage_db",
    "coarse_control_amplitude",
    "coarse_qubit_frequency",
    "control_amplitude",
    "control_frequency",
    "control_frequency_ef",
    "cr_adiabatic_safe_factor",
    "cr_amplitude",
    "cr_beta",
    "cr_duration",
    "cr_max_amplitude",
    "cr_phase",
    "cr_ramptime",
    "critical_photon_number",
    "depolarizing_rate",
    "dispersive_shift",
    "drag_hpi_amplitude",
    "drag_hpi_beta",
    "drag_hpi_duration",
    "drag_pi_amplitude",
    "drag_pi_beta",
    "drag_pi_duration",
    "ef_frequency",
    "ef_hpi_amplitude",
    "ef_hpi_duration",
    "ef_pi_amplitude",
    "ef_pi_duration",
    "ef_rabi_amplitude",
    "ef_rabi_angle",
    "ef_rabi_distance",
    "ef_rabi_frequency",
    "ef_rabi_noise",
    "ef_rabi_offset",
    "ef_rabi_phase",
    "ef_rabi_r2",
    "ef_rabi_reference_phase",
    "ef_readout_fidelity_e",
    "ef_readout_fidelity_f",
    "ef_readout_fidelity_g",
    "f01_quality_level",
    "f01_repr_db",
    "fh_frequency",
    "hpi_amplitude",
    "hpi_duration",
    "josephson_energy_first_harmonic",
    "josephson_energy_second_harmonic",
    "maximum_rabi_frequency",
    "one_qubit_gate_coherence_limit",
    "optimal_power",
    "pi_amplitude",
    "pi_duration",
    "purcell_filter_frequency",
    "purcell_filter_linewidth",
    "quantum_efficiency",
    "qubit_anharmonicity",
    "qubit_frequency",
    "qubit_frequency_window_max",
    "qubit_frequency_window_min",
    "qubit_qubit_coupling_strength",
    "rabi_amplitude",
    "rabi_angle",
    "rabi_distance",
    "rabi_frequency",
    "rabi_noise",
    "rabi_offset",
    "rabi_phase",
    "rabi_r2",
    "rabi_reference_phase",
    "ramsey_frequency",
    "readout_amplitude",
    "readout_fidelity_0",
    "readout_fidelity_1",
    "readout_frequency",
    "resonator_frequency",
    "resonator_purcell_filter_coupling",
    "rotary_amplitude",
    "static_zz_interaction",
    "t1",
    "t1_average",
    "t1_fe",
    "t1_fg",
    "t1_std",
    "t2_echo",
    "t2_echo_average",
    "t2_echo_std",
    "t2_star",
    "thermal_excitation_probability",
    "two_qubit_gate_coherence_limit",
    "window_center_frequency",
    "x90_depolarizing_rate",
    "x90_gate_fidelity",
    "x90_gate_fidelity_v2",
    "x180_depolarizing_rate",
    "x180_gate_fidelity",
    "x180_gate_fidelity_v2",
    "zx90_depolarizing_rate",
    "zx90_gate_fidelity",
    "zx90_gate_fidelity_v2",
    "zx90_gate_time",
    "zx_rotation_rate",
]

# Qubit frequencies and transmon energies
coarse_qubit_frequency = ParameterDef(
    name="coarse_qubit_frequency",
    unit=Unit.GHz,
    description="Coarse qubit frequency used to seed frequency refinement",
)
control_frequency_ef = ParameterDef(
    name="control_frequency_ef", unit=Unit.GHz, description="Calibrated EF control frequency"
)
ef_frequency = ParameterDef(
    name="ef_frequency", unit=Unit.GHz, description="Measured e-to-f transition frequency"
)
fh_frequency = ParameterDef(
    name="fh_frequency", unit=Unit.GHz, description="Measured f-to-h transition frequency"
)
qubit_anharmonicity = ParameterDef(
    name="qubit_anharmonicity",
    unit=Unit.MHz,
    description="Anharmonicity alpha = ef_frequency - control_frequency",
)
charging_energy = ParameterDef(
    name="charging_energy",
    unit=Unit.GHz,
    description="Charging energy EC estimated from GE, EF, and FH",
)
josephson_energy_first_harmonic = ParameterDef(
    name="josephson_energy_first_harmonic",
    unit=Unit.GHz,
    description="First Josephson harmonic EJ1 estimated from GE, EF, and FH",
)
josephson_energy_second_harmonic = ParameterDef(
    name="josephson_energy_second_harmonic",
    unit=Unit.GHz,
    description="Second Josephson harmonic EJ2 estimated from GE, EF, and FH",
)

# Qubit spectroscopy search window
qubit_frequency_window_min = ParameterDef(
    name="qubit_frequency_window_min",
    unit=Unit.GHz,
    description="Lower bound of the narrowed search range for CheckQubitSpectroscopy",
)
qubit_frequency_window_max = ParameterDef(
    name="qubit_frequency_window_max",
    unit=Unit.GHz,
    description="Upper bound of the narrowed search range for CheckQubitSpectroscopy",
)
window_center_frequency = ParameterDef(
    name="window_center_frequency",
    unit=Unit.GHz,
    description="Peak drive frequency of the dominant response cluster in the coarse sweep",
)
f01_quality_level = ParameterDef(
    name="f01_quality_level",
    unit=Unit.au,
    description="Discrete quality score (0..len(f01_moment_thresholds)) for the detected f01 peak. Higher = more confident.",
)
f01_repr_db = ParameterDef(
    name="f01_repr_db",
    unit=Unit.dB,
    description="Representative power level of the detected f01 peak; the y-row at which the f01 mountain first develops a non-trivial width.",
)

# Readout resonator and readout chain
optimal_power = ParameterDef(
    name="optimal_power", unit=Unit.dB, description="Optimal readout power"
)
dispersive_shift = ParameterDef(
    name="dispersive_shift", unit=Unit.MHz, description="Dispersive shift (χ)"
)
critical_photon_number = ParameterDef(
    name="critical_photon_number", unit=Unit.au, description="Estimated critical photon number"
)
purcell_filter_frequency = ParameterDef(
    name="purcell_filter_frequency",
    unit=Unit.GHz,
    description="Purcell-filter resonance frequency (ωp)",
)
purcell_filter_linewidth = ParameterDef(
    name="purcell_filter_linewidth", unit=Unit.MHz, description="Purcell-filter linewidth (κ)"
)
resonator_purcell_filter_coupling = ParameterDef(
    name="resonator_purcell_filter_coupling",
    unit=Unit.MHz,
    description="Resonator--Purcell-filter coupling (J)",
)
quantum_efficiency = ParameterDef(
    name="quantum_efficiency",
    unit=Unit.au,
    description="Fit-based readout-chain quantum efficiency",
)
capture_delay = ParameterDef(
    name="capture_delay",
    unit="ndelay",
    description="Capture delay of the MUX: 128 ns units (ndelay) on QuEL-1, ns on QuEL-3",
)
capture_delay_word = ParameterDef(
    name="capture_delay_word",
    unit="word",
    description="QuEL-1 capture delay word of the MUX in 8 ns units",
    value_type="int",
)

# Readout and state-preparation fidelity
average_ef_readout_fidelity = ParameterDef(
    name="average_ef_readout_fidelity",
    unit=Unit.au,
    description="Average three-state readout fidelity",
)
ef_readout_fidelity_g = ParameterDef(
    name="ef_readout_fidelity_g",
    unit=Unit.au,
    description="Readout fidelity for prepared ground state",
)
ef_readout_fidelity_e = ParameterDef(
    name="ef_readout_fidelity_e",
    unit=Unit.au,
    description="Readout fidelity for prepared excited state",
)
ef_readout_fidelity_f = ParameterDef(
    name="ef_readout_fidelity_f",
    unit=Unit.au,
    description="Readout fidelity for prepared second-excited state",
)
thermal_excitation_probability = ParameterDef(
    name="thermal_excitation_probability",
    unit=Unit.au,
    description="Estimated thermal excitation probability",
)

# Rabi characterization
coarse_control_amplitude = ParameterDef(
    name="coarse_control_amplitude",
    unit=Unit.au,
    description="Coarse control pulse amplitude used to seed chevron calibration",
)
control_amplitude = ParameterDef(
    name="control_amplitude", unit=Unit.au, description="Control pulse amplitude"
)
maximum_rabi_frequency = ParameterDef(
    name="maximum_rabi_frequency",
    unit=Unit.MHz_per_au,
    description="Maximum Rabi frequency per unit control amplitude",
)
rabi_frequency = ParameterDef(
    name="rabi_frequency", unit=Unit.MHz, description="Rabi oscillation frequency"
)
rabi_phase = ParameterDef(name="rabi_phase", unit=Unit.au, description="Rabi oscillation phase")
rabi_offset = ParameterDef(name="rabi_offset", unit=Unit.au, description="Rabi oscillation offset")
rabi_angle = ParameterDef(name="rabi_angle", unit=Unit.rad, description="Rabi angle (in radians)")
rabi_noise = ParameterDef(name="rabi_noise", unit=Unit.au, description="Rabi oscillation noise")
rabi_distance = ParameterDef(name="rabi_distance", unit=Unit.au, description="Rabi distance")
rabi_reference_phase = ParameterDef(
    name="rabi_reference_phase", unit=Unit.au, description="Rabi reference phase"
)
rabi_r2 = ParameterDef(name="rabi_r2", unit=Unit.none, description="Rabi fit R²")

# EF Rabi characterization
ef_rabi_frequency = ParameterDef(
    name="ef_rabi_frequency", unit=Unit.MHz, description="EF Rabi frequency"
)
ef_rabi_amplitude = ParameterDef(
    name="ef_rabi_amplitude", unit=Unit.au, description="EF Rabi amplitude"
)
ef_rabi_phase = ParameterDef(name="ef_rabi_phase", unit=Unit.au, description="EF Rabi phase")
ef_rabi_offset = ParameterDef(name="ef_rabi_offset", unit=Unit.au, description="EF Rabi offset")
ef_rabi_angle = ParameterDef(name="ef_rabi_angle", unit=Unit.rad, description="EF Rabi angle")
ef_rabi_noise = ParameterDef(name="ef_rabi_noise", unit=Unit.au, description="EF Rabi fit noise")
ef_rabi_distance = ParameterDef(name="ef_rabi_distance", unit=Unit.au, description="EF IQ distance")
ef_rabi_reference_phase = ParameterDef(
    name="ef_rabi_reference_phase", unit=Unit.au, description="EF Rabi reference phase"
)
ef_rabi_r2 = ParameterDef(name="ef_rabi_r2", unit=Unit.none, description="EF Rabi fit R²")

# Single-qubit gate pulses
hpi_duration = ParameterDef(name="hpi_duration", unit=Unit.ns, description="HPI pulse duration")
pi_duration = ParameterDef(name="pi_duration", unit=Unit.ns, description="PI pulse duration")
drag_hpi_amplitude = ParameterDef(
    name="drag_hpi_amplitude", unit=Unit.au, description="DRAG HPI pulse amplitude"
)
drag_hpi_duration = ParameterDef(
    name="drag_hpi_duration", unit=Unit.ns, description="DRAG HPI pulse duration"
)
drag_hpi_beta = ParameterDef(name="drag_hpi_beta", unit=Unit.au, description="DRAG HPI pulse beta")
drag_pi_amplitude = ParameterDef(
    name="drag_pi_amplitude", unit=Unit.au, description="DRAG PI pulse amplitude"
)
drag_pi_duration = ParameterDef(
    name="drag_pi_duration", unit=Unit.ns, description="DRAG PI pulse duration"
)
drag_pi_beta = ParameterDef(name="drag_pi_beta", unit=Unit.au, description="DRAG PI pulse beta")
ef_hpi_amplitude = ParameterDef(
    name="ef_hpi_amplitude", unit=Unit.au, description="EF half-pi amplitude"
)
ef_hpi_duration = ParameterDef(
    name="ef_hpi_duration", unit=Unit.ns, description="EF half-pi duration"
)
ef_pi_amplitude = ParameterDef(name="ef_pi_amplitude", unit=Unit.au, description="EF pi amplitude")
ef_pi_duration = ParameterDef(name="ef_pi_duration", unit=Unit.ns, description="EF pi duration")

# Coherence
t1_average = ParameterDef(name="t1_average", unit=Unit.us, description="Mean T1 time")
t1_std = ParameterDef(name="t1_std", unit=Unit.us, description="T1 standard deviation")
t1_fe = ParameterDef(
    name="t1_fe", unit=Unit.us, description="Inverse direct f-to-e transition rate"
)
t1_fg = ParameterDef(
    name="t1_fg", unit=Unit.us, description="Inverse direct f-to-g transition rate"
)
t2_echo_average = ParameterDef(
    name="t2_echo_average", unit=Unit.us, description="Mean T2 echo time"
)
t2_echo_std = ParameterDef(
    name="t2_echo_std", unit=Unit.us, description="T2 echo standard deviation"
)

# Two-qubit coupling and cross-resonance
qubit_qubit_coupling_strength = ParameterDef(
    name="qubit_qubit_coupling_strength",
    unit=Unit.MHz,
    description="Coupling strength estimated from JAZZ and QDash qubit frequencies and anharmonicities",
)
static_zz_interaction = ParameterDef(
    name="static_zz_interaction",
    unit=Unit.kHz,
    description="Signed static ZZ interaction (Qubex zeta = 2 * xi)",
)
classical_xt_leakage_db = ParameterDef(
    name="classical_xt_leakage_db",
    unit=Unit.dB,
    description="Classical crosstalk from the first CR tomography relative to the CR drive.",
)
cr_amplitude = ParameterDef(
    name="cr_amplitude", unit=Unit.au, description="Amplitude of the CR pulse."
)
cr_phase = ParameterDef(name="cr_phase", unit=Unit.au, description="Phase of the CR pulse.")
cr_beta = ParameterDef(name="cr_beta", unit=Unit.au, description="Beta of the CR pulse.")
cr_duration = ParameterDef(
    name="cr_duration", unit=Unit.ns, description="Duration of the CR pulse."
)
cr_ramptime = ParameterDef(name="cr_ramptime", unit=Unit.ns, description="CR pulse ramp time.")
cr_max_amplitude = ParameterDef(
    name="cr_max_amplitude",
    unit=Unit.au,
    description="CR amplitude cap approved for this pair; CreateZX90 inherits it.",
)
cr_adiabatic_safe_factor = ParameterDef(
    name="cr_adiabatic_safe_factor",
    unit=Unit.au,
    description="Adiabatic safety factor approved for this pair; CreateZX90 inherits it.",
)
cancel_amplitude = ParameterDef(
    name="cancel_amplitude", unit=Unit.au, description="Amplitude of the cancel pulse."
)
cancel_phase = ParameterDef(
    name="cancel_phase", unit=Unit.au, description="Phase of the cancel pulse."
)
cancel_beta = ParameterDef(
    name="cancel_beta", unit=Unit.au, description="Beta of the cancel pulse."
)
rotary_amplitude = ParameterDef(
    name="rotary_amplitude", unit=Unit.au, description="Amplitude of the rotary pulse."
)
zx_rotation_rate = ParameterDef(
    name="zx_rotation_rate", unit=Unit.au, description="ZX rotation rate."
)
zx90_gate_time = ParameterDef(
    name="zx90_gate_time", unit=Unit.ns, description="Duration of the ZX90 pulse."
)
bell_state_fidelity = ParameterDef(
    name="bell_state_fidelity", unit=Unit.au, description="Bell state fidelity"
)

# Gate benchmarking
depolarizing_rate = ParameterDef(
    name="depolarizing_rate", unit=Unit.au, description="Depolarization rate of the qubit"
)
x90_gate_fidelity_v2 = ParameterDef(
    name="x90_gate_fidelity_v2", unit=Unit.au, description="X90 gate fidelity from paired IRB"
)
x90_depolarizing_rate = ParameterDef(
    name="x90_depolarizing_rate", unit=Unit.au, description="Depolarization error of the X90 gate"
)
x180_gate_fidelity_v2 = ParameterDef(
    name="x180_gate_fidelity_v2", unit=Unit.au, description="X180 gate fidelity from paired IRB"
)
x180_depolarizing_rate = ParameterDef(
    name="x180_depolarizing_rate", unit=Unit.au, description="Depolarization error of the X180 gate"
)
zx90_gate_fidelity_v2 = ParameterDef(
    name="zx90_gate_fidelity_v2", unit=Unit.au, description="ZX90 gate fidelity from paired IRB"
)
zx90_depolarizing_rate = ParameterDef(
    name="zx90_depolarizing_rate", unit=Unit.au, description="Depolarization error of the ZX90 gate"
)
one_qubit_gate_coherence_limit = ParameterDef(
    name="one_qubit_gate_coherence_limit",
    unit=Unit.au,
    description="1Q gate coherence limit fidelity",
)
two_qubit_gate_coherence_limit = ParameterDef(
    name="two_qubit_gate_coherence_limit",
    unit=Unit.au,
    description="2Q gate coherence limit fidelity",
)


ALL_PARAMS: Mapping[str, ParameterDef] = MappingProxyType(
    {value.name: value for value in tuple(globals().values()) if isinstance(value, ParameterDef)}
)
"""Every Qubex parameter definition in this module, keyed by parameter name."""
