"""Qubex emulator calibration flow template.

Runs a short calibration on the ``qubex_emulator`` backend, a Qubex-compatible simulator, so
workflows, persistence and result handling can be exercised without hardware. Apart from the
first task the chain is the production qubex task code: the emulator backend routes the task
names below to the qubex implementations.

Default task order:
    - QubexEmulatorBringUp: seeds the simulator's qubit and readout parameters (emulator only)
    - CheckChevron: measures the chevron pattern around the seeded qubit frequency
    - CheckRabi: Rabi oscillation, outputs the rabi parameters and control amplitude
    - CreateHPIPulse / CreatePIPulse: pulse calibration
    - CheckT1 / CheckT2Echo / CheckRamsey: coherence checks

Targets are MUXes, as on hardware. The flow resolves each MUX to its qubits from the chip's
wiring, and the workflow scheduler the hardware templates use runs MUXes that share no hardware in
parallel, finishing the ones already started first when workers are short
(``scheduling_policy="mux_first"`` by default). Target arguments follow the hardware templates:
``mux_ids`` selects MUXes, otherwise ``qids`` selects qubits. With neither, the flow calibrates ``MUX_IDS``, MUX 0
to 3: all 16 qubits of the 4-MUX virtual device that the Create Chip dialog configures on a
Qubex emulator deployment.

Example:
    qubex_emulator_calibration(username="alice", chip_id="16Q", backend_name="qubex_emulator")

    # Calibrate MUX 1 and 3 (qubits 4-7 and 12-15), skipping qubit 13
    qubex_emulator_calibration(
        username="alice",
        chip_id="16Q",
        mux_ids=[1, 3],
        exclude_qids=["13"],
        backend_name="qubex_emulator",
    )

    # Run only the pulse checks after an earlier bring-up
    qubex_emulator_calibration(
        username="alice",
        chip_id="16Q",
        mux_ids=[0],
        backend_name="qubex_emulator",
        tasks=[TaskCall(name="CheckHPIPulse"), TaskCall(name="CheckPIPulse")],
    )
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

STANDARD_INTERVAL = 384 * 1024

# Tasks the template runs when none are given; every name is listed for the qubex_emulator backend in
# config/app/plugins.yaml and resolves its inputs from the tasks before it.
QUBEX_EMULATOR_CALIBRATION_TASKS: list[TaskCall] = [
    TaskCall(name="QubexEmulatorBringUp"),
    TaskCall(name="CheckChevron"),
    TaskCall(name="CheckRabi"),
    TaskCall(name="CreateHPIPulse"),
    TaskCall(name="CreatePIPulse"),
    TaskCall(
        name="CheckT1",
        run={"time_range": sweep.logspace(math.log10(100), math.log10(1_000_000), 41)},
    ),
    TaskCall(
        name="CheckT2Echo",
        run={"time_range": sweep.logspace(math.log10(100), math.log10(1_000_000), 41)},
    ),
    TaskCall(name="CheckRamsey", run={"interval": STANDARD_INTERVAL}),
]

# MUXes the template calibrates when neither mux_ids nor qids is given: MUX 0 to 3, the whole
# 16-qubit emulated device. Edit this list to choose fewer MUXes, for example [1, 3]. Keep it a
# literal list so the execution dialog can show these default targets.
MUX_IDS: list[int] = [0, 1, 2, 3]


@calibration_flow(session_name="Qubex Emulator Calibration")
def qubex_emulator_calibration(
    username: str,
    chip_id: str = "16Q",
    mux_ids: list[int] | None = None,
    exclude_qids: list[str] | None = None,
    qids: list[str] | None = None,
    scheduling_policy: str = "mux_first",
    tasks: list[TaskCall] | None = None,
    backend_name: str | None = None,
    tags: list[str] | None = None,
    flow_name: str | None = None,
    project_id: str | None = None,
) -> Any:
    """Calibration flow on the Qubex emulator backend, scheduled like a hardware run.

    Args:
        username: User name (from UI)
        chip_id: Chip ID (default: "16Q")
        mux_ids: MUX IDs to calibrate with MUX-based scheduling. Default: MUX_IDS (MUX 0 to
            3, the whole device) when qids is not given either.
        exclude_qids: Qubit IDs to leave out of the selected MUXes
        qids: Qubit IDs to calibrate when mux_ids is not set
        scheduling_policy: Order of the ready work (default: "mux_first"):
            - "mux_first": MUXes run in parallel, and when workers are short the ones
              already started finish before new ones start
            - "wavefront": each qubit goes on as soon as its data and hardware are free
            - "round": every qubit finishes a task before any starts the next one
            - "serial": one task on one qubit at a time
        tasks: Task calls to run, e.g. [TaskCall(name="CheckRabi")]; flow runs pass
            [{"name": "CheckRabi"}]. Default: QUBEX_EMULATOR_CALIBRATION_TASKS.
        backend_name: Backend to use ("qubex_emulator" for testing, "qubex" for production,
                      None for default from config/app/plugins.yaml)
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
        tasks = list(QUBEX_EMULATOR_CALIBRATION_TASKS)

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

    # The backend is part of the execution context; the default comes from
    # config/app/plugins.yaml.
    context = resolve_calib_context(username, chip_id, project_id=project_id, backend=backend_name)
    session = CalibrationSession.from_context(context)
    return session.run(targets=targets, steps=steps, tags=tags)
