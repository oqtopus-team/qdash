"""Readout waveform check flow template.

This template runs qubex CheckWaveform for selected MUXes or qubits.

Example:
    check_waveform(
        username="alice",
        chip_id="64Qv3",
        mux_ids=[0, 1],
    )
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


@calibration_flow(session_name="Check Waveform")
def check_waveform(
    username: str,
    chip_id: str,
    mux_ids: list[int] | None = None,
    exclude_qids: list[str] | None = None,
    qids: list[str] | None = None,
    scheduling_policy: str = "mux_first",
    tags: list[str] | None = None,
    flow_name: str | None = None,
    project_id: str | None = None,
) -> Any:
    """Run readout waveform checks for selected targets.

    Args:
        username: User name (from UI)
        chip_id: Chip ID (from UI)
        mux_ids: MUX IDs to inspect (uses MUX-based scheduling)
        exclude_qids: Qubit IDs to exclude (only with mux_ids)
        qids: Qubit IDs to inspect (fallback if mux_ids not set)
        scheduling_policy: Order of the ready work (default: "mux_first"):
            - "mux_first": MUXes run in parallel, and when workers are short the ones
              already started finish before new ones start
            - "wavefront": each qubit goes on as soon as its data and hardware are free
            - "round": every qubit finishes a task before any starts the next one
            - "serial": one task on one qubit at a time
        tags: Flow tags
        flow_name: Saved flow name QDash injects at launch; keep it in the signature
            and do not pass it on (session.run reads the launch name itself)
        project_id: Project ID (auto-injected)

    Returns:
        Pipeline results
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

    steps = [
        OneQubit(
            step_id="check_waveform",
            tasks=[TaskCall(name="CheckWaveform")],
            scheduling_policy=scheduling_policy,
        ),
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
