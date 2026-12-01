"""Backend-independent registry of the physical parameters QDash shares across backends.

A shared parameter is a calibration metric that the dashboard heatmaps, the API, and the
SDKs read by name, whichever backend produced it. Each entry fixes the canonical unit QDash
stores the value in, so every backend task that writes the metric agrees on its scale.
Display units and scales live in ``config/domain/metrics.yaml``; this registry holds only
the storage contract.

Task-local or backend-specific outputs do not belong here and keep declaring their own
``OutputParameterSpec``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

from qdash.common.units import Unit

SharedEntityType = Literal["qubit", "coupling"]

_FIDELITY: Final = "Fraction in [0, 1]; 1 is a perfect operation."
_PROBABILITY: Final = "Probability in [0, 1]."


@dataclass(frozen=True)
class SharedParameter:
    """Storage contract for one cross-backend calibration parameter.

    Attributes:
        name: Parameter name stored in the calibration database.
        unit: Canonical unit the stored value is expressed in.
        entity_type: Whether the parameter belongs to a qubit or a coupling.
        description: Human-readable meaning of the parameter.
        value_type: Value type recorded on parameter models.
        semantics: Sign or range convention that the unit alone does not convey.

    """

    name: str
    unit: Unit
    entity_type: SharedEntityType
    description: str
    value_type: str = "float"
    semantics: str = ""


def _qubit(name: str, unit: Unit, description: str, semantics: str = "") -> SharedParameter:
    return SharedParameter(name, unit, "qubit", description, semantics=semantics)


def _coupling(name: str, unit: Unit, description: str, semantics: str = "") -> SharedParameter:
    return SharedParameter(name, unit, "coupling", description, semantics=semantics)


_PARAMETERS: Final[tuple[SharedParameter, ...]] = (
    _qubit(
        "readout_frequency",
        Unit.GHz,
        "Operating frequency of the readout drive tone",
        "Chosen for readout, so it can differ from resonator_frequency.",
    ),
    _qubit("resonator_frequency", Unit.GHz, "Ground-state readout-resonator frequency"),
    _qubit(
        "readout_amplitude",
        Unit.au,
        "Readout pulse amplitude used for qubit state measurement",
    ),
    _qubit("qubit_frequency", Unit.GHz, "Resonance frequency of the qubit"),
    _qubit("ef_frequency", Unit.GHz, "Measured e-to-f transition frequency"),
    _qubit("fh_frequency", Unit.GHz, "Measured f-to-h transition frequency"),
    _qubit(
        "qubit_anharmonicity",
        Unit.GHz,
        "Anharmonicity of the qubit energy levels",
        "Signed: ef_frequency - qubit_frequency, negative for a transmon.",
    ),
    _qubit(
        "charging_energy",
        Unit.GHz,
        "Charging energy estimated from the GE, EF, and FH transition frequencies",
        "Energy expressed as a frequency (E / h).",
    ),
    _qubit(
        "josephson_energy_first_harmonic",
        Unit.GHz,
        "First Josephson harmonic estimated from the GE, EF, and FH transition frequencies",
        "Energy expressed as a frequency (E / h).",
    ),
    _qubit(
        "josephson_energy_second_harmonic",
        Unit.GHz,
        "Second Josephson harmonic estimated from the GE, EF, and FH transition frequencies",
        "Energy expressed as a frequency (E / h); may be signed.",
    ),
    _qubit("t1", Unit.us, "Energy relaxation time"),
    _qubit(
        "t1_fe",
        Unit.us,
        "Inverse direct f-to-e transition rate from the continuous-time GEF model",
    ),
    _qubit(
        "t1_fg",
        Unit.us,
        "Inverse direct f-to-g transition rate from the continuous-time GEF model",
    ),
    _qubit(
        "t1_average",
        Unit.us,
        "Mean T1 relaxation time over repeated measurements (± std)",
        "Stored error is the standard deviation over the repetitions.",
    ),
    _qubit("t2_echo", Unit.us, "Dephasing time measured with echo sequence"),
    _qubit(
        "t2_echo_average",
        Unit.us,
        "Mean T2 echo time over repeated measurements (± std)",
        "Stored error is the standard deviation over the repetitions.",
    ),
    _qubit("t2_star", Unit.us, "Free induction decay time"),
    _qubit(
        "average_readout_fidelity", Unit.au, "Average fidelity of readout operations", _FIDELITY
    ),
    _qubit("average_gate_fidelity", Unit.au, "Fidelity of single-qubit gates", _FIDELITY),
    _qubit("x90_gate_fidelity", Unit.au, "Fidelity of X90 (π/2 rotation) gate", _FIDELITY),
    _qubit("x180_gate_fidelity", Unit.au, "Fidelity of X180 (π rotation) gate", _FIDELITY),
    _qubit(
        "maximum_rabi_frequency",
        Unit.MHz_per_au,
        "Maximum Rabi frequency per unit control amplitude",
    ),
    _qubit("hpi_amplitude", Unit.au, "Half-pi pulse amplitude for qubit control"),
    _qubit("hpi_duration", Unit.ns, "Half-pi pulse duration"),
    _qubit(
        "one_qubit_gate_coherence_limit",
        Unit.au,
        "Theoretical fidelity limit of single-qubit gates from coherence times",
        _FIDELITY,
    ),
    _qubit(
        "thermal_excitation_probability",
        Unit.au,
        "Estimated thermal excited-state population",
        _PROBABILITY,
    ),
    _qubit(
        "quantum_efficiency",
        Unit.au,
        "Readout-chain quantum measurement efficiency",
        "Fraction in [0, 1].",
    ),
    _qubit("purcell_filter_frequency", Unit.GHz, "Purcell-filter resonance frequency"),
    _qubit(
        "resonator_purcell_filter_coupling",
        Unit.MHz,
        "Coupling strength between the readout resonator and Purcell filter",
    ),
    _qubit("purcell_filter_linewidth", Unit.MHz, "Total Purcell-filter linewidth"),
    _qubit(
        "dispersive_shift",
        Unit.MHz,
        "Qubit-state-dependent readout-resonator frequency shift",
        "Signed dispersive shift χ.",
    ),
    _qubit(
        "critical_photon_number",
        Unit.au,
        "Estimated critical intracavity photon number",
        "Dimensionless photon count.",
    ),
    _coupling("zx90_gate_fidelity", Unit.au, "Fidelity of two-qubit ZX90 gate", _FIDELITY),
    _coupling("bell_state_fidelity", Unit.au, "Fidelity of Bell state preparation", _FIDELITY),
    _coupling("zx90_gate_time", Unit.ns, "Gate time of the ZX90 pulse"),
    _coupling(
        "two_qubit_gate_coherence_limit",
        Unit.au,
        "Theoretical fidelity limit of two-qubit gates from coherence times",
        _FIDELITY,
    ),
    _coupling(
        "static_zz_interaction",
        Unit.GHz,
        "Static ZZ coupling strength between qubits",
        "Signed ZZ frequency shift (Qubex zeta = 2 * xi).",
    ),
    _coupling(
        "qubit_qubit_coupling_strength",
        Unit.GHz,
        "Qubit coupling strength estimated from JAZZ and qubit anharmonicities",
    ),
)

SHARED_PARAMETERS: Final[dict[str, SharedParameter]] = {
    parameter.name: parameter for parameter in _PARAMETERS
}


def get_shared_parameter(name: str) -> SharedParameter | None:
    """Return the shared parameter registered as ``name``, or ``None``."""
    return SHARED_PARAMETERS.get(name)


def require_shared_parameter(name: str) -> SharedParameter:
    """Return the shared parameter registered as ``name``.

    Raises:
        KeyError: If ``name`` is not a shared parameter.

    """
    parameter = SHARED_PARAMETERS.get(name)
    if parameter is None:
        raise KeyError(
            f"Unknown shared parameter {name!r}; register it in qdash.common.parameters "
            "or declare the spec inline"
        )
    return parameter
