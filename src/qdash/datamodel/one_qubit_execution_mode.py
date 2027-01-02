"""Execution modes of one-qubit calibration steps.

An execution mode decides where and when the targets of a one-qubit step run.
Every target still runs the step's full task list in order.

One scheduler runs the modes below, and each picks the policy that orders its work
(:mod:`qdash.common.scheduling_policies`); a step's ``scheduling_policy`` replaces it.

``auto``
    A qubit runs as soon as its data and the hardware it needs are free
    (``wavefront``). A step that lists ``rounds`` with ``auto``, or without a mode, runs
    them as ``manual``.

``parallel_by_mux``
    MUXes run in parallel; with fewer workers than MUXes, the ones already started are
    finished before new ones start (``mux_first``).

``parallel_by_round``
    One qubit of every MUX at a time: the first qubits of the MUXes run their calls, each
    call once all of them finished the one before, then the second ones (``round``). A step with a MUX-level or MUX-batched call, which
    measures the whole MUX at once, runs call after call across every MUX instead.

``sequential``
    One qubit at a time, in the order of the targets (``serial``).

In these modes a MUX-level call runs once per MUX, on its representative, and its
result is distributed to the MUX's other selected qubits.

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
    share a chunk, so no box is driven by two processes. MUXes with other channels
    (such as ``Q73A-1``) share a stage only when they share no controller module.

Only the last two (``calibration_spec.HARDWARE_BATCH_MODES``) are barrier steps with a
schedule of their own; every other mode runs on the workflow scheduler, in one Execution
with the steps around it that use the same scheduling policy.

``manual``
    The step's ``rounds`` list the rounds explicitly, e.g.
    ``rounds=[["0", "8"], ["1", "9"]]``. Rounds run in the written order, the
    qubits of a round run in parallel, and the next round starts after every
    qubit of the round has finished. The rounds are
    never regrouped, reordered or split; :mod:`qdash.common.manual_rounds` checks
    them before any qubit runs. Only calibration steps accept ``manual``
    (:data:`OneQubitStepExecutionMode`); flow templates and ``BringUp`` take the
    scheduled modes of :data:`OneQubitExecutionMode`.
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
