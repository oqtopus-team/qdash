"""Two-qubit calibration with auto-generated schedule from candidate qubits.

This template takes a list of candidate qubit IDs and automatically generates
an optimal CR schedule using CRScheduler, then executes 2-qubit calibration.

The CR direction is determined by the checkerboard pattern:
- Forward (inverse=False, default): Control qubit has lower design frequency
  (even parity position → low freq ~8000 MHz)
- Reverse (inverse=True): Control qubit has higher design frequency
  (odd parity position → high freq ~9000 MHz)

Use this when you have already completed 1Q calibration and want to run 2Q
calibration on specific qubits without going through the full pipeline.

Example:
    # Forward direction (default)
    two_qubit(
        username="alice",
        chip_id="64Qv3",
        qids=["0", "1", "4", "5", "8", "9"],
    )

    # Reverse direction
    two_qubit(
        username="alice",
        chip_id="64Qv3",
        qids=["0", "1", "4", "5", "8", "9"],
        inverse=True,
    )
"""

from typing import Any

from qdash.calibration import (
    ExecutionStep,
    GenerateCRSchedule,
    QubitTargets,
    TaskCall,
    TwoQubit,
)
from qdash.workflow import CalibrationSession, calibration_flow, resolve_calib_context

STANDARD_INTERVAL = 384 * 1024
LONG_INTERVAL = 512 * 1024

TWO_QUBIT_TASKS: list[TaskCall] = [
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


@calibration_flow(session_name="2Q Calibration from Qubits")
def two_qubit(
    username: str,
    chip_id: str,
    qids: list[str] | None = None,
    tasks: list[TaskCall] | None = None,
    inverse: bool = False,
    max_parallel_ops: int = 10,
    tags: list[str] | None = None,
    flow_name: str | None = None,
    project_id: str | None = None,
) -> Any:
    """Two-qubit calibration with auto-generated schedule.

    Takes candidate qubit IDs and generates an optimal CR schedule based on:
    - MUX conflicts (pairs sharing MUX cannot run in parallel)
    - Frequency constraints (CR direction based on checkerboard pattern)
    - Hardware topology (valid coupling pairs from chip design)

    Args:
        username: User name (from UI)
        chip_id: Chip ID (from UI)
        qids: List of candidate qubit IDs (e.g., ["0", "1", "4", "5"]).
            These should be qubits that have passed 1Q calibration.
        tasks: 2Q tasks to run. If None, runs full 2Q calibration tasks:
            - CheckCrossResonance
            - CreateZX90
            - CheckZX90
            - CheckBellState
            - CheckBellStateTomography
            - Check2QGateCoherenceLimit
            - ZX90InterleavedRandomizedBenchmarking
        inverse: CR direction control based on checkerboard pattern.
            False (default): Forward direction - control qubit is at even parity
            position (lower design frequency).
            True: Reverse direction - control qubit is at odd parity position
            (higher design frequency).
        max_parallel_ops: Maximum number of CR operations to run in parallel.
            Limited by hardware constraints. Default: 10.
        flow_name: Saved flow name QDash injects at launch; keep it in the signature
            and do not pass it on (session.run reads the launch name itself)
        project_id: Project ID (auto-injected)

    Returns:
        Pipeline results with typed step outputs

    Example:
        # Run full 2Q calibration (forward direction, default)
        two_qubit(
            username="alice",
            chip_id="64Qv3",
            qids=["0", "1", "4", "5", "8", "9"],
        )

        # Run full 2Q calibration (reverse direction)
        two_qubit(
            username="alice",
            chip_id="64Qv3",
            qids=["0", "1", "4", "5", "8", "9"],
            inverse=True,
        )

        # Run only specific 2Q tasks
        two_qubit(
            username="alice",
            chip_id="64Qv3",
            qids=["0", "1", "4", "5"],
            tasks=[TaskCall(name="CheckCrossResonance"), TaskCall(name="CreateZX90"), TaskCall(name="CheckZX90")],
        )

        # Limit parallel operations
        two_qubit(
            username="alice",
            chip_id="64Qv3",
            qids=["0", "1", "4", "5", "8", "9", "12", "13"],
            max_parallel_ops=5,
        )
    """
    # =========================================================================
    # Validation
    # =========================================================================

    if qids is None or len(qids) == 0:
        raise ValueError("qids cannot be empty")

    if len(qids) < 2:
        raise ValueError("Need at least 2 candidate qubits for 2Q calibration")

    # =========================================================================
    # Define Targets
    # =========================================================================

    targets = QubitTargets(qids=qids)

    # =========================================================================
    # Define Pipeline Steps
    # =========================================================================

    # GenerateCRSchedule picks and groups the pairs at run time. To calibrate
    # selected directed pairs, use the 2Q Automatic Pairs template; to write
    # the rounds yourself, use the 2Q Manual Rounds template.
    steps: list[ExecutionStep] = [
        # Generate CR schedule from candidate qubits with explicit direction
        GenerateCRSchedule(
            max_parallel_ops=max_parallel_ops,
            inverse=inverse,
        ),
    ]

    if tasks is not None:
        # A custom task list runs under the default "two_qubit" step_id.
        steps.append(TwoQubit(tasks=tasks))
    else:
        # Full 2Q calibration
        steps.append(TwoQubit(step_id="two_qubit_calibration", tasks=TWO_QUBIT_TASKS))

    # =========================================================================
    # Execute Pipeline
    # =========================================================================

    context = resolve_calib_context(username, chip_id, project_id=project_id)
    session = CalibrationSession.from_context(context)
    return session.run(
        targets=targets,
        steps=steps,
        default_run_parameters={
            "readout_duration": 1024,
            "interval": 256 * 1024,
        },
        tags=tags,
    )
