"""Execution modes of one-qubit calibration steps.

An execution mode decides where and when the targets of a one-qubit step run.
Every target still runs the step's full task list in order; the mode never
splits that list into per-task barriers.

``sequential``
    One MUX at a time, and one qubit at a time within a MUX.

``parallel_by_mux``
    MUX groups that the scheduler allows to share a stage run in parallel; the
    qubits of one MUX run one after another. Each MUX advances independently:
    as soon as one of its qubits finishes, its next qubit may start.

``parallel_by_round``
    The scheduler selects rounds. A round is a set of qubits from different
    MUXes; each qubit of the round runs its full configured task list, and the
    next round starts only after every qubit of the current round has finished.
    A round is not a per-task barrier and does not synchronize pulse timing.

``simultaneous_spectroscopy``
    Experimental. Each supported spectroscopy call runs once over a batch of
    qubits, so every call is a barrier for its batch.

``parallel_batch``
    Every call must be a task with a ``batch_runner``; the step is rejected before
    any hardware work otherwise. MUXes are packed into chunks, each chunk runs
    in one worker process, and each call runs once over the chunk: a MUX-level
    call over the chunk's MUX representatives, a qubit-level call over the
    still-active qubits of every MUX in the chunk. Within a stage, channels of the form
    ``<box ID>:<port>`` conflict only on a shared port, so MUXes that share a
    box on different ports run in the same stage; MUXes that share a box always
    share a chunk, so no box is driven by two processes. Other channels (such as
    ``Q73A-1``) keep module-level stages as in ``parallel_by_mux``.

Example with MUX0 = {Q0, Q1} and MUX1 = {Q4, Q5} in the same stage. The order
below is illustrative; the actual grouping and order come from the scheduler::

    parallel_by_mux    MUX0: Q0 -> Q1        Q1 may start when Q0 finishes,
                       MUX1: Q4 -> Q5        while Q4 is still running.
    parallel_by_round  round 1: Q0, Q4       Q1 and Q5 start only after both
                       round 2: Q1, Q5       Q0 and Q4 have finished.

``sequential``, ``parallel_by_mux`` and ``parallel_by_round`` keep the hardware
stage constraints of the scheduler (for example, box stages still run one after
another); ``simultaneous_spectroscopy`` keeps its own batch schedule, and
``parallel_batch`` its port-level stages and box-atomic chunks.

``manual``
    The step's ``rounds`` list the rounds explicitly, e.g.
    ``rounds=[["0", "8"], ["1", "9"]]``. Rounds run in the written order, the
    qubits of a round run in parallel, and the next round starts after every
    qubit of the round has finished, as in ``parallel_by_round``. The rounds are
    never regrouped, reordered or split; :mod:`qdash.common.manual_rounds` checks
    them before any qubit runs. Only calibration steps accept ``manual``
    (:data:`OneQubitStepExecutionMode`); flow templates and ``BringUp`` take the
    scheduled modes of :data:`OneQubitExecutionMode`.

``auto``
    Leave the order to the scheduler. Workflow Core V2 runs the targets as soon as their
    data and hardware allow; the V1 step runtime runs ``OneQubit`` as ``parallel_by_round``
    and ``BringUp`` as ``parallel_by_mux`` (:func:`scheduled_one_qubit_mode`). A step that
    lists ``rounds`` with ``auto``, or without a mode, runs them as ``manual``.
"""

from __future__ import annotations

from typing import Final, Literal

OneQubitExecutionMode = Literal[
    "parallel_by_round",
    "parallel_by_mux",
    "simultaneous_spectroscopy",
    "sequential",
    "parallel_batch",
]

ONE_QUBIT_EXECUTION_MODES: tuple[OneQubitExecutionMode, ...] = (
    "parallel_by_round",
    "parallel_by_mux",
    "simultaneous_spectroscopy",
    "sequential",
    "parallel_batch",
)


AUTO_EXECUTION_MODE: Final = "auto"
"""The mode that leaves a step's order to the scheduler."""

BringUpExecutionMode = Literal[
    "parallel_by_round",
    "parallel_by_mux",
    "simultaneous_spectroscopy",
    "sequential",
    "parallel_batch",
    "auto",
]
"""Modes of the ``BringUp`` step: the scheduled modes and ``auto``."""

BRING_UP_EXECUTION_MODES: tuple[BringUpExecutionMode, ...] = (
    *ONE_QUBIT_EXECUTION_MODES,
    "auto",
)

OneQubitStepExecutionMode = Literal[
    "parallel_by_round",
    "parallel_by_mux",
    "simultaneous_spectroscopy",
    "sequential",
    "parallel_batch",
    "manual",
    "auto",
]
"""Modes of the ``OneQubit`` step."""

ONE_QUBIT_STEP_EXECUTION_MODES: tuple[OneQubitStepExecutionMode, ...] = (
    *ONE_QUBIT_EXECUTION_MODES,
    "manual",
    "auto",
)


def scheduled_one_qubit_mode(mode: str, *, default: OneQubitExecutionMode) -> str:
    """The mode the V1 step runtime runs ``mode`` in: ``auto`` is the step's ``default``."""
    return default if mode == AUTO_EXECUTION_MODE else mode


def validate_one_qubit_execution_mode(value: object) -> OneQubitExecutionMode:
    """Return ``value`` as an execution mode, or raise ``ValueError`` for any other value.

    Python entry points (step classes, strategy lookup) call this because a
    ``Literal`` annotation is not checked at run time. Calibration specs and flow
    parameters are validated by Pydantic against :data:`OneQubitExecutionMode`.
    """
    if isinstance(value, str) and value in ONE_QUBIT_EXECUTION_MODES:
        return value
    valid = ", ".join(ONE_QUBIT_EXECUTION_MODES)
    raise ValueError(f"Unknown execution_mode {value!r}. Valid execution modes: {valid}")


def validate_one_qubit_step_execution_mode(value: object) -> OneQubitStepExecutionMode:
    """Like :func:`validate_one_qubit_execution_mode`, also accepting ``manual``."""
    if isinstance(value, str) and value in ONE_QUBIT_STEP_EXECUTION_MODES:
        return value
    valid = ", ".join(ONE_QUBIT_STEP_EXECUTION_MODES)
    raise ValueError(f"Unknown execution_mode {value!r}. Valid execution modes: {valid}")


def validate_max_parallel_workers(execution_mode: str, value: object, *, step: str) -> int | None:
    """Return ``value`` as the worker cap of a ``parallel_batch`` step, or None when unset.

    Only ``parallel_batch`` reads the cap, so another mode rejects it instead of
    ignoring it.

    Raises:
        ValueError: If ``value`` is set but is not an ``int`` of at least 1 (a
            ``bool`` is rejected), or is set for another execution mode.
    """
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        msg = f"{step}: max_parallel_workers must be an integer of at least 1, got {value!r}"
        raise ValueError(msg)
    if execution_mode != "parallel_batch":
        msg = (
            f"{step}: max_parallel_workers applies only to execution_mode 'parallel_batch', "
            f"not {execution_mode!r}"
        )
        raise ValueError(msg)
    return value
