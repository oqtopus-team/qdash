"""Two-qubit calibration in rounds of directed pairs that you write.

Edit ``ROUNDS`` and ``TARGET_PAIRS`` below, then save. Rounds run one after
another in the written order; the pairs of a round run in parallel and the
next round starts after every pair of the round has finished. QDash never
regroups, reorders, reverses or splits the rounds.

Before any pair runs, the execution preview and the run check that:

- every pair is a coupling of the chip in the written (control, target) direction;
- both qubits of every pair are among the targets;
- a pair appears in only one round;
- the pairs of a round share no qubit, no MUX, and no readout or control
  module that the chip wiring shares between MUXes.

The rounds name their own targets, so the execution dialog offers no target
override for this template. To let QDash group selected pairs instead, use the
2Q Automatic Pairs template.
"""

from typing import Any

from qdash.calibration import CouplingTargets, TaskCall, TwoQubit
from qdash.workflow import CalibrationSession, calibration_flow, resolve_calib_context

STANDARD_INTERVAL = 384 * 1024
LONG_INTERVAL = 512 * 1024

# Directed (control, target) pairs, one list per round, in run order.
ROUNDS: list[list[tuple[str, str]]] = [
    [("0", "1"), ("4", "5")],  # round 1: these pairs run in parallel
    [("8", "9")],  # round 2: starts after every pair of round 1 finished
]

# Every pair of ROUNDS, in round order. Keep both lists in sync when you edit them.
# The targets are the qubits of these pairs; the preview checks the rounds against them.
TARGET_PAIRS: list[tuple[str, str]] = [("0", "1"), ("4", "5"), ("8", "9")]

TWO_QUBIT_MANUAL_ROUNDS_TASKS: list[TaskCall] = [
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


@calibration_flow(session_name="2Q Manual Rounds")
def two_qubit_manual_rounds(
    username: str,
    chip_id: str,
    tasks: list[TaskCall] | None = None,
    tags: list[str] | None = None,
    flow_name: str | None = None,
    project_id: str | None = None,
) -> Any:
    """Two-qubit calibration in the rounds written in ``ROUNDS``.

    Args:
        username: User name (from UI)
        chip_id: Chip ID (from UI)
        tasks: 2Q tasks every pair runs, in order. If None, runs full 2Q
            calibration tasks:
            - CheckCrossResonance
            - CreateZX90
            - CheckZX90
            - CheckBellState
            - CheckBellStateTomography
            - Check2QGateCoherenceLimit
            - ZX90InterleavedRandomizedBenchmarking
        flow_name: Saved flow name QDash injects at launch; keep it in the signature
            and do not pass it on (session.run reads the launch name itself)
        project_id: Project ID (auto-injected)

    Returns:
        Pipeline results with typed step outputs
    """
    # =========================================================================
    # Validation
    # =========================================================================

    if [pair for round_ in ROUNDS for pair in round_] != TARGET_PAIRS:
        raise ValueError("TARGET_PAIRS must list every pair of ROUNDS, in round order")

    # =========================================================================
    # Define Targets and Pipeline Steps
    # =========================================================================

    targets = CouplingTargets(pairs=TARGET_PAIRS)

    # A custom task list gets its own step_id so its results stay apart from the
    # full calibration's. Keep explicit branches: the execution preview cannot read
    # conditional expressions.
    if tasks is None:
        step = TwoQubit(
            step_id="two_qubit_calibration",
            tasks=TWO_QUBIT_MANUAL_ROUNDS_TASKS,
            execution_mode="manual",
            rounds=ROUNDS,
        )
    else:
        step = TwoQubit(
            step_id="two_qubit_manual_rounds",
            tasks=tasks,
            execution_mode="manual",
            rounds=ROUNDS,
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
