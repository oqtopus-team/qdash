"""Zurich Instruments LabOne Q calibration flow template.

Runs a one-qubit tune-up on the ``laboneq`` backend, which builds each task's native LabOne Q
experiment with laboneq-applications from the deployment's device setup descriptor and
serialized QPU. Whether it measures on hardware or runs in emulation is set by the backend's
``mode`` option, never by the flow; results from emulation carry an ``emulated_data`` warning.
Measuring never changes the instruments or the QPU: accepted parameters are exported only when
the backend has an ``export_dir``.

Default task order (each task reads the values the ones before it stored):
    - CheckResonatorSpectroscopy: finds the readout resonator frequency
    - CheckQubitSpectroscopy: finds the qubit frequency
    - CheckRabi: drive amplitudes of the ge pi and pi/2 rotations
    - CheckT1: energy relaxation time
    - CheckRamsey: T2* and the qubit frequency, refined with a virtual detuning

``mux_ids`` selects MUXes, which the flow resolves to their qubits from the chip, otherwise
``qids`` selects qubits. With neither, the flow calibrates ``QIDS``, qubits 0 and 1: the two
quantum elements of the example QPU. A MUX of a chip without a topology covers four qubits, more
than that QPU defines, so the default names the qubits instead. A hardware deployment edits
``QIDS`` or passes ``mux_ids`` for its own chip. Qubits run one at a time by default
(``execution_mode="sequential"``): the backend runs one experiment at a time under its setup
lock, so parallel modes only queue behind it.

The backend maps a numeric qubit ID ``"N"`` to quantum element ``qN`` unless the deployment's
``qubit_map`` option names another.

Example:
    laboneq_calibration(username="alice", chip_id="LABONEQ-2Q")

    # Check qubits 0 and 1 only, measuring T1 again
    laboneq_calibration(
        username="alice",
        chip_id="LABONEQ-2Q",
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
# readout_frequency, qubit_frequency, and amplitudes the earlier ones stored.
LABONEQ_CALIBRATION_TASKS: list[TaskCall] = [
    TaskCall(name="CheckResonatorSpectroscopy"),
    TaskCall(name="CheckQubitSpectroscopy"),
    TaskCall(name="CheckRabi"),
    TaskCall(name="CheckT1"),
    TaskCall(name="CheckRamsey"),
]

# Qubits the template calibrates when neither mux_ids nor qids is given: the two quantum
# elements (q0, q1) of the example QPU. Edit this list for another QPU, or pass mux_ids. Keep it
# a literal list so the execution dialog can show these default targets.
QIDS: list[str] = ["0", "1"]


@calibration_flow(session_name="LabOne Q Calibration")
def laboneq_calibration(
    username: str,
    chip_id: str = "LABONEQ-2Q",
    mux_ids: list[int] | None = None,
    exclude_qids: list[str] | None = None,
    qids: list[str] | None = None,
    execution_mode: OneQubitExecutionMode = "sequential",
    tasks: list[TaskCall] | None = None,
    backend_name: str | None = "laboneq",
    tags: list[str] | None = None,
    flow_name: str | None = None,
    project_id: str | None = None,
) -> Any:
    """Calibration flow on the LabOne Q backend.

    Args:
        username: User name (from UI)
        chip_id: Chip ID (default: "LABONEQ-2Q")
        mux_ids: MUX IDs to calibrate
        exclude_qids: Qubit IDs to leave out of the selected MUXes
        qids: Qubit IDs to calibrate when mux_ids is not set. Default: QIDS (qubits 0 and 1,
            the example QPU) when mux_ids is not given either.
        execution_mode: How the one-qubit targets run (default: "sequential", one qubit at a
            time, which matches the one-experiment-at-a-time setup lock):
            - "sequential": one qubit at a time
            - "parallel_by_mux" and "parallel_by_round": the workflow scheduler runs
              each qubit as soon as its data and the hardware it needs are free
              (their experiments queue on the lock)
        tasks: Task calls to run, e.g. [TaskCall(name="CheckT1")]; flow runs pass
            [{"name": "CheckT1"}]. Default: LABONEQ_CALIBRATION_TASKS.
        backend_name: Backend to use (default: "laboneq")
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
        tasks = list(LABONEQ_CALIBRATION_TASKS)

    targets: CalibrationTargets
    if mux_ids is not None:
        targets = MuxTargets(mux_ids=mux_ids, exclude_qids=exclude_qids)
    elif qids is not None:
        targets = QubitTargets(qids=qids)
    else:
        targets = QubitTargets(qids=QIDS)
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
