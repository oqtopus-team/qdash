"""Resonator spectroscopy sweep with a residual electrical-delay offset removed per power.

Qubex ``resonator_spectroscopy`` measures the electrical delay once, scans the
readout frequencies at each power, and plots ``np.abs(phases_diff)``. When the
measured delay is slightly off, every ``phases_diff`` point carries the same
offset (``2 pi * delay error * frequency step``). The absolute value then folds
a resonance that dips through zero into an inverted dip or a double peak, which
misplaces the resonator. QDash runs the same sweep from Qubex's
``measure_electrical_delay`` and ``scan_resonator_frequencies`` and subtracts
each power row's median from the signed ``phases_diff`` before taking the
absolute value; a resonance covers a small part of the band, so the median is
the offset. The payload and figure match ``resonator_spectroscopy``'s.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import plotly.graph_objs as go


def centered_abs_phase_shift(phases_diff: Any) -> np.ndarray:
    """Return ``|phases_diff - median(phases_diff)|`` in rad, ignoring non-finite points.

    A row without finite points is returned as its absolute value.
    """
    signed = np.asarray(phases_diff, dtype=float)
    finite = signed[np.isfinite(signed)]
    offset = float(np.median(finite)) if finite.size else 0.0
    return np.abs(signed - offset)


def supports_centered_sweep(exp: Any) -> bool:
    """Whether ``exp``'s class provides the Qubex sweep primitives the centered sweep uses.

    The class is inspected rather than the instance so a ``MagicMock`` experiment,
    which answers every attribute, keeps the plain ``resonator_spectroscopy`` call.
    """
    cls = type(exp)
    return callable(getattr(cls, "scan_resonator_frequencies", None)) and callable(
        getattr(cls, "measure_electrical_delay", None)
    )


def centered_resonator_spectroscopy(
    exp: Any,
    target: str,
    *,
    frequency_range: Any,
    power_range: Any,
    n_shots: int | None,
    shot_interval: float | None,
    subrange_width: float | None = None,
) -> dict[str, Any]:
    """Run Qubex's resonator spectroscopy with each power row's phase offset removed.

    Args:
        exp: Qubex ``Experiment``.
        target: Qubit label whose MUX is swept.
        frequency_range: Readout frequencies in GHz; ``None`` uses the readout
            box's default band, as Qubex does.
        power_range: Readout powers in dB; amplitude is ``sqrt(10 ** (power / 10))``.
        n_shots: Shots per point; ``None`` uses the Qubex default.
        shot_interval: Interval between shots in ns; ``None`` uses the Qubex default.
        subrange_width: Largest readout span in GHz per segment; ``None`` uses the
            Qubex default.

    Returns:
        ``frequency_range``, ``power_range``, ``data`` (centered absolute phase
        shift in rad, shape ``(n_powers, n_freqs)``) and the heatmap ``fig``.
    """
    if frequency_range is None:
        box = exp.ctx.experiment_system.get_readout_box_for_qubit(target)
        frequency_range = np.arange(*box.traits.default_readout_frequency_range)
    frequencies = np.asarray(frequency_range, dtype=float)
    powers = np.asarray(power_range, dtype=float)
    electrical_delay = exp.measure_electrical_delay(
        target, n_shots=n_shots, shot_interval=shot_interval, plot=False, confirm=False
    )
    rows: list[np.ndarray] = []
    for power in _power_progress(powers):
        phases_diff = exp.scan_resonator_frequencies(
            target,
            frequency_range=frequencies,
            electrical_delay=electrical_delay,
            subrange_width=subrange_width,
            readout_amplitude=float(np.sqrt(10 ** (power / 10))),
            n_shots=n_shots,
            shot_interval=shot_interval,
            plot=False,
            save_image=False,
        )["phases_diff"]
        row = centered_abs_phase_shift(phases_diff)
        # phases_diff has one point fewer than the sweep; repeat the last, as Qubex does.
        rows.append(np.append(row, row[-1]))
    data = np.array(rows)
    return {
        "frequency_range": frequencies,
        "power_range": powers,
        "data": data,
        "fig": _heatmap(frequencies, powers, data, _mux_label(exp, target)),
    }


def _power_progress(powers: np.ndarray) -> Any:
    """Iterate ``powers`` through the tqdm that forwards Qubex progress to QDash."""
    from qdash_qubex.backend.progress import ReportingTqdm

    return ReportingTqdm(powers)


def _mux_label(exp: Any, target: str) -> str:
    return str(exp.ctx.experiment_system.get_mux_by_qubit(target).label)


def _heatmap(frequencies: np.ndarray, powers: np.ndarray, data: np.ndarray, mux: str) -> go.Figure:
    """The heatmap Qubex ``resonator_spectroscopy`` draws, with the same axes and title."""
    figure = go.Figure(
        go.Heatmap(
            x=frequencies,
            y=powers,
            z=data,
            colorscale="Viridis",
            colorbar={"title": {"text": "Abs. phase shift (rad)", "side": "right"}},
        )
    )
    figure.update_layout(
        title=f"Resonator spectroscopy : {mux}",
        xaxis_title="Frequency (GHz)",
        yaxis_title="Power (dB)",
        width=600,
        height=300,
    )
    return figure
