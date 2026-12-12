"""Box setup for selected MUXes with capture delay correction.

This template runs ConfigureAll for the selected MUXes, then CorrectCaptureDelay once per
MUX. ConfigureAll deploys the target instruments (on QuEL-3, the quelware readout and control
instruments) that CorrectCaptureDelay drives. CorrectCaptureDelay centers the readout pulse in the
capture window and writes capture_delay.yaml, plus capture_delay_word.yaml on
QuEL-1. Its figures show the delay sweep before correction and the capture
after it. QuEL-1 and QuEL-3 chips are supported.

Run it first, before resonator spectroscopy: it uses a fixed readout tone and
does not require calibrated readout parameters. Later steps and flows start new
Qubex sessions that reload the params files, so they use the corrected delays.

Example:
    box_setup(
        username="alice",
        chip_id="64Qv3",
        mux_ids=[0, 1, 2, 3],
    )
"""

from typing import Any

from qdash.calibration import (
    BringUp,
    ConfigureAll,
    MuxTargets,
    OneQubitExecutionMode,
    TaskCall,
    sweep,
)
from qdash.workflow import CalibrationSession, calibration_flow, resolve_calib_context


@calibration_flow(session_name="Box Setup")
def box_setup(
    username: str,
    chip_id: str,
    mux_ids: list[int] | None = None,
    exclude_qids: list[str] | None = None,
    qids: list[str] | None = None,
    execution_mode: OneQubitExecutionMode = "parallel_by_mux",
    tags: list[str] | None = None,
    flow_name: str | None = None,
    project_id: str | None = None,
) -> Any:
    """Configure the selected MUXes and correct their QuEL-1 or QuEL-3 capture delays.

    Args:
        username: User name (from UI)
        chip_id: Chip ID (from UI)
        mux_ids: MUX IDs to correct (required)
        exclude_qids: Qubit IDs to exclude
        qids: Not used (for UI compatibility)
        execution_mode: How the one-qubit targets run (default: "parallel_by_mux"):
            - "parallel_by_mux": MUXes run in parallel within the scheduler's hardware
              stages; the qubits of one MUX run one after another
            - "parallel_by_round": the scheduler forms rounds of qubits from different
              MUXes; the next round starts after every qubit of the round has run
              all of its tasks
            - "sequential": one MUX and one qubit at a time
        tags: Flow tags
        flow_name: Saved flow name QDash injects at launch; keep it in the signature
            and do not pass it on (session.run reads the launch name itself)
        project_id: Project ID (auto-injected)

    Returns:
        Pipeline results with the corrected delays
    """
    if mux_ids is None:
        raise ValueError("mux_ids is required; select MUX targets before running this flow")
    if exclude_qids is None:
        exclude_qids = []

    targets = MuxTargets(mux_ids=mux_ids, exclude_qids=exclude_qids)

    correct_capture_delay = TaskCall(
        name="CorrectCaptureDelay",
        run={
            # Fixed readout tone in GHz, away from the resonators. Leave unset to
            # use 0.25 GHz above the connected readout box's default resonator
            # spectroscopy range (11.0 GHz for the high band, 7.0 GHz for the low
            # band), or set it to a frequency inside the readout band.
            # "readout_frequency": 11.0,
            # QuEL-1: coarse sweep in 128 ns units with capture_delay_word fixed at 0.
            "delay_range": sweep.range(0, 19, 1),
            # QuEL-1: word sweep in 8 ns units at the chosen coarse delay (32 ns steps).
            "capture_delay_word_range": sweep.range(0, 16, 4),
            # QuEL-3: sweep in ns; every value must be a multiple of 0.8 ns.
            "capture_delay_ns_range": sweep.arange(0, 2432, 128),
            "shots": 1024,
        },
    )
    steps = [
        ConfigureAll(),
        BringUp(
            execution_mode=execution_mode,
            tasks=[correct_capture_delay],
        ),
    ]

    context = resolve_calib_context(username, chip_id, project_id=project_id)
    session = CalibrationSession.from_context(context)
    return session.run(
        targets=targets,
        steps=steps,
        default_run_parameters={
            "readout_duration": 1024,
        },
        tags=tags,
    )
