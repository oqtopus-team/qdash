"""Fine 1-qubit calibration based on the one_qubit fine-tuning stage.

Run this after coarse_one or an equivalent calibration has established the
qubit frequency, control amplitude, and readout settings. The flow applies
those settings and tunes readout amplitude -> frequency -> amplitude -> frequency.
Configure applies the updated frequency after each amplitude/frequency pair.
Each amplitude/frequency pair starts with fresh Rabi and full pulse calibration
in HPI -> PI -> DRAG HPI -> DRAG PI order, including a check of each pulse.
This refreshes the base pulses as well as the DRAG pulses used for state preparation.
After both rounds, all pulses are calibrated at the final readout settings
before readout classification and randomized benchmarking.

Example:
    fine_one(username="alice", chip_id="64Qv3", mux_ids=[0, 1])
"""

from typing import Any

from qdash.calibration import (
    CalibrationTargets,
    MuxTargets,
    OneQubit,
    QubitTargets,
    TaskCall,
)
from qdash.workflow import CalibrationSession, calibration_flow, resolve_calib_context

SHORT_INTERVAL = 256 * 1024
STANDARD_INTERVAL = 384 * 1024
LONG_INTERVAL = 512 * 1024


@calibration_flow(session_name="Fine 1Q Calibration")
def fine_one(
    username: str,
    chip_id: str,
    mux_ids: list[int] | None = None,
    exclude_qids: list[str] | None = None,
    qids: list[str] | None = None,
    tags: list[str] | None = None,
    flow_name: str | None = None,
    project_id: str | None = None,
) -> Any:
    """Run the 1-qubit fine-tuning stage using existing coarse calibration.

    Args:
        username: User name (from UI)
        chip_id: Chip ID (from UI)
        mux_ids: MUX IDs to calibrate when using MUX-based scheduling
        exclude_qids: Qubit IDs to exclude when using mux_ids
        qids: Qubit IDs to calibrate when mux_ids is not set
        tags: Flow tags
        flow_name: Saved flow name QDash injects at launch; keep it in the signature
            and do not pass it on (session.run reads the launch name itself)
        project_id: Project ID (auto-injected)

    Returns:
        Pipeline results with the one_qubit_fine_tune step output
    """
    targets: CalibrationTargets
    if mux_ids is not None:
        targets = MuxTargets(mux_ids=mux_ids, exclude_qids=exclude_qids or [])
    elif qids is not None:
        targets = QubitTargets(qids=qids)
    else:
        raise ValueError("mux_ids or qids is required; select targets before running this flow")

    # Pulse durations (ns) shared by every round of pulse calibration.
    hpi_duration = 32
    pi_duration = 32
    drag_hpi_duration = 16
    drag_pi_duration = 24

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

    steps = [
        OneQubit(
            step_id="one_qubit_fine_tune",
            execution_mode="parallel_by_round",
            tasks=fine_tasks,
        )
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
