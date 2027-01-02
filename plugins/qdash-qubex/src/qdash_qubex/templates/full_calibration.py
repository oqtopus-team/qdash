"""Full calibration using step-based pipeline.

This template demonstrates the step-based calibration API.

Execution flow:
    1. ConfigureAll: Push the current full-chip configuration to the selected MUXes
    2. OneQubit (one_qubit_check): Basic 1Q characterization (Rabi, HPI, T1, T2, Ramsey)
    3. FilterByStatus: Each successful qubit goes on without waiting for the others
    4. OneQubit (one_qubit_fine_tune): Advanced 1Q calibration (DRAG, RB, X90 IRB)
    5. FilterByMetric: Filter by the X90 IRB gate fidelity threshold
    6. TwoQubit (two_qubit_calibration): 2Q coupling calibration on the pairs the
       ``qubex-cr`` planner selects among the remaining qubits

Example:
    full_calibration(
        username="alice",
        chip_id="64Qv3",
        mux_ids=[0, 1, 2, 3],
    )
"""

import math
from typing import Any

from qdash.calibration import (
    ConfigureAll,
    FilterByMetric,
    FilterByStatus,
    MuxTargets,
    OneQubit,
    TaskCall,
    TwoQubit,
    sweep,
)
from qdash.workflow import CalibrationSession, calibration_flow, resolve_calib_context

SHORT_INTERVAL = 256 * 1024
STANDARD_INTERVAL = 384 * 1024
LONG_INTERVAL = 512 * 1024

FULL_1Q_CHECK_TASKS: list[TaskCall] = [
    # Update control amplitude, then measure again at the updated amplitude.
    TaskCall(name="CheckRabi", call_id="rabi_amplitude_update", run={"interval": SHORT_INTERVAL}),
    TaskCall(
        name="CheckRabi", call_id="rabi_at_updated_amplitude", run={"interval": SHORT_INTERVAL}
    ),
    TaskCall(
        name="CreateHPIPulse",
        call_id="hpi_create_first",
        run={"hpi_duration": 32, "interval": SHORT_INTERVAL},
    ),
    TaskCall(name="CheckHPIPulse", call_id="hpi_check_first", run={"interval": STANDARD_INTERVAL}),
    # TaskCall(name="CheckOptimalReadoutFrequency", run={"interval": STANDARD_INTERVAL}),
    # Second pass at the settings the first pass produced.
    TaskCall(name="CheckRabi", call_id="rabi_second_pass", run={"interval": SHORT_INTERVAL}),
    TaskCall(
        name="CreateHPIPulse",
        call_id="hpi_create_second",
        run={"hpi_duration": 32, "interval": SHORT_INTERVAL},
    ),
    TaskCall(name="CheckHPIPulse", call_id="hpi_check_second", run={"interval": STANDARD_INTERVAL}),
    TaskCall(
        name="CheckT1",
        run={
            "interval": STANDARD_INTERVAL,
            "time_range": sweep.logspace(math.log10(100), math.log10(1_000_000), 41),
        },
    ),
    TaskCall(
        name="CheckT2Echo",
        run={
            "interval": STANDARD_INTERVAL,
            "time_range": sweep.logspace(math.log10(100), math.log10(1_000_000), 41),
        },
    ),
    TaskCall(
        name="CheckAdaptiveRamsey",
        run={
            "coarse_time_range": sweep.arange(0, 10_001, 100),
            "coarse_detuning": 0.001,
            "fine_time_range": sweep.arange(0, 50_001, 500),
            "fine_detuning": 0.0002,
            "interval": STANDARD_INTERVAL,
        },
    ),
]

FULL_1Q_FINE_TUNE_TASKS: list[TaskCall] = [
    TaskCall(name="CheckRabi", run={"interval": SHORT_INTERVAL}),
    TaskCall(name="CreateHPIPulse", run={"hpi_duration": 32, "interval": SHORT_INTERVAL}),
    TaskCall(name="CheckHPIPulse", run={"interval": STANDARD_INTERVAL}),
    TaskCall(name="CreatePIPulse", run={"pi_duration": 32, "interval": SHORT_INTERVAL}),
    TaskCall(name="CheckPIPulse", run={"interval": STANDARD_INTERVAL}),
    TaskCall(
        name="CreateDRAGHPIPulse", run={"drag_hpi_duration": 16, "interval": STANDARD_INTERVAL}
    ),
    TaskCall(name="CheckDRAGHPIPulse", run={"interval": STANDARD_INTERVAL}),
    TaskCall(name="CreateDRAGPIPulse", run={"drag_pi_duration": 24, "interval": STANDARD_INTERVAL}),
    TaskCall(name="CheckDRAGPIPulse", run={"interval": STANDARD_INTERVAL}),
    TaskCall(name="ReadoutClassification", run={"shots": 16384, "interval": LONG_INTERVAL}),
    TaskCall(
        name="CheckT1Average",
        run={
            "interval": STANDARD_INTERVAL,
            "time_range": sweep.logspace(math.log10(100), math.log10(1_000_000), 41),
        },
    ),
    TaskCall(
        name="CheckT2EchoAverage",
        run={
            "interval": STANDARD_INTERVAL,
            "time_range": sweep.logspace(math.log10(100), math.log10(1_000_000), 41),
        },
    ),
    TaskCall(name="Check1QGateCoherenceLimit"),
    TaskCall(
        name="RandomizedBenchmarking",
        run={"n_trials": 30, "shots": 1024, "interval": LONG_INTERVAL},
    ),
    TaskCall(
        name="X90InterleavedRandomizedBenchmarking",
        run={"n_trials": 30, "shots": 1024, "interval": LONG_INTERVAL},
    ),
    # Beta paired-IRB task; planned to be merged into v1 after evaluation:
    # TaskCall(
    #     name="X90InterleavedRandomizedBenchmarkingV2",
    #     run={
    #         "n_cliffords_range": (0, 32, 64, 128, 256, 512, 1024, 2048, 4096),
    #         "n_trials": 30,
    #         "shots": 1024,
    #         "interval": LONG_INTERVAL,
    #     },
    # ),
]

FULL_2Q_TASKS: list[TaskCall] = [
    TaskCall(
        name="CheckCrossResonance",
        run={
            "adiabatic_safe_factor": 0.80,
            "max_amplitude": 1.0,
            "max_time_range": 8192,
            "interval": STANDARD_INTERVAL,
        },
    ),
    TaskCall(
        name="CreateZX90",
        run={"adiabatic_safe_factor": 0.85, "interval": STANDARD_INTERVAL},
    ),
    TaskCall(name="CheckZX90", run={"interval": STANDARD_INTERVAL}),
    TaskCall(name="CheckBellState", run={"interval": STANDARD_INTERVAL}),
    TaskCall(name="CheckBellStateTomography", run={"interval": LONG_INTERVAL}),
    TaskCall(name="Check2QGateCoherenceLimit"),
    TaskCall(
        name="ZX90InterleavedRandomizedBenchmarking",
        run={"n_trials": 30, "shots": 1024, "interval": LONG_INTERVAL},
    ),
    # Beta paired-IRB task; planned to be merged into v1 after evaluation:
    # TaskCall(
    #     name="ZX90InterleavedRandomizedBenchmarkingV2",
    #     run={
    #         "n_cliffords_range": (0, 2, 4, 8, 16, 32, 64, 128, 256),
    #         "n_trials": 30,
    #         "shots": 1024,
    #         "interval": LONG_INTERVAL,
    #     },
    # ),
]


@calibration_flow(session_name="Full Calibration")
def full_calibration(
    username: str,
    chip_id: str,
    mux_ids: list[int] | None = None,
    exclude_qids: list[str] | None = None,
    qids: list[str] | None = None,
    tags: list[str] | None = None,
    flow_name: str | None = None,
    project_id: str | None = None,
    fidelity_threshold: float = 0.90,
    max_parallel_ops: int = 10,
    inverse: bool = False,
) -> Any:
    """Full calibration using step-based pipeline.

    Args:
        username: User name (from UI)
        chip_id: Chip ID (from UI)
        mux_ids: MUX IDs to calibrate (required)
        exclude_qids: Qubit IDs to exclude
        qids: Not used (for UI compatibility)
        flow_name: Saved flow name QDash injects at launch; keep it in the signature
            and do not pass it on (session.run reads the launch name itself)
        project_id: Project ID (auto-injected)
        fidelity_threshold: Minimum X90 fidelity for 2Q candidates (default: 0.90)
        max_parallel_ops: Max parallel CR operations (default: 10)
        inverse: CR direction control based on checkerboard pattern.
            False (default): Forward direction - control qubit is at even parity
            position (lower design frequency).
            True: Reverse direction - control qubit is at odd parity position
            (higher design frequency).

    Returns:
        Pipeline results with typed step outputs
    """
    # =========================================================================
    # Configuration
    # =========================================================================

    if mux_ids is None:
        raise ValueError("mux_ids is required; select MUX targets before running this flow")
    if exclude_qids is None:
        exclude_qids = []

    # =========================================================================
    # Define Targets
    # =========================================================================

    targets = MuxTargets(mux_ids=mux_ids, exclude_qids=exclude_qids)

    # =========================================================================
    # Define Pipeline Steps
    # =========================================================================

    steps = [
        # Stage 0: Push current configuration to all selected MUXes
        ConfigureAll(),
        # Stage 1: Basic 1Q characterization
        OneQubit(
            step_id="one_qubit_check",
            tasks=FULL_1Q_CHECK_TASKS,
        ),
        FilterByStatus(step="one_qubit_check"),  # Each successful qubit goes on by itself
        # Stage 2: Advanced 1Q calibration (DRAG, RB, IRB)
        OneQubit(
            step_id="one_qubit_fine_tune",
            tasks=FULL_1Q_FINE_TUNE_TASKS,
        ),
        # Stage 3: Filter by the X90 IRB gate fidelity
        FilterByMetric(
            step="one_qubit_fine_tune",
            call_id="X90InterleavedRandomizedBenchmarking",
            metric="x90_gate_fidelity",
            threshold=fidelity_threshold,
        ),
        # Stage 4: 2Q calibration on the CR pairs qubex-cr selects, in the given direction.
        # The planner needs every remaining qubit, so this step waits for the filter.
        TwoQubit(
            step_id="two_qubit_calibration",
            tasks=FULL_2Q_TASKS,
            target_planner="qubex-cr",
            target_planner_options={"inverse": inverse},
            max_parallel_ops=max_parallel_ops,
        ),
    ]

    # =========================================================================
    # Execute Pipeline
    # =========================================================================

    context = resolve_calib_context(username, chip_id, project_id=project_id)
    session = CalibrationSession.from_context(context)
    return session.run(
        targets=targets,
        steps=steps,
        default_run_parameters={
            "readout_duration": 1024,
            "interval": 256 * 1024,
        },
        tags=tags,
    )
