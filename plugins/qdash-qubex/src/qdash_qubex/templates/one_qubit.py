"""1-Qubit calibration using step-based pipeline.

This template combines coarse_one and fine_one, advancing successful qubits
from the coarse stage to the fine stage. Each stage has its own Execution.

``batch=True`` (experimental) has Workflow Core V2 run every call of both stages
natively batched: one hardware call measures a call over the qubits it groups
(one MUX slot of every MUX at a time) instead of each qubit in a call of its own.
Every task of the stages has batch execution; a task without it is rejected before
any hardware work.

Example:
    one_qubit(
        username="alice",
        chip_id="64Qv3",
        mux_ids=[0, 1, 2, 3],
    )

    # Native batching (experimental)
    one_qubit(
        username="alice",
        chip_id="64Qv3",
        mux_ids=[0, 1, 2, 3],
        batch=True,
    )
"""

import math
from typing import Any

from qdash.calibration import (
    CalibrationTargets,
    ExecutionStep,
    FilterByStatus,
    MuxTargets,
    OneQubit,
    QubitTargets,
    TaskCall,
    sweep,
)
from qdash.workflow import CalibrationSession, calibration_flow, resolve_calib_context

SHORT_INTERVAL = 256 * 1024
STANDARD_INTERVAL = 384 * 1024
LONG_INTERVAL = 512 * 1024


@calibration_flow(session_name="1Q Calibration")
def one_qubit(
    username: str,
    chip_id: str,
    mux_ids: list[int] | None = None,
    exclude_qids: list[str] | None = None,
    qids: list[str] | None = None,
    tags: list[str] | None = None,
    flow_name: str | None = None,
    project_id: str | None = None,
    check_only: bool = False,
    batch: bool = False,
) -> Any:
    """1-Qubit calibration using step-based pipeline.

    Args:
        username: User name (from UI)
        chip_id: Chip ID (from UI)
        mux_ids: MUX IDs to calibrate when using MUX-based scheduling
        exclude_qids: Qubit IDs to exclude
        qids: Qubit IDs to calibrate when mux_ids is not set
        flow_name: Saved flow name QDash injects at launch; keep it in the signature
            and do not pass it on (session.run reads the launch name itself)
        project_id: Project ID (auto-injected)
        check_only: If True, run only the coarse stage with all four pulse types
        batch: If True (experimental), run every call natively batched on Workflow Core V2

    Returns:
        Pipeline results with typed step outputs
    """
    if exclude_qids is None:
        exclude_qids = []

    targets: CalibrationTargets
    if mux_ids is not None:
        targets = MuxTargets(mux_ids=mux_ids, exclude_qids=exclude_qids)
    elif qids is not None:
        targets = QubitTargets(qids=qids)
    else:
        raise ValueError("mux_ids or qids is required; select targets before running this flow")

    # Pulse durations (ns) shared by every pulse calibration in both stages.
    hpi_duration = 32
    pi_duration = 32
    drag_hpi_duration = 16
    drag_pi_duration = 24

    # Task lists are explicit so this template can be reviewed and edited on its own.
    # Tests keep these stages aligned with coarse_one and fine_one.
    # Step 1: coarse calibration through Ramsey, calibrating and checking all four pulse types.
    # To choose rounds yourself, edit a step to execution_mode="manual" with
    # rounds=[["0", "8"], ["1", "9"]]: rounds run in order, the qubits of a round in
    # parallel, and the chip checks run before any qubit. The rounds must name
    # exactly the step's current qubits, so a manual fine-tune step fails when
    # FilterByStatus drops a qubit it lists. See
    # docs/src/content/docs/user-guide/manual-execution-rounds.mdx.
    # None leaves batching to the backend and keeps the plan of an unbatched run unchanged.
    batched = True if batch else None
    steps: list[ExecutionStep] = [
        OneQubit(
            step_id="one_qubit_check",
            execution_mode="parallel_by_round",
            batch=batched,
            tasks=[
                # Apply the starting configuration before the readout search.
                TaskCall(name="Configure", call_id="configure_initial"),
                TaskCall(name="CheckCoarseReadoutParams", run={"interval": STANDARD_INTERVAL}),
                # Apply the updated readout settings before pulse calibration.
                TaskCall(name="Configure", call_id="configure_readout"),
                # Update control amplitude from the measured Rabi frequency.
                TaskCall(
                    name="CheckRabi",
                    call_id="rabi_amplitude_update",
                    run={"interval": SHORT_INTERVAL},
                ),
                # Measure again at the updated amplitude for HPI creation.
                TaskCall(
                    name="CheckRabi",
                    call_id="rabi_at_updated_amplitude",
                    run={"interval": SHORT_INTERVAL},
                ),
                TaskCall(
                    name="CreateHPIPulse",
                    run={"hpi_duration": hpi_duration, "interval": SHORT_INTERVAL},
                ),
                TaskCall(name="CheckHPIPulse", run={"interval": STANDARD_INTERVAL}),
                TaskCall(
                    name="CreatePIPulse",
                    run={"pi_duration": pi_duration, "interval": SHORT_INTERVAL},
                ),
                TaskCall(name="CheckPIPulse", run={"interval": STANDARD_INTERVAL}),
                TaskCall(
                    name="CreateDRAGHPIPulse",
                    run={"drag_hpi_duration": drag_hpi_duration, "interval": STANDARD_INTERVAL},
                ),
                TaskCall(name="CheckDRAGHPIPulse", run={"interval": STANDARD_INTERVAL}),
                TaskCall(
                    name="CreateDRAGPIPulse",
                    run={"drag_pi_duration": drag_pi_duration, "interval": STANDARD_INTERVAL},
                ),
                TaskCall(name="CheckDRAGPIPulse", run={"interval": STANDARD_INTERVAL}),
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
            ],
        ),
    ]
    if not check_only:
        # Step 3: fine calibration after the successful-qubit filter.
        # Configure applies the latest readout settings before each pulse calibration round.
        fine_tasks: list[TaskCall] = [TaskCall(name="Configure", call_id="configure_round1")]
        for round_name, next_round in (("round1", "round2"), ("round2", "final"), ("final", None)):
            # Calibrate and check HPI -> PI -> DRAG HPI -> DRAG PI at the current settings.
            fine_tasks += [
                TaskCall(
                    name="CheckRabi", call_id=f"rabi_{round_name}", run={"interval": SHORT_INTERVAL}
                ),
                TaskCall(
                    name="CreateHPIPulse",
                    call_id=f"hpi_create_{round_name}",
                    run={"hpi_duration": hpi_duration, "interval": SHORT_INTERVAL},
                ),
                TaskCall(
                    name="CheckHPIPulse",
                    call_id=f"hpi_check_{round_name}",
                    run={"interval": STANDARD_INTERVAL},
                ),
                TaskCall(
                    name="CreatePIPulse",
                    call_id=f"pi_create_{round_name}",
                    run={"pi_duration": pi_duration, "interval": SHORT_INTERVAL},
                ),
                TaskCall(
                    name="CheckPIPulse",
                    call_id=f"pi_check_{round_name}",
                    run={"interval": STANDARD_INTERVAL},
                ),
                TaskCall(
                    name="CreateDRAGHPIPulse",
                    call_id=f"drag_hpi_create_{round_name}",
                    run={"drag_hpi_duration": drag_hpi_duration, "interval": STANDARD_INTERVAL},
                ),
                TaskCall(
                    name="CheckDRAGHPIPulse",
                    call_id=f"drag_hpi_check_{round_name}",
                    run={"interval": STANDARD_INTERVAL},
                ),
                TaskCall(
                    name="CreateDRAGPIPulse",
                    call_id=f"drag_pi_create_{round_name}",
                    run={"drag_pi_duration": drag_pi_duration, "interval": STANDARD_INTERVAL},
                ),
                TaskCall(
                    name="CheckDRAGPIPulse",
                    call_id=f"drag_pi_check_{round_name}",
                    run={"interval": STANDARD_INTERVAL},
                ),
            ]
            if next_round is not None:
                # Tune readout amplitude, then frequency, and apply them before the next round.
                fine_tasks += [
                    TaskCall(
                        name="CheckOptimalReadoutAmplitude",
                        call_id=f"readout_amplitude_{round_name}",
                        run={"interval": LONG_INTERVAL},
                    ),
                    TaskCall(
                        name="CheckOptimalReadoutFrequency",
                        call_id=f"readout_frequency_{round_name}",
                        run={"interval": LONG_INTERVAL},
                    ),
                    TaskCall(name="Configure", call_id=f"configure_{next_round}"),
                ]
        # Classify readout and benchmark only after the final pulse calibration.
        fine_tasks += [
            TaskCall(name="ReadoutClassification", run={"shots": 16384, "interval": LONG_INTERVAL}),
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

        # Run coarse -> filter successful qubits -> fine, with one Execution per stage.
        steps += [
            FilterByStatus(),  # Only proceed with successful qubits
            OneQubit(
                step_id="one_qubit_fine_tune",
                execution_mode="parallel_by_round",
                batch=batched,
                tasks=fine_tasks,
            ),
        ]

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
