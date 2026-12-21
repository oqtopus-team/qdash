"""Re-fit ``CheckT1`` offline from the NetCDF raw data its task result stored.

``CheckT1`` stores each qubit's delay sweep as a ``PreFitRawData`` NetCDF file: ``data`` holds
the measured IQ points and ``axes["sweep_range"]`` the delays in ns. Its ``postprocess``
normalizes the points with the qubit's Rabi parameters and fits ``A * exp(-t / τ) + C`` to the
excited-state population (Qubex ``T1Data.fit``). This module repeats that with NumPy, SciPy,
and Plotly only, normalizing with the Rabi inputs the task result recorded, so neither Qubex
nor a live backend session is needed.
"""

from __future__ import annotations

import math
import re
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import plotly.graph_objects as go
from pydantic import ValidationError

from qdash.plugin_sdk import (
    PreFitRawData,
    ReanalysisInputError,
    ReanalysisOutput,
    ReanalysisQubitError,
    ReanalysisResult,
    Unit,
    set_figure_role,
)

if TYPE_CHECKING:
    import numpy.typing as npt

    from qdash.plugin_sdk import ReanalysisRequest

SWEEP_AXIS = "sweep_range"
T1_SOURCE_TYPE_SUFFIX = ".T1Data"
# Qubex's initial guess for τ, in ns.
TAU_GUESS_NS = 20_000.0
NS_PER_US = 1000.0
# A, τ, and C are fitted, so fewer points leave the fit undetermined.
MIN_FIT_POINTS = 4
RABI_NORMALIZATION_INPUTS = ("rabi_amplitude", "rabi_offset", "rabi_angle")
_TRAILING_DIGITS = re.compile(r"(\d+)$")


@dataclass(frozen=True)
class T1Sweep:
    """One qubit's stored T1 delay sweep."""

    target: str
    source_type: str
    delays_ns: npt.NDArray[np.float64]
    signal: npt.NDArray[np.complex128]


@dataclass(frozen=True)
class T1Fit:
    """The fitted decay ``amplitude * exp(-t / tau_ns) + offset`` and its quality."""

    amplitude: float
    tau_ns: float
    offset: float
    tau_err_ns: float | None
    r2: float


def _load_sweep(path: str) -> T1Sweep | None:
    """The delay sweep in one raw-data file, or ``None`` when the file holds none."""
    if Path(path).suffix.lower() != ".nc":
        return None
    try:
        raw = PreFitRawData.load_netcdf(path)
    except (OSError, ValueError, TypeError, KeyError, ValidationError):
        return None
    axis = raw.axes.get(SWEEP_AXIS)
    if axis is None:
        return None
    delays = np.asarray(axis, dtype=np.float64).ravel()
    signal = np.asarray(raw.data).ravel()
    if delays.shape != signal.shape or not np.iscomplexobj(signal):
        return None
    return T1Sweep(
        target=raw.target,
        source_type=raw.source_type,
        delays_ns=delays,
        signal=signal.astype(np.complex128),
    )


def _target_qubit(target: str) -> int | None:
    """The qubit number a target label such as ``"Q05"`` ends in, or ``None``."""
    match = _TRAILING_DIGITS.search(target)
    return int(match.group(1)) if match is not None else None


def _qubit_number(qid: str) -> int:
    try:
        return int(qid)
    except ValueError as exc:
        raise ReanalysisQubitError(f"qid {qid!r} is not a valid integer qubit id.") from exc


def load_t1_sweep(paths: tuple[str, ...], qid: str) -> T1Sweep:
    """The qubit's T1 sweep among the stored raw-data files.

    A file whose source is a Qubex ``T1Data`` is preferred. With several sweeps, the one
    whose target label ends in the qubit number is used.

    A sweep whose target label names another qubit is never used, even when it is the
    only one stored.

    Raises:
        ReanalysisInputError: No file holds a delay sweep, the only sweep belongs to
            another qubit, or the qubit's sweep cannot be told apart from the others.
        ReanalysisQubitError: A sweep must be matched to ``qid`` and it is not an integer.
    """
    sweeps = [sweep for path in paths if (sweep := _load_sweep(path)) is not None]
    if not sweeps:
        raise ReanalysisInputError("The stored raw data holds no T1 delay sweep.")
    t1_sweeps = [sweep for sweep in sweeps if sweep.source_type.endswith(T1_SOURCE_TYPE_SUFFIX)]
    sweeps = t1_sweeps or sweeps
    if len(sweeps) == 1:
        [sweep] = sweeps
        target_qubit = _target_qubit(sweep.target)
        if target_qubit is not None and target_qubit != _qubit_number(qid):
            raise ReanalysisInputError(
                "The stored T1 delay sweep belongs to another qubit than the one requested."
            )
        return sweep
    number = _qubit_number(qid)
    matching = [sweep for sweep in sweeps if _target_qubit(sweep.target) == number]
    if len(matching) != 1:
        raise ReanalysisInputError(
            "The stored raw data holds several delay sweeps; none is identifiable as this qubit's."
        )
    return matching[0]


def _finite_input(request: ReanalysisRequest, name: str) -> float | None:
    value = request.stored_input_value(name)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def excited_population(
    signal: npt.NDArray[np.complex128], request: ReanalysisRequest
) -> npt.NDArray[np.float64]:
    """The excited-state population, as ``CheckT1`` computes it from the Rabi inputs.

    Raises:
        ReanalysisInputError: The task result recorded no usable Rabi normalization inputs.
    """
    amplitude, offset, angle = (_finite_input(request, name) for name in RABI_NORMALIZATION_INPUTS)
    if amplitude is None or offset is None or angle is None or amplitude == 0:
        raise ReanalysisInputError(
            "The task result recorded no usable Rabi normalization inputs "
            "(rabi_amplitude, rabi_offset, rabi_angle)."
        )
    rotated = signal * np.exp(-1j * angle)
    normalized = (np.imag(rotated) - offset) / amplitude
    return np.asarray(0.5 * (1 - normalized), dtype=np.float64)


def _decay(t: npt.NDArray[np.float64], amplitude: float, tau: float, offset: float) -> Any:
    return amplitude * np.exp(-t / tau) + offset


def fit_exp_decay(x_ns: npt.NDArray[np.float64], y: npt.NDArray[np.float64]) -> T1Fit:
    """Fit ``A * exp(-t / τ) + C`` with Qubex's initial guess and bounds.

    Raises:
        ReanalysisInputError: Too few points, or the fit does not converge to a finite τ.
    """
    from scipy.optimize import OptimizeWarning, curve_fit

    if x_ns.size < MIN_FIT_POINTS:
        raise ReanalysisInputError(
            f"The fit needs at least {MIN_FIT_POINTS} finite points; {x_ns.size} remain."
        )
    p0 = (float(np.abs(np.max(y) - np.min(y))), TAU_GUESS_NS, float(np.min(y)))
    bounds = ((0.0, 0.0, -np.inf), (np.inf, np.inf, np.inf))
    try:
        with warnings.catch_warnings():
            # An undetermined covariance is reported as a missing τ error below.
            warnings.simplefilter("ignore", OptimizeWarning)
            popt, pcov = curve_fit(_decay, x_ns, y, p0=p0, bounds=bounds)
    except (RuntimeError, ValueError) as exc:
        raise ReanalysisInputError("The exponential decay fit did not converge.") from exc
    amplitude, tau, offset = (float(value) for value in popt)
    if not math.isfinite(tau) or tau <= 0:
        raise ReanalysisInputError("The exponential decay fit gave no finite positive T1.")
    tau_err = float(np.sqrt(np.diag(pcov))[1])
    residual = float(np.sum((y - _decay(x_ns, amplitude, tau, offset)) ** 2))
    total = float(np.sum((y - np.mean(y)) ** 2))
    return T1Fit(
        amplitude=amplitude,
        tau_ns=tau,
        offset=offset,
        tau_err_ns=tau_err if math.isfinite(tau_err) else None,
        r2=1 - residual / total if total > 0 else math.nan,
    )


def _time_window(
    x_ns: npt.NDArray[np.float64], y: npt.NDArray[np.float64], request: ReanalysisRequest
) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
    """The finite points inside the caller's ``time_min``/``time_max`` window (μs)."""
    keep = np.isfinite(x_ns) & np.isfinite(y)
    time_min = request.overrides.get("time_min")
    time_max = request.overrides.get("time_max")
    if time_min is not None:
        keep &= x_ns >= float(time_min) * NS_PER_US
    if time_max is not None:
        keep &= x_ns <= float(time_max) * NS_PER_US
    return x_ns[keep], y[keep]


def _figure(
    target: str, x_ns: npt.NDArray[np.float64], y: npt.NDArray[np.float64], fit: T1Fit
) -> go.Figure:
    """Data and fitted curve, laid out as Qubex's ``fit_exp_decay`` figure."""
    x_fine = np.linspace(float(np.min(x_ns)), float(np.max(x_ns)), 1000)
    tau_us = fit.tau_ns / NS_PER_US
    error = f" ± {fit.tau_err_ns / NS_PER_US:.1f}" if fit.tau_err_ns is not None else ""
    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=x_fine / NS_PER_US,
            y=_decay(x_fine, fit.amplitude, fit.tau_ns, fit.offset),
            mode="lines",
            name="Fit",
        )
    )
    fig.add_trace(go.Scatter(x=x_ns / NS_PER_US, y=y, mode="markers", name="Data"))
    fig.add_annotation(
        xref="paper",
        yref="paper",
        x=0.95,
        y=0.95,
        text=f"τ = {tau_us:.1f}{error} μs, R² = {fit.r2:.3f}",
        bgcolor="rgba(255, 255, 255, 0.8)",
        showarrow=False,
    )
    fig.update_layout(
        title=f"T1 : {target}" if target else "T1",
        xaxis_title="Time (μs)",
        yaxis_title="Population",
        xaxis_type="log" if float(np.min(x_ns)) > 0 else "linear",
    )
    set_figure_role(fig, "marked")
    return fig


def analyze_t1(request: ReanalysisRequest) -> ReanalysisResult:
    """Re-fit ``CheckT1``'s decay from its stored NetCDF raw data; publishes ``t1`` in μs.

    Raises:
        ReanalysisInputError: The raw data holds no usable sweep, the Rabi inputs are
            missing, the time window leaves too few points, or the fit fails.
        ReanalysisQubitError: The qubit ID is not an integer where one is needed.
    """
    sweep = load_t1_sweep(request.raw_data_paths, request.qid)
    population = excited_population(sweep.signal, request)
    x_ns, y = _time_window(sweep.delays_ns, population, request)
    fit = fit_exp_decay(x_ns, y)
    return ReanalysisResult(
        figure=_figure(sweep.target, x_ns, y, fit),
        outputs=(ReanalysisOutput("t1", fit.tau_ns / NS_PER_US, Unit.us.value),),
    )
