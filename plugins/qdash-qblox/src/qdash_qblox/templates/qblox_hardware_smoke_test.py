"""Qblox hardware smoke-test flow template.

The first run on a newly configured Qblox Cluster, after the configuration passes the
preflight (see the plugin README). It runs three short tasks on one qubit, so a wiring,
clock, attenuation, or acquisition problem shows up before a full calibration:

    - CheckResonatorSpectroscopy: the readout chain sees the resonator
    - CheckQubitSpectroscopy: the drive chain reaches the qubit
    - CheckRabi: the X gate rotates the qubit

Every result records whether it was acquired live or replayed: on a backend in ``hardware``
mode the results are live, and in ``dummy`` mode they are replayed and marked so. A dummy run
executes its schedules on a dummy Cluster only when the backend sets ``dummy_cluster: true``;
with ``dummy_cluster: false`` it serves the replay data without running a schedule. Nothing is
written to the native quantum device unless the deployment set ``quantum_device_export``.

Example:
    qblox_hardware_smoke_test(username="alice", chip_id="QBLOX-2Q", qids=["0"])
"""

from typing import Any

from qdash.calibration import OneQubit, QubitTargets, TaskCall

from qdash.workflow import CalibrationSession, calibration_flow, resolve_calib_context

SMOKE_TEST_TASKS: list[TaskCall] = [
    TaskCall(name="CheckResonatorSpectroscopy"),
    TaskCall(name="CheckQubitSpectroscopy"),
    TaskCall(name="CheckRabi"),
]

# The qubit the smoke test runs on when no qids are given. Keep it a literal list so the
# execution dialog can show it.
QIDS: list[str] = ["0"]


@calibration_flow(session_name="Qblox Hardware Smoke Test")
def qblox_hardware_smoke_test(
    username: str,
    chip_id: str = "QBLOX-2Q",
    qids: list[str] | None = None,
    backend_name: str | None = "qblox",
    tags: list[str] | None = None,
    flow_name: str | None = None,
    project_id: str | None = None,
) -> Any:
    """Smoke test of a Qblox deployment: resonator, qubit, and Rabi on one qubit.

    Args:
        username: User name (from UI)
        chip_id: Chip ID (default: "QBLOX-2Q")
        qids: Qubit IDs to test. Default: QIDS (qubit 0).
        backend_name: Backend to use (default: "qblox")
        tags: Flow tags
        flow_name: Saved flow name QDash injects at launch; keep it in the signature
        project_id: Project ID (auto-injected)

    Returns:
        Pipeline results
    """
    targets = QubitTargets(qids=list(QIDS) if qids is None else qids)
    steps = [
        OneQubit(
            step_id="smoke_test",
            tasks=list(SMOKE_TEST_TASKS),
            execution_mode="sequential",
        ),
    ]
    context = resolve_calib_context(username, chip_id, project_id=project_id, backend=backend_name)
    session = CalibrationSession.from_context(context)
    return session.run(targets=targets, steps=steps, tags=[*(tags or []), "smoke-test"])
