"""Minimal Lab calibration flow template.

The ``qdash_minimal_lab`` manifest contributes this template to the Workflow Editor through
``templates.json``. It runs in the QDash worker, which installs the ``qdash.workflow`` and
``qdash.calibration`` packages it imports; the plugin itself never imports it.

Default task order (each task reads the values the ones before it stored):
    - CheckT1: energy relaxation time

``mux_ids`` selects MUXes, which the flow resolves to their qubits from the chip, otherwise
``qids`` selects qubits. With neither, the flow calibrates ``QIDS``. Qubits run one at a time by
default (``execution_mode="sequential"``), as the backend's lease lets one measurement drive
the controller at a time.

Example:
    minimal_lab_calibration(username="alice", chip_id="CHIP")
"""

from qdash.calibration import (
    CalibrationResult,
    CalibrationTargets,
    MuxTargets,
    OneQubit,
    OneQubitExecutionMode,
    QubitTargets,
    TaskCall,
)
from qdash.workflow import CalibrationSession, calibration_flow, resolve_calib_context

# Tasks the template runs when none are given, in bring-up order.
CALIBRATION_TASKS: list[TaskCall] = [
    TaskCall(name="CheckT1"),
]

# Qubits the template calibrates when neither mux_ids nor qids is given. Keep it a literal
# list so the execution dialog can show these default targets.
QIDS: list[str] = ["0", "1"]


@calibration_flow(session_name="Minimal Lab Calibration")
def minimal_lab_calibration(
    username: str,
    chip_id: str = "CHIP",
    mux_ids: list[int] | None = None,
    exclude_qids: list[str] | None = None,
    qids: list[str] | None = None,
    execution_mode: OneQubitExecutionMode = "sequential",
    tasks: list[TaskCall] | None = None,
    backend_name: str | None = "minimal_lab",
    tags: list[str] | None = None,
    flow_name: str | None = None,
    project_id: str | None = None,
) -> CalibrationResult:
    """Calibration flow on the ``minimal_lab`` backend.

    Args:
        username: User name (from UI)
        chip_id: Chip ID
        mux_ids: MUX IDs to calibrate
        exclude_qids: Qubit IDs to leave out of the selected MUXes
        qids: Qubit IDs to calibrate when mux_ids is not set. Default: QIDS when mux_ids is
            not given either.
        execution_mode: How the one-qubit targets run (default: "sequential")
        tasks: Task calls to run, e.g. [TaskCall(name="CheckT1")]; flow runs pass
            [{"name": "CheckT1"}]. Default: CALIBRATION_TASKS.
        backend_name: Backend to use (default: "minimal_lab")
        tags: Flow tags
        flow_name: Saved flow name QDash injects at launch; keep it in the signature
            and do not pass it on (session.run reads the launch name itself)
        project_id: Project ID (auto-injected)

    Returns:
        The completed calibration result.
    """
    targets: CalibrationTargets
    if mux_ids is not None:
        targets = MuxTargets(mux_ids=mux_ids, exclude_qids=exclude_qids or [])
    elif qids is not None:
        targets = QubitTargets(qids=qids)
    else:
        targets = QubitTargets(qids=QIDS)
    steps = [
        OneQubit(
            step_id="calibration",
            tasks=list(CALIBRATION_TASKS) if tasks is None else tasks,
            execution_mode=execution_mode,
        ),
    ]

    context = resolve_calib_context(username, chip_id, project_id=project_id, backend=backend_name)
    session = CalibrationSession.from_context(context)
    return session.run(targets=targets, steps=steps, tags=tags)
