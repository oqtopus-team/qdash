"""Qubex-compatible results of the multiplexed CW scans (temporary QDash-side shim).

Builds, for one qubit, the payloads and figures that Qubex's
``scan_qubit_frequencies``, ``qubit_spectroscopy`` and
``measure_qubit_resonance`` (``qubex/experiment/services/characterization_service.py``)
return, from data measured by the sibling shim ``_multiplexed_cw``. Keeping the
math and payload keys identical lets ``CheckQubitSpectroscopy`` and
``CheckControlAmplitude`` postprocess a multiplexed result exactly like a Qubex
one.

Temporary bridge: intended to be upstreamed into Qubex together with
``_multiplexed_cw``, and detachable with it; nothing else imports this module.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import numpy as np
import plotly.graph_objects as go
from qubex.analysis.fitting import fit_sqrt_lorentzian
from qubex.experiment.models.result import Result
from qubex.experiment.services.characterization_service import (
    DEFAULT_QUBIT_FREQUENCY_SCAN_PEAK_DISTANCE,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


def normalized_phases(signals: np.ndarray) -> np.ndarray:
    """Phase of IQ signals around their median, as Qubex ``scan_qubit_frequencies`` returns."""
    phases = np.angle(signals)
    phases -= np.median(phases) - np.pi
    phases %= 2 * np.pi
    phases -= np.pi
    return phases


def _make_figure() -> go.Figure:
    from qubex import visualization

    return visualization.make_figure()


def _save_figure(fig: go.Figure, name: str, *, width: int, height: int) -> None:
    from qubex import visualization

    visualization.save_figure(fig, name=name, width=width, height=height)


def _peak_frequencies(
    frequencies: np.ndarray,
    phases: np.ndarray,
    *,
    peak_height: float | None,
    peak_distance: int | None,
) -> np.ndarray:
    """Drive frequencies of the phase peaks, found as Qubex ``scan_qubit_frequencies`` does."""
    from scipy.signal import find_peaks

    peaks, _ = find_peaks(
        np.abs(phases),
        height=peak_height or 3 * np.std(phases),
        distance=peak_distance or DEFAULT_QUBIT_FREQUENCY_SCAN_PEAK_DISTANCE,
    )
    return frequencies[peaks]


def _frequency_guess(peak_freqs: np.ndarray, *, plot: bool) -> dict[str, Any]:
    """Qubex's ``frequency_guess`` from the peaks, highest frequency first.

    Qubex fills the guesses only while it plots the scan; this keeps that.
    """
    guess: dict[str, Any] = dict.fromkeys(("f_ge", "f_gf", "f_ef", "anharmonicity"))
    if not plot:
        return guess
    if len(peak_freqs) > 0:
        guess["f_ge"] = peak_freqs[-1]
    if len(peak_freqs) > 1:
        guess["f_gf"] = peak_freqs[-2]
        guess["anharmonicity"] = (guess["f_gf"] - guess["f_ge"]) * 2
    if len(peak_freqs) > 2:
        guess["f_ef"] = peak_freqs[-3]
        guess["anharmonicity"] = guess["f_ef"] - guess["f_ge"]
    return guess


def _mark_peaks(fig: go.Figure, peak_freqs: np.ndarray) -> None:
    """Qubex's red line and frequency label at each peak."""
    for freq in peak_freqs:
        fig.add_vline(x=freq, line_width=2, line_color="red", opacity=0.6)
        fig.add_annotation(
            x=freq,
            y=0.01,
            xref="x",
            yref="paper",
            xanchor="left",
            xshift=3,
            yanchor="bottom",
            text=f"<b>{freq:.3f}</b>",
            showarrow=False,
            font={"size": 9, "color": "red", "family": "sans-serif"},
            opacity=0.6,
            bgcolor="rgba(255, 255, 255, 0.8)",
        )


def scan_result(
    label: str,
    frequencies: np.ndarray,
    subranges: Sequence[np.ndarray],
    signals: np.ndarray,
    *,
    control_amplitude: float,
    readout_amplitude: float,
    peak_height: float | None = None,
    peak_distance: int | None = None,
    plot: bool,
    save_image: bool,
) -> Result:
    """Qubex's ``scan_qubit_frequencies`` payload and amplitude/phase figure with peaks."""
    amplitudes = np.abs(signals)
    phases = normalized_phases(signals)
    peak_freqs = _peak_frequencies(
        frequencies, phases, peak_height=peak_height, peak_distance=peak_distance
    )
    fig = _make_figure()
    fig.set_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.05)
    for row, values in ((1, amplitudes), (2, phases)):
        fig.add_scatter(name=label, mode="markers+lines", row=row, col=1, x=frequencies, y=values)
    for bound in [subranges[0][0], *(subrange[-1] for subrange in subranges)]:
        fig.add_vline(x=bound, line_width=1, line_color="black", line_dash="dot", opacity=0.1)
    _mark_peaks(fig, peak_freqs)
    fig.update_xaxes(title_text="Control frequency (GHz)", row=2, col=1)
    fig.update_yaxes(title_text="Amplitude (arb. units)", row=1, col=1)
    fig.update_yaxes(title_text="Phase (rad)", row=2, col=1)
    fig.update_layout(
        title={
            "text": f"Control frequency scan : {label}",
            "subtitle": {
                "text": (
                    f"control_amplitude={control_amplitude:.6g}, "
                    f"readout_amplitude={readout_amplitude:.6g}"
                ),
                "font": {"size": 11, "family": "monospace"},
            },
        },
        height=450,
        margin={"t": 80},
        showlegend=False,
    )
    if plot:
        fig.show()
    if save_image:
        _save_figure(fig, f"qubit_frequency_scan_{label}", width=600, height=450)
    return Result(
        data={
            "peaks": peak_freqs,
            "frequency_guess": _frequency_guess(peak_freqs, plot=plot),
            "frequency_range": frequencies,
            "subranges": list(subranges),
            "readout_amplitude": readout_amplitude,
            "signals": signals,
            "amplitudes": amplitudes,
            "phases": phases,
            "fig": fig,
        },
        figure=fig,
    )


def spectroscopy_result(
    label: str,
    frequencies: np.ndarray,
    powers: np.ndarray,
    rows: Sequence[np.ndarray],
    *,
    readout_amplitude: float,
    plot: bool,
    save_image: bool,
) -> Result:
    """Qubex's ``qubit_spectroscopy`` heatmap figure and payload."""
    fig = _make_figure()
    fig.add_trace(
        go.Heatmap(
            x=frequencies,
            y=powers,
            z=list(rows),
            colorscale="Viridis",
            colorbar={"title": {"text": "Phase (rad)", "side": "right"}},
        )
    )
    fig.update_layout(
        title={
            "text": f"Qubit spectroscopy : {label}",
            "subtitle": {
                "text": f"readout_amplitude={readout_amplitude:.6g}",
                "font": {"size": 13, "family": "monospace"},
            },
        },
        xaxis_title="Frequency (GHz)",
        yaxis_title="Power (dB)",
        width=600,
        height=300,
        margin={"t": 80},
    )
    if plot:
        fig.show()
    if save_image:
        _save_figure(fig, f"qubit_spectroscopy_{label}", width=600, height=300)
    return Result(
        data={
            "frequency_range": frequencies,
            "power_range": powers,
            "data": np.array(rows),
            "fig": fig,
        },
        figure=fig,
    )


def resonance_result(
    label: str,
    frequency_range: np.ndarray,
    phases: np.ndarray,
    *,
    control_amplitude: float,
    readout_amplitude: float,
    target_rabi_rate: float,
    plot: bool,
    save_image: bool,
) -> Result:
    """Qubex's ``measure_qubit_resonance`` fit, figure and payload for unwrapped phases."""
    fit_result = fit_sqrt_lorentzian(
        target=label,
        x=frequency_range,
        y=phases,
        plot=False,
        title="Qubit resonance fit",
    )
    rabi_rate = fit_result.get("Omega")
    if rabi_rate is None:
        return Result(
            data={
                "frequency_range": frequency_range,
                "phases": phases,
                "rabi_rate": None,
                "estimated_amplitude": None,
                "fig": None,
            },
            figure=None,
        )
    estimated_amplitude = target_rabi_rate / rabi_rate * control_amplitude
    fig = fit_result.get_figure()
    fig.update_layout(
        title={
            "text": f"Control amplitude estimation : {label}",
            "subtitle": {
                "text": (
                    f"control_amplitude={control_amplitude:.6g}, "
                    f"readout_amplitude={readout_amplitude:.6g}"
                ),
                "font": {"size": 13, "family": "monospace"},
            },
        },
        xaxis_title="Control frequency (GHz)",
        yaxis_title="Unwrapped phase (rad)",
        width=600,
        height=300,
        margin={"t": 80},
    )
    if plot:
        fig.show()
    if save_image:
        _save_figure(fig, f"measure_qubit_resonance{label}", width=600, height=300)
    return Result(
        data={
            "frequency_range": frequency_range,
            "phases": phases,
            "rabi_rate": rabi_rate,
            "estimated_amplitude": estimated_amplitude,
            "fig": fig,
            **fit_result,
        },
        figure=fig,
    )
