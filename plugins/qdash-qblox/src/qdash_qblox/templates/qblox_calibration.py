"""Qblox calibration flow template.

Runs a fixed-frequency transmon bring-up on the ``qblox`` backend, which builds each task's
native Qblox Scheduler schedule and runs it through the ``HardwareAgent`` of the deployment's
native ``hardware_config.json`` and ``quantum_device.json``. Results are stored in QDash; the
native quantum device changes only when the deployment sets ``quantum_device_export``, and
then only with accepted results.

Default task order (each task reads the frequencies the ones before it stored):
    - CheckResonatorSpectroscopy: finds the readout resonator frequency
    - CheckQubitSpectroscopy: finds the qubit frequency with a weak saturation drive
    - CheckRabi: amp180 of the X gate that makes a pi rotation
    - CheckT1: energy relaxation time
    - CheckRamsey: T2* and the fringe frequency

In ``dummy`` mode every result is replayed data, marked ``[REPLAY]`` with a ``replay_data``
warning, and a changed sweep is refused rather than replayed. Only with the backend option
``dummy_cluster: true`` does each schedule first run on a dummy Cluster; with
``dummy_cluster: false`` (the bundled Compose demo's default) no schedule runs, the bundled
replay data are served directly, and each result records ``schedule_executed: false``. Targets run one at a time (``execution_mode="sequential"``): the backend runs one
schedule at a time under its instrument lock. ``mux_ids`` selects MUXes, otherwise ``qids``
selects qubits; with neither, the flow calibrates ``QIDS``.

The backend maps a numeric qubit ID ``"N"`` to device element ``qN`` unless the deployment's
``qubit_map`` option names another.

Example:
    qblox_calibration(username="alice", chip_id="QBLOX-2Q")

    # Measure T1 again on qubit 1 only
    qblox_calibration(
        username="alice",
        chip_id="QBLOX-2Q",
        qids=["1"],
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

# Tasks the template runs when none are given, in bring-up order.
QBLOX_CALIBRATION_TASKS: list[TaskCall] = [
    TaskCall(name="CheckResonatorSpectroscopy"),
    TaskCall(name="CheckQubitSpectroscopy"),
    TaskCall(name="CheckRabi"),
    TaskCall(name="CheckT1"),
    TaskCall(name="CheckRamsey"),
]

# Qubits the template calibrates when neither mux_ids nor qids is given; the example
# quantum devices define q0 and q1. Keep it a literal list so the execution dialog can show
# these default targets.
QIDS: list[str] = ["0", "1"]


@calibration_flow(session_name="Qblox Calibration")
def qblox_calibration(
    username: str,
    chip_id: str = "QBLOX-2Q",
    mux_ids: list[int] | None = None,
    exclude_qids: list[str] | None = None,
    qids: list[str] | None = None,
    execution_mode: OneQubitExecutionMode = "sequential",
    tasks: list[TaskCall] | None = None,
    backend_name: str | None = "qblox",
    tags: list[str] | None = None,
    flow_name: str | None = None,
    project_id: str | None = None,
) -> Any:
    """Calibration flow on the Qblox backend.

    Args:
        username: User name (from UI)
        chip_id: Chip ID (default: "QBLOX-2Q")
        mux_ids: MUX IDs to calibrate; takes precedence over qids
        exclude_qids: Qubit IDs to leave out of the selected MUXes
        qids: Qubit IDs to calibrate. Default: QIDS when mux_ids is not given either.
        execution_mode: How the one-qubit targets run (default: "sequential", which matches
            the backend's one-schedule-at-a-time instrument lock)
        tasks: Task calls to run, e.g. [TaskCall(name="CheckT1")]; flow runs pass
            [{"name": "CheckT1"}]. Default: QBLOX_CALIBRATION_TASKS.
        backend_name: Backend to use (default: "qblox")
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
        tasks = list(QBLOX_CALIBRATION_TASKS)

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
