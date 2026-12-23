"""End-to-end GE, EF, and two-qubit characterization.

GE and EF refer to the ground-to-first-excited and first-to-second-excited transitions.
The pipeline runs in this order:

1. Configure all selected MUXes once (always).
2. GE calibration and filtering (always).
3. Capture the coupling schedule from GE-successful qubits (if enabled).
4. GE characterization (optional).
5. EF calibration, filtering, and characterization (optional).
6. Coupling characterization with JAZZ using the captured schedule (optional).

The selected MUXes are configured once before calibration. Calibration stages stop the affected
qubit after the first failed task, while characterization stages record each measurement failure
and continue with the remaining measurements.

Edit the task calls below to change measurement order and to tune sweeps, shots, pulse
durations, and intervals. Time values are in ns and frequency values are in GHz.

Example:
    characterization(
        username="alice",
        chip_id="64Qv3",
        mux_ids=[0, 1, 2, 3],
    )
"""

import math
from typing import Any

from qdash.calibration import (
    CalibrationTargets,
    ConfigureAll,
    ExecutionStep,
    FilterByStatus,
    GenerateCRSchedule,
    MuxTargets,
    OneQubit,
    QubitTargets,
    TaskCall,
    TwoQubit,
    sweep,
)
from qdash.workflow import CalibrationSession, calibration_flow, resolve_calib_context

SHORT_INTERVAL = 256 * 1024
STANDARD_INTERVAL = 384 * 1024
LONG_INTERVAL = 512 * 1024

GE_CALIBRATION_TASKS: list[TaskCall] = [
    TaskCall(
        name="CheckRabi",
        run={"time_range": sweep.range(0, 401, 8), "shots": 2048, "interval": SHORT_INTERVAL},
    ),
    TaskCall(
        name="CreateHPIPulse",
        run={"hpi_duration": 32, "shots": 2048, "interval": SHORT_INTERVAL},
    ),
    TaskCall(
        name="CreatePIPulse",
        run={"pi_duration": 32, "shots": 2048, "interval": SHORT_INTERVAL},
    ),
    TaskCall(
        name="CreateDRAGHPIPulse",
        run={"drag_hpi_duration": 16, "shots": 2048, "interval": STANDARD_INTERVAL},
    ),
    TaskCall(
        name="CreateDRAGPIPulse",
        run={"drag_pi_duration": 24, "shots": 2048, "interval": STANDARD_INTERVAL},
    ),
    TaskCall(name="ReadoutClassification", run={"shots": 16384, "interval": LONG_INTERVAL}),
]

GE_CHARACTERIZATION_TASKS: list[TaskCall] = [
    TaskCall(
        name="CheckT1Average",
        run={
            "time_range": sweep.logspace(math.log10(100), math.log10(1_000_000), 41),
            "shots": 1024,
            "interval": STANDARD_INTERVAL,
            "n_runs": 8,
        },
    ),
    TaskCall(
        name="CheckT2EchoAverage",
        run={
            "time_range": sweep.logspace(math.log10(100), math.log10(1_000_000), 41),
            "shots": 1024,
            "interval": STANDARD_INTERVAL,
            "n_runs": 8,
        },
    ),
    TaskCall(
        name="CheckCKP",
        run={
            # Set qubit_detuning_range/resonator_detuning_range to explicit lists
            # here when the Qubex target-specific defaults are not appropriate.
            "shots": 512,
            "interval": STANDARD_INTERVAL,
            "target_min_qubit_detuning": -0.02,
        },
    ),
    TaskCall(
        name="CheckQuantumEfficiency",
        run={
            # Add amplitude_range=[...] to replace Qubex's target-specific sweep.
            "shots": 1024,
            "interval": STANDARD_INTERVAL,
        },
    ),
    TaskCall(
        name="CheckCPMGNoiseSpectroscopy",
        run={
            "frequency_range": sweep.linspace(0.0005, 0.004, 20),
            "time_range": sweep.logspace(math.log10(200.0), math.log10(200_000.0), 31),
            "shots": 1024,
            "interval": STANDARD_INTERVAL,
            "pi_pulse_pattern": "++++",
        },
    ),
    TaskCall(
        name="CheckSpinLockSpectroscopy",
        run={
            "spin_lock_frequency_range": sweep.linspace(0.004, 0.1, 25),
            # Add duration_range=[...] to replace the T1/T2-derived sweep.
            "shots": 1024,
            "interval": STANDARD_INTERVAL,
        },
    ),
]

EF_CALIBRATION_TASKS: list[TaskCall] = [
    TaskCall(
        name="CheckAdaptiveEFChevron",
        run={
            "detuning_range": sweep.linspace(-0.05, 0.05, 41),
            "time_range": sweep.range(0, 257, 8),
            "shots": 256,
            "interval": SHORT_INTERVAL,
            "minimum_peak_background_rms_ratio": 5.0,
        },
    ),
    TaskCall(
        name="CheckEFRabi",
        run={"time_range": sweep.range(0, 401, 8), "shots": 2048, "interval": SHORT_INTERVAL},
    ),
    TaskCall(
        name="CreateEFHPIPulse",
        run={"ef_hpi_duration": 32, "shots": 2048, "interval": STANDARD_INTERVAL},
    ),
    TaskCall(
        name="CreateEFPIPulse",
        run={"ef_pi_duration": 32, "shots": 2048, "interval": STANDARD_INTERVAL},
    ),
    TaskCall(name="EFReadoutClassification", run={"shots": 2048, "interval": LONG_INTERVAL}),
]

EF_CHARACTERIZATION_TASKS: list[TaskCall] = [
    TaskCall(
        name="CheckGEFRelaxation",
        run={
            "time_range": sweep.logspace(math.log10(200), math.log10(200_000), 18),
            "shots": 4096,
            "calibration_shots": 8192,
            "interval": LONG_INTERVAL,
        },
    ),
    TaskCall(name="CheckThermalExcitation", run={"shots": 256 * 1024, "interval": LONG_INTERVAL}),
    TaskCall(
        name="CheckReadoutMIST",
        run={
            "cycle_gap": 0.0,
            "measure_reference": True,
            "shots": 4096,
            "calibration_shots": 8192,
            "interval": LONG_INTERVAL,
        },
    ),
    TaskCall(
        name="CheckAdaptiveFHChevron",
        run={
            "detuning_range": sweep.linspace(-0.05, 0.05, 41),
            "time_range": sweep.range(0, 257, 8),
            "shots": 256,
            "interval": STANDARD_INTERVAL,
            "minimum_peak_background_rms_ratio": 5.0,
        },
    ),
]

COUPLING_CHARACTERIZATION_TASKS: list[TaskCall] = [
    TaskCall(
        name="CheckCouplingStrength",
        run={
            "time_range": sweep.arange(0, 20_001, 400),
            "shots": 1024,
            "interval": STANDARD_INTERVAL,
        },
    ),
]


@calibration_flow(session_name="Characterization")
def characterization(
    username: str,
    chip_id: str,
    mux_ids: list[int] | None = None,
    exclude_qids: list[str] | None = None,
    qids: list[str] | None = None,
    run_ge_characterization: bool = True,
    run_ef_characterization: bool = True,
    run_coupling_characterization: bool = True,
    max_parallel_couplings: int = 10,
    reverse_coupling_direction: bool = False,
    tags: list[str] | None = None,
    flow_name: str | None = None,
    project_id: str | None = None,
) -> Any:
    """Calibrate the selected qubits and run the requested characterization stages.

    Args:
        username: User name supplied by QDash.
        chip_id: Chip to calibrate.
        mux_ids: MUX targets; takes precedence over qids when supplied.
        exclude_qids: Qubits to remove from the MUX selection.
        qids: Individual targets when mux_ids is not supplied.
        run_ge_characterization: Measure GE properties after the required GE calibration.
        run_ef_characterization: Calibrate EF, then characterize EF-successful qubits.
        run_coupling_characterization: Run JAZZ for GE-successful pairs after optional EF work.
            Static ZZ is always measured. Coupling strength is calculated when QDash contains
            calibrated anharmonicities for both qubits. EF failures do not remove scheduled pairs.
        max_parallel_couplings: Maximum coupling pairs in each schedule group.
        reverse_coupling_direction: Reverse the CR direction used to select coupling pairs.
        tags: Tags applied to execution history.
        flow_name: Saved flow name QDash injects at launch; keep it in the signature
            and do not pass it on (session.run reads the launch name itself).
        project_id: Project ID supplied by QDash.
    """
    if not any((run_ge_characterization, run_ef_characterization, run_coupling_characterization)):
        raise ValueError("at least one characterization stage must be enabled")

    targets: CalibrationTargets
    if mux_ids is not None:
        targets = MuxTargets(mux_ids=mux_ids, exclude_qids=exclude_qids or [])
    elif qids is not None:
        targets = QubitTargets(qids=qids)
    else:
        raise ValueError("mux_ids or qids is required; select targets before running this flow")

    enabled_tasks = [*GE_CALIBRATION_TASKS]
    if run_ge_characterization:
        enabled_tasks.extend(GE_CHARACTERIZATION_TASKS)
    if run_ef_characterization:
        enabled_tasks.extend((*EF_CALIBRATION_TASKS, *EF_CHARACTERIZATION_TASKS))
    if run_coupling_characterization:
        enabled_tasks.extend(COUPLING_CHARACTERIZATION_TASKS)

    # FH Chevron requires the GE/EF/FH layout. Other EF measurements use the
    # GE/EF/CR layout, while a flow without EF can use the GE/CR/CR layout.
    enabled_names = {call.name for call in enabled_tasks}
    if "CheckAdaptiveFHChevron" in enabled_names:
        configuration_mode = "ge-ef-fh"
    elif run_ef_characterization:
        configuration_mode = "ge-ef-cr"
    else:
        configuration_mode = "ge-cr-cr"

    # Configure the selected MUXes once; later steps and their isolated workers
    # run in the layout this ConfigureAll call selects.
    steps: list[ExecutionStep] = [
        ConfigureAll(
            call=TaskCall(name="ConfigureAll", run={"configuration_mode": configuration_mode})
        ),
        # 2. GE calibration: retain only qubits whose calibration succeeded.
        OneQubit(
            step_id="one_qubit_check",
            execution_mode="parallel_by_round",
            tasks=GE_CALIBRATION_TASKS,
        ),
        FilterByStatus(step="one_qubit_check"),
    ]

    # 3. Capture coupling pairs before any EF filtering changes candidate_qids.
    if run_coupling_characterization:
        steps.append(
            GenerateCRSchedule(
                max_parallel_ops=max_parallel_couplings,
                inverse=reverse_coupling_direction,
            )
        )

    # 4. GE characterization: record failures and continue independent measurements.
    if run_ge_characterization:
        steps.append(
            OneQubit(
                step_id="ge_characterization",
                tasks=GE_CHARACTERIZATION_TASKS,
                execution_mode="parallel_by_round",
                continue_on_failure=True,
            )
        )

    # 5. EF calibration, filtering, and characterization.
    if run_ef_characterization:
        steps.extend(
            [
                OneQubit(
                    step_id="one_qubit_fine_tune",
                    execution_mode="parallel_by_round",
                    tasks=EF_CALIBRATION_TASKS,
                ),
                FilterByStatus(step="one_qubit_fine_tune"),
                OneQubit(
                    step_id="ef_characterization",
                    tasks=EF_CHARACTERIZATION_TASKS,
                    execution_mode="parallel_by_round",
                    continue_on_failure=True,
                ),
            ]
        )

    # 6. Coupling characterization using the saved GE schedule.
    if run_coupling_characterization:
        steps.append(
            TwoQubit(
                step_id="coupling_characterization",
                tasks=COUPLING_CHARACTERIZATION_TASKS,
                max_parallel_ops=max_parallel_couplings,
                continue_on_failure=True,
            )
        )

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
