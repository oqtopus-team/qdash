"""Qubit frequency windows of the qubits CheckResonatorQubitMapping publishes."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import numpy as np

from qdash.analysis.spectroscopy import (
    QubitFrequencyWindowResult,
    ResonatorQubitMappingResult,
    detect_telegraph_columns,
    estimate_qubit_frequency_window,
)
from qdash.workflow.logging_config import run_logger

if TYPE_CHECKING:
    from collections.abc import Mapping

logger = logging.getLogger(__name__)

WINDOW_EDGE_MARGIN_GHZ = 0.10
"""Padding around the detected response cluster, as in CheckQubitFrequencyWindow."""


def estimate_mapped_windows(
    frequencies: np.ndarray,
    powers: np.ndarray,
    traces_by_power: list[list[list[np.ndarray]]],
    mapping: ResonatorQubitMappingResult,
    withheld: Mapping[str, str],
    window_width: float,
    task_name: str,
) -> dict[str, QubitFrequencyWindowResult]:
    """Locate the frequency window of each published qubit from its mapped pair.

    Powers at which the mapped candidate's column was suppressed as telegraph
    noise are left out, because their traces would place the window on
    readout jumps instead of the qubit response. Only windows that were
    located are returned; a qubit without one still publishes its mapping.
    """
    telegraph_by_power = [detect_telegraph_columns(frequencies, grid) for grid in traces_by_power]
    windows: dict[str, QubitFrequencyWindowResult] = {}
    for row, member in enumerate(mapping.qids):
        outcome = mapping.outcomes[member]
        column = outcome.candidate_position
        if outcome.status != "mapped" or column is None or member in withheld:
            continue
        clean = [index for index, flags in enumerate(telegraph_by_power) if not flags[column]]
        if not clean:
            run_logger(logger).warning(
                f"[{task_name}] qid={member} has no frequency window: candidate "
                f"C{column} is telegraph noise at every power"
            )
            continue
        window = estimate_qubit_frequency_window(
            frequencies,
            powers[clean],
            np.vstack([traces_by_power[index][row][column] for index in clean]),
            margin_ghz=WINDOW_EDGE_MARGIN_GHZ,
            min_window_ghz=window_width,
        )
        if window.succeeded and window.window_min is not None and window.window_max is not None:
            windows[member] = window
            run_logger(logger).info(f"[{task_name}] qid={member} {window.reason}")
        else:
            run_logger(logger).warning(
                f"[{task_name}] qid={member} has no frequency window: {window.reason}"
            )
    return windows
