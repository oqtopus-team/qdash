"""Execution modes of one-qubit calibration steps.

An execution mode says what decides how the targets of a one-qubit step run. It never orders
them on the scheduler: the step's ``scheduling_policy`` does
(:mod:`qdash.common.scheduling_policies`), and means the same in every mode that takes one.

``auto``
    The workflow scheduler runs the step, in one Execution with the steps around it that use the
    same scheduling policy. A MUX-level call runs once per MUX, on its representative, and its
    result is distributed to the MUX's other selected qubits. A step that lists ``rounds`` with
    ``auto``, or without a mode, runs them as ``manual``.

``manual``
    The step's ``rounds`` list the rounds explicitly, e.g.
    ``rounds=[["0", "8"], ["1", "9"]]``. Rounds run in the written order, the
    qubits of a round run in parallel, and the next round starts after every
    qubit of the round has finished. The rounds are
    never regrouped, reordered or split; :mod:`qdash.common.manual_rounds` checks
    them before any qubit runs. ``BringUp`` has no manual rounds.

The last two (``calibration_spec.HARDWARE_BATCH_MODES``) batch the hardware themselves. Such a
step is a barrier with a schedule of its own and takes no ``scheduling_policy``:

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
"""

from __future__ import annotations

from typing import Literal

HardwareBatchMode = Literal["simultaneous_spectroscopy", "parallel_batch"]
"""Modes that batch the hardware themselves, which the step runtime runs."""

_HARDWARE_BATCH_MODES: tuple[HardwareBatchMode, ...] = (
    "simultaneous_spectroscopy",
    "parallel_batch",
)

BringUpExecutionMode = Literal["auto", "parallel_batch", "simultaneous_spectroscopy"]
"""Modes of the ``BringUp`` step."""

OneQubitStepExecutionMode = Literal["auto", "manual", "parallel_batch", "simultaneous_spectroscopy"]
"""Modes of the ``OneQubit`` step."""

ONE_QUBIT_STEP_EXECUTION_MODES: tuple[OneQubitStepExecutionMode, ...] = (
    "auto",
    "manual",
    "parallel_batch",
    "simultaneous_spectroscopy",
)


def validate_hardware_batch_mode(value: object) -> HardwareBatchMode:
    """Return ``value`` as a mode that batches the hardware, or raise ``ValueError``."""
    if isinstance(value, str) and value in _HARDWARE_BATCH_MODES:
        return value
    valid = ", ".join(_HARDWARE_BATCH_MODES)
    raise ValueError(f"Unknown hardware batch mode {value!r}. Valid modes: {valid}")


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
