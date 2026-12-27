"""Coarse 1-qubit calibration through Ramsey, based on the one_qubit check stage.

Run this after bring-up has established the qubit frequency, control amplitude,
and readout settings. The flow applies the current hardware configuration,
refines readout settings, runs Rabi and calibrates/checks HPI, PI, DRAG HPI, and
DRAG PI, then measures T1/T2Echo and Ramsey
for explicitly selected MUXes or qubits.

Example:
    coarse_one(username="alice", chip_id="64Qv3", mux_ids=[0, 1])
"""

import math
from typing import Any

from qdash.calibration import (
    CalibrationTargets,
    MuxTargets,
    OneQubit,
    QubitTargets,
    TaskCall,
    sweep,
)
from qdash.workflow import CalibrationSession, calibration_flow, resolve_calib_context

SHORT_INTERVAL = 256 * 1024
STANDARD_INTERVAL = 384 * 1024


@calibration_flow(session_name="Coarse 1Q Calibration")
def coarse_one(
    username: str,
    chip_id: str,
    mux_ids: list[int] | None = None,
    exclude_qids: list[str] | None = None,
    qids: list[str] | None = None,
    tags: list[str] | None = None,
    flow_name: str | None = None,
    project_id: str | None = None,
) -> Any:
    """Run the coarse 1-qubit check stage through Ramsey.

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
        Pipeline results with the one_qubit_check step output
    """
    targets: CalibrationTargets
    if mux_ids is not None:
        targets = MuxTargets(mux_ids=mux_ids, exclude_qids=exclude_qids or [])
    elif qids is not None:
        targets = QubitTargets(qids=qids)
    else:
        raise ValueError("mux_ids or qids is required; select targets before running this flow")

    steps = [
        OneQubit(
            step_id="one_qubit_check",
            execution_mode="parallel_by_round",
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
                    name="CreateHPIPulse", run={"hpi_duration": 32, "interval": SHORT_INTERVAL}
                ),
                TaskCall(name="CheckHPIPulse", run={"interval": STANDARD_INTERVAL}),
                TaskCall(name="CreatePIPulse", run={"pi_duration": 32, "interval": SHORT_INTERVAL}),
                TaskCall(name="CheckPIPulse", run={"interval": STANDARD_INTERVAL}),
                TaskCall(
                    name="CreateDRAGHPIPulse",
                    run={"drag_hpi_duration": 16, "interval": STANDARD_INTERVAL},
                ),
                TaskCall(name="CheckDRAGHPIPulse", run={"interval": STANDARD_INTERVAL}),
                TaskCall(
                    name="CreateDRAGPIPulse",
                    run={"drag_pi_duration": 24, "interval": STANDARD_INTERVAL},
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
