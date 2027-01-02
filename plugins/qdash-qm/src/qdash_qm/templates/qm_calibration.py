"""Quantum Machines calibration flow template.

Runs a one-qubit check on the ``qm`` backend, which builds each task's native QUA program from
the deployment's QuAM state and runs it on a shared Quantum Machines cluster. The backend is
database-only: results are stored in QDash and never written back to the QuAM state.

Default task order (each task reads the frequencies the ones before it stored):
    - CheckResonatorSpectroscopy: finds the readout resonator frequency
    - CheckQubitSpectroscopy: finds the qubit frequency with a weak saturation drive
    - CheckRabi: amplitude scale of the x180 pulse that makes a pi rotation
    - CheckT1: energy relaxation time
    - CheckRamsey: T2* and the qubit frequency, refined with a two-sided Ramsey
    - CheckT2Echo: Hahn echo coherence time
    - ReadoutClassification: single-shot readout fidelity

The backend never writes back to QuAM, so CheckRabi's pi_scale is stored but the x180 pulse
the later tasks play is still the QuAM one.

Targets are MUXes, as in the emulator templates. The flow resolves each MUX to its qubits from
the chip and runs them one at a time by default (``execution_mode="sequential"``): the backend
runs one program at a time on the cluster under its cluster lock, so parallel modes only queue
behind it. ``mux_ids`` selects MUXes, otherwise ``qids`` selects qubits. With neither, the flow
calibrates ``MUX_IDS``, MUX 0.

The backend maps a numeric qubit ID ``"N"`` to QuAM qubit ``qN`` unless the deployment's
``qubit_map`` option names another.

Example:
    qm_calibration(username="alice", chip_id="QM-8Q")

    # Check qubits 0 and 1 only, measuring T1 again
    qm_calibration(
        username="alice",
        chip_id="QM-8Q",
        qids=["0", "1"],
        tasks=[TaskCall(name="CheckT1")],
    )
"""

from typing import Any

from qdash.calibration import (
    CalibrationTargets,
    MuxTargets,
    OneQubit,
    OneQubitExecutionMode,
    QubitTargets,
    TaskCall,
)

from qdash.workflow import CalibrationSession, calibration_flow, resolve_calib_context

# Tasks the template runs when none are given, in bring-up order; later tasks read the
# readout_frequency and qubit_frequency the earlier ones stored.
QM_CALIBRATION_TASKS: list[TaskCall] = [
    TaskCall(name="CheckResonatorSpectroscopy"),
    TaskCall(name="CheckQubitSpectroscopy"),
    TaskCall(name="CheckRabi"),
    TaskCall(name="CheckT1"),
    TaskCall(name="CheckRamsey"),
    TaskCall(name="CheckT2Echo"),
    TaskCall(name="ReadoutClassification"),
]

# MUXes the template calibrates when neither mux_ids nor qids is given. Edit this list to
# choose others, for example [0, 1]. Keep it a literal list so the execution dialog can show
# these default targets.
MUX_IDS: list[int] = [0]


@calibration_flow(session_name="Quantum Machines Calibration")
def qm_calibration(
    username: str,
    chip_id: str = "QM-8Q",
    mux_ids: list[int] | None = None,
    exclude_qids: list[str] | None = None,
    qids: list[str] | None = None,
    execution_mode: OneQubitExecutionMode = "sequential",
    tasks: list[TaskCall] | None = None,
    backend_name: str | None = "qm",
    tags: list[str] | None = None,
    flow_name: str | None = None,
    project_id: str | None = None,
) -> Any:
    """Calibration flow on the Quantum Machines backend.

    Args:
        username: User name (from UI)
        chip_id: Chip ID (default: "QM-8Q")
        mux_ids: MUX IDs to calibrate. Default: MUX_IDS (MUX 0) when qids is not given either.
        exclude_qids: Qubit IDs to leave out of the selected MUXes
        qids: Qubit IDs to calibrate when mux_ids is not set
        execution_mode: How the one-qubit targets run (default: "sequential", one qubit at a
            time, which matches the one-program-at-a-time cluster lock):
            - "sequential": one qubit at a time
            - "parallel_by_mux" and "parallel_by_round": the workflow scheduler runs
              each qubit as soon as its data and the hardware it needs are free
              (their programs queue on the lock)
        tasks: Task calls to run, e.g. [TaskCall(name="CheckT1")]; flow runs pass
            [{"name": "CheckT1"}]. Default: QM_CALIBRATION_TASKS.
        backend_name: Backend to use (default: "qm")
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
        tasks = list(QM_CALIBRATION_TASKS)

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
            execution_mode=execution_mode,
        ),
    ]

    context = resolve_calib_context(username, chip_id, project_id=project_id, backend=backend_name)
    session = CalibrationSession.from_context(context)
    return session.run(targets=targets, steps=steps, tags=tags)
