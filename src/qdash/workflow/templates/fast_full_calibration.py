"""Fast full calibration using a shortened step-based pipeline.

This template keeps the end-to-end 1Q-to-2Q flow from full_calibration, but
skips long or duplicated 1Q coherence checks. It is intended for quicker daily
passes when the chip is already close to a calibrated state.

Execution flow:
    1. ConfigureAll: Push the current full-chip configuration to the selected MUXes
    2. OneQubit (one_qubit_check): Fast pulse sanity check, then Ramsey
    3. FilterByStatus: Filter to only successful qubits
    4. ConfigureAll: Push the current configuration again before fine-tuning
    5. OneQubit (one_qubit_fine_tune): Pulse/readout/RB/X90 IRB tune without T1/T2 averages
    6. FilterByMetric: Filter by the X90 IRB gate fidelity threshold
    7. GenerateCRSchedule: Generate 2Q execution schedule
    8. TwoQubit (two_qubit_calibration): 2Q coupling calibration

Example:
    fast_full_calibration(
        username="alice",
        chip_id="64Qv3",
        mux_ids=[0, 1, 2, 3],
    )
"""

from typing import Any

from qdash.calibration import (
    ConfigureAll,
    FilterByMetric,
    FilterByStatus,
    GenerateCRSchedule,
    MuxTargets,
    OneQubit,
    TaskCall,
    TwoQubit,
)
from qdash.workflow import CalibrationSession, calibration_flow, resolve_calib_context

FAST_1Q_CHECK_TASKS: list[TaskCall] = [
    TaskCall(name="CheckRabi"),
    TaskCall(name="CreateHPIPulse", run={"hpi_duration": 32}),
    TaskCall(name="CheckHPIPulse"),
    TaskCall(name="CheckRamsey"),
]

FAST_1Q_FINE_TUNE_TASKS: list[TaskCall] = [
    TaskCall(name="CheckRabi"),
    TaskCall(name="CreateHPIPulse", run={"hpi_duration": 32}),
    TaskCall(name="CheckHPIPulse"),
    TaskCall(name="CreatePIPulse", run={"pi_duration": 32}),
    TaskCall(name="CheckPIPulse"),
    TaskCall(name="CreateDRAGHPIPulse", run={"drag_hpi_duration": 16}),
    TaskCall(name="CheckDRAGHPIPulse"),
    TaskCall(name="CreateDRAGPIPulse", run={"drag_pi_duration": 24}),
    TaskCall(name="CheckDRAGPIPulse"),
    TaskCall(name="ReadoutClassification"),
    TaskCall(name="RandomizedBenchmarking"),
    TaskCall(name="X90InterleavedRandomizedBenchmarking"),
    # Beta paired-IRB task; planned to be merged into v1 after evaluation:
    # TaskCall(
    #     name="X90InterleavedRandomizedBenchmarkingV2",
    #     run={"n_cliffords_range": (0, 32, 64, 128, 256, 512, 1024, 2048, 4096)},
    # ),
]

# Final step: calibrate and validate each scheduled coupling, then benchmark it.
FAST_2Q_TASKS: list[TaskCall] = [
    TaskCall(
        name="CheckCrossResonance",
        # Uncomment to tune the CR parameter search.
        # run={
        #     "adiabatic_safe_factor": 0.65,
        #     "max_amplitude": 0.85,
        #     "max_time_range": 8192,
        # },
    ),
    TaskCall(name="CreateZX90"),
    TaskCall(name="CheckZX90"),
    TaskCall(name="CheckBellState"),
    TaskCall(name="CheckBellStateTomography"),
    TaskCall(name="ZX90InterleavedRandomizedBenchmarking"),
    # Beta paired-IRB task; planned to be merged into v1 after evaluation:
    # TaskCall(
    #     name="ZX90InterleavedRandomizedBenchmarkingV2",
    #     run={"n_cliffords_range": (0, 2, 4, 8, 16, 32, 64, 128, 256)},
    # ),
]


@calibration_flow(session_name="Fast Full Calibration")
def fast_full_calibration(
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
    """Fast full calibration using a shortened step-based pipeline.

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
            False (default): forward direction. True: reverse direction.

    Returns:
        Pipeline results with typed step outputs.
    """
    _ = qids

    if mux_ids is None:
        raise ValueError("mux_ids is required; select MUX targets before running this flow")
    if exclude_qids is None:
        exclude_qids = []

    targets = MuxTargets(mux_ids=mux_ids, exclude_qids=exclude_qids)

    steps = [
        ConfigureAll(),
        OneQubit(
            step_id="one_qubit_check",
            execution_mode="parallel_by_round",
            tasks=FAST_1Q_CHECK_TASKS,
        ),
        FilterByStatus(step="one_qubit_check"),
        # Reconfigure the selected MUXes; FilterByStatus's candidates carry over.
        ConfigureAll(step_id="configure_all_before_fine_tune"),
        OneQubit(
            step_id="one_qubit_fine_tune",
            execution_mode="parallel_by_round",
            tasks=FAST_1Q_FINE_TUNE_TASKS,
        ),
        FilterByMetric(
            step="one_qubit_fine_tune",
            call_id="X90InterleavedRandomizedBenchmarking",
            metric="x90_gate_fidelity",
            threshold=fidelity_threshold,
        ),
        GenerateCRSchedule(max_parallel_ops=max_parallel_ops, inverse=inverse),
        TwoQubit(step_id="two_qubit_calibration", tasks=FAST_2Q_TASKS),
    ]

    context = resolve_calib_context(username, chip_id, project_id=project_id)
    session = CalibrationSession.from_context(context)
    return session.run(
        targets=targets,
        steps=steps,
        default_run_parameters={
            "readout_duration": 1024,
            "interval": 150 * 1024,
        },
        tags=tags,
    )
