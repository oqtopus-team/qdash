"""Every task of the ``qubex`` backend, grouped by category.

Importing this module imports each task module, and defining a task class registers it
under ``BaseTask.registry["qubex"]``. A new task adds its import and joins the tuple of its
category, which ``ALL_TASKS`` collects.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from qdash_qubex.tasks.benchmark.check_1q_gate_coherence_limit import Check1QGateCoherenceLimit
from qdash_qubex.tasks.benchmark.check_2q_gate_coherence_limit import Check2QGateCoherenceLimit
from qdash_qubex.tasks.benchmark.randomized_benchmarking import RandomizedBenchmarking
from qdash_qubex.tasks.benchmark.x90_interleaved_randomized_benchmarking import (
    X90InterleavedRandomizedBenchmarking,
)
from qdash_qubex.tasks.benchmark.x90_interleaved_randomized_benchmarking_v2 import (
    X90InterleavedRandomizedBenchmarkingV2,
)
from qdash_qubex.tasks.benchmark.x180_interleaved_randomized_benchmarking import (
    X180InterleavedRandomizedBenchmarking,
)
from qdash_qubex.tasks.benchmark.x180_interleaved_randomized_benchmarking_v2 import (
    X180InterleavedRandomizedBenchmarkingV2,
)
from qdash_qubex.tasks.benchmark.zx90_interleaved_randomized_benchmarking import (
    ZX90InterleavedRandomizedBenchmarking,
)
from qdash_qubex.tasks.benchmark.zx90_interleaved_randomized_benchmarking_v2 import (
    ZX90InterleavedRandomizedBenchmarkingV2,
)
from qdash_qubex.tasks.box_setup.check_noise import CheckNoise
from qdash_qubex.tasks.box_setup.check_status import CheckStatus
from qdash_qubex.tasks.box_setup.configure import Configure, ConfigureEF
from qdash_qubex.tasks.box_setup.configure_all import ConfigureAll
from qdash_qubex.tasks.box_setup.correct_capture_delay import CorrectCaptureDelay
from qdash_qubex.tasks.box_setup.dump_box import DumpBox
from qdash_qubex.tasks.box_setup.link_up import LinkUp
from qdash_qubex.tasks.box_setup.readout_configure import ReadoutConfigure
from qdash_qubex.tasks.cw.check_control_amplitude import CheckControlAmplitude
from qdash_qubex.tasks.cw.check_qubit_frequency_window import CheckQubitFrequencyWindow
from qdash_qubex.tasks.cw.check_qubit_spectroscopy import CheckQubitSpectroscopy
from qdash_qubex.tasks.cw.check_resonator_qubit_mapping import CheckResonatorQubitMapping
from qdash_qubex.tasks.cw.check_resonator_spectroscopy import CheckResonatorSpectroscopy
from qdash_qubex.tasks.cw.check_waveform import CheckWaveform
from qdash_qubex.tasks.measurement.check_ckp import CheckCKP
from qdash_qubex.tasks.measurement.check_cpmg_noise_spectroscopy import CheckCPMGNoiseSpectroscopy
from qdash_qubex.tasks.measurement.check_gef_relaxation import CheckGEFRelaxation
from qdash_qubex.tasks.measurement.check_quantum_efficiency import CheckQuantumEfficiency
from qdash_qubex.tasks.measurement.check_readout_mist import CheckReadoutMIST
from qdash_qubex.tasks.measurement.check_spin_lock_spectroscopy import CheckSpinLockSpectroscopy
from qdash_qubex.tasks.measurement.check_thermal_excitation import CheckThermalExcitation
from qdash_qubex.tasks.measurement.ef_readout_classification import EFReadoutClassification
from qdash_qubex.tasks.measurement.readout_classification import ReadoutClassification
from qdash_qubex.tasks.one_qubit_coarse.check_adaptive_chevron import CheckAdaptiveChevron
from qdash_qubex.tasks.one_qubit_coarse.check_adaptive_ramsey import CheckAdaptiveRamsey
from qdash_qubex.tasks.one_qubit_coarse.check_chevron import CheckChevron
from qdash_qubex.tasks.one_qubit_coarse.check_coarse_readout_params import CheckCoarseReadoutParams
from qdash_qubex.tasks.one_qubit_coarse.check_hpi_pulse import CheckHPIPulse
from qdash_qubex.tasks.one_qubit_coarse.check_optimal_readout_amplitude import (
    CheckOptimalReadoutAmplitude,
)
from qdash_qubex.tasks.one_qubit_coarse.check_optimal_readout_frequency import (
    CheckOptimalReadoutFrequency,
)
from qdash_qubex.tasks.one_qubit_coarse.check_pi_pulse import CheckPIPulse
from qdash_qubex.tasks.one_qubit_coarse.check_rabi import CheckRabi
from qdash_qubex.tasks.one_qubit_coarse.check_ramsey import CheckRamsey
from qdash_qubex.tasks.one_qubit_coarse.check_t1 import CheckT1
from qdash_qubex.tasks.one_qubit_coarse.check_t1_average import CheckT1Average
from qdash_qubex.tasks.one_qubit_coarse.check_t2_echo import CheckT2Echo
from qdash_qubex.tasks.one_qubit_coarse.check_t2_echo_average import CheckT2EchoAverage
from qdash_qubex.tasks.one_qubit_coarse.create_hpi_pulse import CreateHPIPulse
from qdash_qubex.tasks.one_qubit_coarse.create_pi_pulse import CreatePIPulse
from qdash_qubex.tasks.one_qubit_fine.check_adaptive_ef_chevron import CheckAdaptiveEFChevron
from qdash_qubex.tasks.one_qubit_fine.check_adaptive_fh_chevron import CheckAdaptiveFHChevron
from qdash_qubex.tasks.one_qubit_fine.check_drag_hpi_pulse import CheckDRAGHPIPulse
from qdash_qubex.tasks.one_qubit_fine.check_drag_pi_pulse import CheckDRAGPIPulse
from qdash_qubex.tasks.one_qubit_fine.check_ef_chevron import CheckEFChevron
from qdash_qubex.tasks.one_qubit_fine.check_ef_rabi import CheckEFRabi
from qdash_qubex.tasks.one_qubit_fine.check_fh_chevron import CheckFHChevron
from qdash_qubex.tasks.one_qubit_fine.create_drag_hpi_pulse import CreateDRAGHPIPulse
from qdash_qubex.tasks.one_qubit_fine.create_drag_pi_pulse import CreateDRAGPIPulse
from qdash_qubex.tasks.one_qubit_fine.create_ef_hpi_pulse import CreateEFHPIPulse
from qdash_qubex.tasks.one_qubit_fine.create_ef_pi_pulse import CreateEFPIPulse
from qdash_qubex.tasks.two_qubit.check_bell_state import CheckBellState
from qdash_qubex.tasks.two_qubit.check_bell_state_tomography import CheckBellStateTomography
from qdash_qubex.tasks.two_qubit.check_coupling_strength import CheckCouplingStrength
from qdash_qubex.tasks.two_qubit.check_cross_resonance import CheckCrossResonance
from qdash_qubex.tasks.two_qubit.check_jazz import CheckJAZZ
from qdash_qubex.tasks.two_qubit.check_zx90 import CheckZX90
from qdash_qubex.tasks.two_qubit.create_zx90 import CreateZX90

if TYPE_CHECKING:
    from qdash_qubex.tasks.base import QubexTask

BOX_SETUP_TASKS: Final[tuple[type[QubexTask], ...]] = (
    CheckNoise,
    CheckStatus,
    Configure,
    ConfigureEF,
    ConfigureAll,
    CorrectCaptureDelay,
    DumpBox,
    LinkUp,
    ReadoutConfigure,
)
CW_TASKS: Final[tuple[type[QubexTask], ...]] = (
    CheckControlAmplitude,
    CheckQubitFrequencyWindow,
    CheckQubitSpectroscopy,
    CheckResonatorQubitMapping,
    CheckResonatorSpectroscopy,
    CheckWaveform,
)
ONE_QUBIT_COARSE_TASKS: Final[tuple[type[QubexTask], ...]] = (
    CheckAdaptiveChevron,
    CheckAdaptiveRamsey,
    CheckChevron,
    CheckCoarseReadoutParams,
    CheckHPIPulse,
    CheckOptimalReadoutAmplitude,
    CheckOptimalReadoutFrequency,
    CheckPIPulse,
    CheckRabi,
    CheckRamsey,
    CheckT1,
    CheckT1Average,
    CheckT2Echo,
    CheckT2EchoAverage,
    CreateHPIPulse,
    CreatePIPulse,
)
ONE_QUBIT_FINE_TASKS: Final[tuple[type[QubexTask], ...]] = (
    CheckAdaptiveEFChevron,
    CheckAdaptiveFHChevron,
    CheckDRAGHPIPulse,
    CheckDRAGPIPulse,
    CheckEFChevron,
    CheckEFRabi,
    CheckFHChevron,
    CreateDRAGHPIPulse,
    CreateDRAGPIPulse,
    CreateEFHPIPulse,
    CreateEFPIPulse,
)
MEASUREMENT_TASKS: Final[tuple[type[QubexTask], ...]] = (
    CheckCKP,
    CheckCPMGNoiseSpectroscopy,
    CheckGEFRelaxation,
    CheckQuantumEfficiency,
    CheckReadoutMIST,
    CheckSpinLockSpectroscopy,
    CheckThermalExcitation,
    EFReadoutClassification,
    ReadoutClassification,
)
TWO_QUBIT_TASKS: Final[tuple[type[QubexTask], ...]] = (
    CheckBellState,
    CheckBellStateTomography,
    CheckCouplingStrength,
    CheckCrossResonance,
    CheckJAZZ,
    CheckZX90,
    CreateZX90,
)
BENCHMARK_TASKS: Final[tuple[type[QubexTask], ...]] = (
    Check1QGateCoherenceLimit,
    Check2QGateCoherenceLimit,
    RandomizedBenchmarking,
    X90InterleavedRandomizedBenchmarking,
    X90InterleavedRandomizedBenchmarkingV2,
    X180InterleavedRandomizedBenchmarking,
    X180InterleavedRandomizedBenchmarkingV2,
    ZX90InterleavedRandomizedBenchmarking,
    ZX90InterleavedRandomizedBenchmarkingV2,
)

ALL_TASKS: Final[tuple[type[QubexTask], ...]] = (
    *BOX_SETUP_TASKS,
    *CW_TASKS,
    *ONE_QUBIT_COARSE_TASKS,
    *ONE_QUBIT_FINE_TASKS,
    *MEASUREMENT_TASKS,
    *TWO_QUBIT_TASKS,
    *BENCHMARK_TASKS,
)

__all__ = [
    "ALL_TASKS",
    "BENCHMARK_TASKS",
    "BOX_SETUP_TASKS",
    "CW_TASKS",
    "MEASUREMENT_TASKS",
    "ONE_QUBIT_COARSE_TASKS",
    "ONE_QUBIT_FINE_TASKS",
    "TWO_QUBIT_TASKS",
    "Check1QGateCoherenceLimit",
    "Check2QGateCoherenceLimit",
    "CheckAdaptiveChevron",
    "CheckAdaptiveEFChevron",
    "CheckAdaptiveFHChevron",
    "CheckAdaptiveRamsey",
    "CheckBellState",
    "CheckBellStateTomography",
    "CheckCKP",
    "CheckCPMGNoiseSpectroscopy",
    "CheckChevron",
    "CheckCoarseReadoutParams",
    "CheckControlAmplitude",
    "CheckCouplingStrength",
    "CheckCrossResonance",
    "CheckDRAGHPIPulse",
    "CheckDRAGPIPulse",
    "CheckEFChevron",
    "CheckEFRabi",
    "CheckFHChevron",
    "CheckGEFRelaxation",
    "CheckHPIPulse",
    "CheckJAZZ",
    "CheckNoise",
    "CheckOptimalReadoutAmplitude",
    "CheckOptimalReadoutFrequency",
    "CheckPIPulse",
    "CheckQuantumEfficiency",
    "CheckQubitFrequencyWindow",
    "CheckQubitSpectroscopy",
    "CheckRabi",
    "CheckRamsey",
    "CheckReadoutMIST",
    "CheckResonatorQubitMapping",
    "CheckResonatorSpectroscopy",
    "CheckSpinLockSpectroscopy",
    "CheckStatus",
    "CheckT1",
    "CheckT1Average",
    "CheckT2Echo",
    "CheckT2EchoAverage",
    "CheckThermalExcitation",
    "CheckWaveform",
    "CheckZX90",
    "Configure",
    "ConfigureAll",
    "ConfigureEF",
    "CorrectCaptureDelay",
    "CreateDRAGHPIPulse",
    "CreateDRAGPIPulse",
    "CreateEFHPIPulse",
    "CreateEFPIPulse",
    "CreateHPIPulse",
    "CreatePIPulse",
    "CreateZX90",
    "DumpBox",
    "EFReadoutClassification",
    "LinkUp",
    "RandomizedBenchmarking",
    "ReadoutClassification",
    "ReadoutConfigure",
    "X90InterleavedRandomizedBenchmarking",
    "X90InterleavedRandomizedBenchmarkingV2",
    "X180InterleavedRandomizedBenchmarking",
    "X180InterleavedRandomizedBenchmarkingV2",
    "ZX90InterleavedRandomizedBenchmarking",
    "ZX90InterleavedRandomizedBenchmarkingV2",
]
