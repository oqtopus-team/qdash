"""Targeted re-measurements of CheckQubitSpectroscopy when no f01 is detected.

A qubit whose first sweep yields no f01 is measured again, at most twice: once with
the readout amplitude raised, for a sweep left too low in SNR by a reduced readout
power, then once over the full control-box band, for a sweep narrowed to a window
that missed the line. A qubit whose first sweep has an f01 is never re-measured.
"""

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np

from qdash.plugin_sdk import run_logger
from qdash_qubex.tasks.cw._qubit_spectroscopy.analysis import F01Estimate

logger = logging.getLogger(__name__)

MIN_F01_GHZ = 2.5
"""Lowest f01 in GHz the task accepts; a lower estimate (0.0 when none) is a failed detection."""

MAX_READOUT_AMPLITUDE = 1.0


def uplifted_readout_amplitude(amplitude: float, offset_db: float | None) -> float | None:
    """``amplitude`` raised by ``offset_db`` and capped at 1.0, or None when no uplift applies."""
    if offset_db is None or not math.isfinite(offset_db) or offset_db <= 0:
        return None
    if not math.isfinite(amplitude) or amplitude <= 0 or amplitude >= MAX_READOUT_AMPLITUDE:
        return None
    # Compare in dB first: a large finite offset would overflow math.pow before the cap.
    if offset_db >= 20.0 * math.log10(MAX_READOUT_AMPLITUDE / amplitude):
        return MAX_READOUT_AMPLITUDE
    return min(amplitude * math.pow(10.0, offset_db / 20.0), MAX_READOUT_AMPLITUDE)


@dataclass(frozen=True)
class F01Recovery:
    """The spectroscopy result a qubit keeps after its recovery attempts."""

    result: Any
    """The accepted result: a recovered one, else the first measurement."""
    estimate: F01Estimate | None
    """The f01 estimate of ``result``, or None when no retry applied and nothing was estimated."""
    full_band_range: tuple[float, float, float] | None = None
    """The full-band sweep as ``(start, stop, step)`` when ``result`` came from it."""


def recover_f01(
    *,
    qid: str,
    initial_result: Any,
    readout_amplitude: float,
    frequency_range: Any,
    readout_offset_db: float | None,
    full_band_range: tuple[float, float, float] | None,
    measure: Callable[[float, Any], Any],
    estimate: Callable[[Any], F01Estimate],
) -> F01Recovery:
    """Re-measure ``qid`` when its first sweep has no f01, keeping the first result that does.

    Args:
        qid: Qubit id, for logs.
        initial_result: The first spectroscopy result.
        readout_amplitude: Readout amplitude of the first sweep.
        frequency_range: Drive sweep of the first measurement.
        readout_offset_db: Readout uplift in dB for the first retry; None or <= 0 skips it.
        full_band_range: The control-box band to retry on when the first sweep was
            narrowed to a window, else None.
        measure: Measures ``qid`` at a readout amplitude over a drive sweep.
        estimate: Estimates f01 from a spectroscopy result.
    """
    uplifted = uplifted_readout_amplitude(readout_amplitude, readout_offset_db)
    if uplifted is None and full_band_range is None:
        return F01Recovery(initial_result, None)

    initial = estimate(initial_result)
    if initial.frequency >= MIN_F01_GHZ:
        return F01Recovery(initial_result, initial)

    amplitude = readout_amplitude
    if uplifted is not None:
        run_logger(logger).warning(
            f"No f01 for qid={qid}; retrying with readout_amplitude raised by "
            f"{readout_offset_db:g} dB: {readout_amplitude:.4f} -> {uplifted:.4f}"
        )
        amplitude = uplifted
        result = measure(amplitude, frequency_range)
        retried = estimate(result)
        if retried.frequency >= MIN_F01_GHZ:
            run_logger(logger).info(
                f"Readout power retry recovered f01={retried.frequency:.6f} GHz for qid={qid}"
            )
            return F01Recovery(result, retried)
        run_logger(logger).warning(f"Readout power retry found no f01 for qid={qid}")

    if full_band_range is not None:
        start, stop, step = full_band_range
        run_logger(logger).warning(
            f"No f01 for qid={qid} in its narrowed window; retrying on the full band "
            f"[{start:g}, {stop:g}] GHz at readout_amplitude={amplitude:.4f}"
        )
        result = measure(amplitude, np.arange(start, stop, step))
        retried = estimate(result)
        if retried.frequency >= MIN_F01_GHZ:
            run_logger(logger).info(
                f"Full-band retry recovered f01={retried.frequency:.6f} GHz for qid={qid}"
            )
            return F01Recovery(result, retried, full_band_range)
        run_logger(logger).warning(f"Full-band retry found no f01 for qid={qid}")

    return F01Recovery(initial_result, initial)
