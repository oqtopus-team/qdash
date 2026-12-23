"""Two-qubit calibration on selected directed pairs, grouped automatically.

This template calibrates exactly the directed (control, target) pairs given in
``coupling_pairs``. At run time the CR scheduler groups them into parallel
groups that share no qubit, no MUX and no module the chip wiring shares between
MUXes; it never adds, drops or reverses a pair. Pairs that are not couplings of
the chip in the written direction stop the run before any pair is calibrated.

The execution dialog offers a coupling pair selection for this template. The
selected pairs replace ``coupling_pairs`` for that run and are grouped the same
way.

To run your own groups in a fixed order instead, use the 2Q Manual Rounds
template.

Example:
    two_qubit_pairs(
        username="alice",
        chip_id="64Qv3",
        coupling_pairs=[("0", "1"), ("1", "0"), ("4", "5")],
    )
"""

from typing import Any

from qdash.calibration import CouplingTargets, TaskCall, TwoQubit
from qdash.workflow import CalibrationSession, calibration_flow, resolve_calib_context

STANDARD_INTERVAL = 384 * 1024
LONG_INTERVAL = 512 * 1024

TWO_QUBIT_PAIRS_TASKS: list[TaskCall] = [
    TaskCall(
        name="CheckCrossResonance",
        run={
            "adiabatic_safe_factor": 0.80,
            "max_amplitude": 1.0,
            "max_time_range": 8192,
            "interval": STANDARD_INTERVAL,
        },
    ),
    TaskCall(
        name="CreateZX90",
        input={"cr_adiabatic_safe_factor": 0.85},
        run={"interval": STANDARD_INTERVAL},
    ),
    TaskCall(name="CheckZX90", run={"interval": STANDARD_INTERVAL}),
    TaskCall(name="CheckBellState", run={"interval": STANDARD_INTERVAL}),
    TaskCall(name="CheckBellStateTomography", run={"interval": LONG_INTERVAL}),
    TaskCall(name="Check2QGateCoherenceLimit"),
    TaskCall(
        name="ZX90InterleavedRandomizedBenchmarking",
        run={"n_trials": 30, "shots": 1024, "interval": LONG_INTERVAL},
    ),
    # Beta paired-IRB task; planned to be merged into v1 after evaluation:
    # TaskCall(
    #     name="ZX90InterleavedRandomizedBenchmarkingV2",
    #     run={
    #         "n_cliffords_range": (0, 2, 4, 8, 16, 32, 64, 128, 256),
    #         "n_trials": 30,
    #         "shots": 1024,
    #         "interval": LONG_INTERVAL,
    #     },
    # ),
]


@calibration_flow(session_name="2Q Automatic Pairs")
def two_qubit_pairs(
    username: str,
    chip_id: str,
    coupling_pairs: list[tuple[str, str]] | None = None,
    tasks: list[TaskCall] | None = None,
    max_parallel_ops: int = 10,
    tags: list[str] | None = None,
    flow_name: str | None = None,
    project_id: str | None = None,
) -> Any:
    """Two-qubit calibration on selected directed pairs, grouped automatically.

    Args:
        username: User name (from UI)
        chip_id: Chip ID (from UI)
        coupling_pairs: Directed (control, target) pairs to calibrate, e.g.
            [("0", "1"), ("1", "0")]. Each pair runs in the written direction.
            The execution dialog fills this from its coupling pair selection.
        tasks: 2Q tasks to run. If None, runs full 2Q calibration tasks:
            - CheckCrossResonance
            - CreateZX90
            - CheckZX90
            - CheckBellState
            - CheckBellStateTomography
            - Check2QGateCoherenceLimit
            - ZX90InterleavedRandomizedBenchmarking
        max_parallel_ops: Maximum number of pairs in one parallel group.
            Default: 10.
        flow_name: Saved flow name QDash injects at launch; keep it in the signature
            and do not pass it on (session.run reads the launch name itself)
        project_id: Project ID (auto-injected)

    Returns:
        Pipeline results with typed step outputs
    """
    # =========================================================================
    # Validation
    # =========================================================================

    if coupling_pairs is None or len(coupling_pairs) == 0:
        raise ValueError("Specify coupling_pairs: the directed (control, target) pairs to run")
    for pair in coupling_pairs:
        if len(pair) != 2 or pair[0] == pair[1]:
            raise ValueError(f"Invalid pair {pair}: must be a (control, target) tuple")
    if len({tuple(pair) for pair in coupling_pairs}) != len(coupling_pairs):
        raise ValueError("coupling_pairs must not contain duplicates")

    # =========================================================================
    # Define Targets
    # =========================================================================

    targets = CouplingTargets(pairs=coupling_pairs)

    # =========================================================================
    # Define Pipeline Steps
    # =========================================================================

    # The step groups exactly the target pairs at run time. A custom task list
    # gets its own step_id so its results stay apart from the full calibration's.
    # Keep explicit branches: the execution preview cannot read conditional expressions.
    if tasks is None:
        step = TwoQubit(
            step_id="two_qubit_calibration",
            tasks=TWO_QUBIT_PAIRS_TASKS,
            max_parallel_ops=max_parallel_ops,
        )
    else:
        step = TwoQubit(
            step_id="two_qubit_pairs",
            tasks=tasks,
            max_parallel_ops=max_parallel_ops,
        )

    # =========================================================================
    # Execute Pipeline
    # =========================================================================

    context = resolve_calib_context(username, chip_id, project_id=project_id)
    session = CalibrationSession.from_context(context)
    return session.run(
        targets=targets,
        steps=[step],
        default_run_parameters={
            "readout_duration": 1024,
            "interval": 256 * 1024,
        },
        tags=tags,
    )
