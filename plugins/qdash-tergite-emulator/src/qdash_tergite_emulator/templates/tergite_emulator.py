"""Tergite emulator calibration flow template.

Runs a one-qubit bring-up on the ``tergite_emulator`` backend, which executes Tergite Tuner
calibration nodes in dummy measurement mode, so workflows, persistence and result handling can
be exercised without hardware. The backend is database-only: results are stored in QDash and
never written to a configuration tree.

Default task order:
    - CheckResonatorSpectroscopy: finds the readout resonator frequency
    - CheckQubitSpectroscopy: finds the qubit frequency
    - CheckRabi: Rabi amplitude sweep, outputs the pi-pulse amplitude
    - CheckRamsey: Ramsey fringes, refine the qubit frequency
    - CheckT1: energy relaxation time

Targets are MUXes, as in the Qubex emulator template. The flow resolves each MUX to its qubits
from the chip's wiring, and the workflow scheduler runs MUXes that share no hardware in
parallel, finishing the ones already started first when workers are short
(``scheduling_policy="mux_first"`` by default). ``mux_ids`` selects MUXes, otherwise ``qids`` selects qubits. With neither, the flow calibrates ``MUX_IDS``, MUX 0 to 3: all 16 qubits of a
16-qubit, 4-MUX chip.

The backend maps a numeric qubit ID to the Tergite qubit with the same number (``"6"`` is
``q06``) unless the deployment's ``qubit_map`` option names another.

Example:
    tergite_emulator_calibration(username="alice", chip_id="16Q")

    # Calibrate MUX 1 and 3 (qubits 4-7 and 12-15), skipping qubit 13
    tergite_emulator_calibration(
        username="alice",
        chip_id="16Q",
        mux_ids=[1, 3],
        exclude_qids=["13"],
    )

    # Rerun only the coherence checks of qubits 0 and 6 after an earlier bring-up
    tergite_emulator_calibration(
        username="alice",
        chip_id="16Q",
        qids=["0", "6"],
        tasks=[TaskCall(name="CheckRamsey"), TaskCall(name="CheckT1")],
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

# Tasks the template runs when none are given; each reads the parameters the one before it
# stored.
TERGITE_EMULATOR_CALIBRATION_TASKS: list[TaskCall] = [
    TaskCall(name="CheckResonatorSpectroscopy"),
    TaskCall(name="CheckQubitSpectroscopy"),
    TaskCall(name="CheckRabi"),
    TaskCall(name="CheckRamsey"),
    TaskCall(name="CheckT1"),
]

# MUXes the template calibrates when neither mux_ids nor qids is given: MUX 0 to 3, the whole
# 16-qubit chip. Edit this list to choose fewer MUXes, for example [1, 3]. Keep it a literal
# list so the execution dialog can show these default targets.
MUX_IDS: list[int] = [0, 1, 2, 3]


@calibration_flow(session_name="Tergite Emulator Calibration")
def tergite_emulator_calibration(
    username: str,
    chip_id: str = "16Q",
    mux_ids: list[int] | None = None,
    exclude_qids: list[str] | None = None,
    qids: list[str] | None = None,
    scheduling_policy: str = "mux_first",
    tasks: list[TaskCall] | None = None,
    backend_name: str | None = "tergite_emulator",
    tags: list[str] | None = None,
    flow_name: str | None = None,
    project_id: str | None = None,
) -> Any:
    """Calibration flow on the Tergite emulator backend, scheduled like a hardware run.

    Args:
        username: User name (from UI)
        chip_id: Chip ID (default: "16Q")
        mux_ids: MUX IDs to calibrate with MUX-based scheduling. Default: MUX_IDS (MUX 0 to
            3) when qids is not given either.
        exclude_qids: Qubit IDs to leave out of the selected MUXes
        qids: Qubit IDs to calibrate when mux_ids is not set
        scheduling_policy: Order of the ready work (default: "mux_first"):
            - "mux_first": MUXes run in parallel, and when workers are short the ones
              already started finish before new ones start
            - "wavefront": each qubit goes on as soon as its data and hardware are free
            - "round": every qubit finishes a task before any starts the next one
            - "serial": one task on one qubit at a time
        tasks: Task calls to run, e.g. [TaskCall(name="CheckRabi")]; flow runs pass
            [{"name": "CheckRabi"}]. Default: TERGITE_EMULATOR_CALIBRATION_TASKS.
        backend_name: Backend to use (default: "tergite_emulator")
        tags: Flow tags
        flow_name: Saved flow name QDash injects at launch; keep it in the signature
            and do not pass it on (session.run reads the launch name itself)
        project_id: Project ID (auto-injected)

    Returns:
        Pipeline results
    """
    if exclude_qids is None:
        exclude_qids = []
    if tasks is None:
        tasks = list(TERGITE_EMULATOR_CALIBRATION_TASKS)

    targets: CalibrationTargets
    if mux_ids is not None:
        targets = MuxTargets(mux_ids=mux_ids, exclude_qids=exclude_qids)
    elif qids is not None:
        targets = QubitTargets(qids=qids)
    else:
        targets = MuxTargets(mux_ids=MUX_IDS, exclude_qids=exclude_qids)
    steps = [
        OneQubit(
            step_id="calibration",
            tasks=tasks,
            scheduling_policy=scheduling_policy,
        ),
    ]

    context = resolve_calib_context(username, chip_id, project_id=project_id, backend=backend_name)
    session = CalibrationSession.from_context(context)
    return session.run(targets=targets, steps=steps, tags=tags)
