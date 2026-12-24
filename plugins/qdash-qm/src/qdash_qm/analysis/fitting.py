"""NumPy-only fits for the ``qm`` tasks, with R² and standard errors.

Each model is linear in its amplitudes and offset and nonlinear in one or two shape
parameters, so the fits search the shape parameters on a grid, solve the linear part in
closed form at every grid point (variable projection), and refine around the best point.
This needs no SciPy and has no starting-guess sensitivity. The errors come from the
linearized covariance at the optimum. :func:`classify_iq_blobs` is the single-shot readout
discriminator, a linear threshold along the line through the two state means.

A fit never coerces bad data: non-finite inputs and data without variation raise
:class:`FitError`, and a result at the edge of its search range says so in ``at_bound``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from itertools import repeat
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

import numpy as np

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

_T1_GRID_POINTS: Final = 400
_LORENTZ_CENTER_OVERSAMPLE: Final = 4
_LORENTZ_WIDTH_POINTS: Final = 80
_REFINE_PASSES: Final = 4
_OSCILLATION_OVERSAMPLE: Final = 8
_DECAY_GRID_POINTS: Final = 48
_REFINE_POINTS: Final = 33


class FitError(ValueError):
    """The data cannot be fitted: too few points, non-finite values, or no variation."""


@dataclass(frozen=True)
class FitResult:
    """A fitted model.

    Attributes:
        params: Fitted parameters by name.
        errors: One-sigma standard error of each parameter, or ``None`` when the
            covariance is singular.
        r2: Coefficient of determination of the fit.
        curve: The model evaluated at the input points.
        at_bound: Whether a shape parameter ended at the edge of its search range, where
            the true optimum may lie outside.

    """

    params: Mapping[str, float]
    errors: Mapping[str, float | None]
    r2: float
    curve: np.ndarray
    at_bound: bool = False
    model: Callable[[np.ndarray], np.ndarray] | None = field(default=None, compare=False)

    def __post_init__(self) -> None:
        """Freeze the parameter mappings."""
        object.__setattr__(self, "params", MappingProxyType(dict(self.params)))
        object.__setattr__(self, "errors", MappingProxyType(dict(self.errors)))


def project_iq(iq: np.ndarray) -> np.ndarray:
    """Project complex IQ points onto their principal axis and return the real signal.

    The sign of the axis is arbitrary; the fits below have a free signed amplitude.

    Raises:
        FitError: If a point is not finite or there are fewer than two points.

    """
    values = np.asarray(iq, dtype=np.complex128).ravel()
    if values.size < 2:
        raise FitError("Need at least two IQ points")
    if not np.all(np.isfinite(values)):
        raise FitError("IQ data contains NaN or infinite values")
    centered = values - values.mean()
    points = np.column_stack([centered.real, centered.imag])
    _, _, vt = np.linalg.svd(points, full_matrices=False)
    return points @ vt[0]


def _clean(x: np.ndarray, y: np.ndarray, minimum: int) -> tuple[np.ndarray, np.ndarray]:
    x = np.asarray(x, dtype=np.float64).ravel()
    y = np.asarray(y, dtype=np.float64).ravel()
    if x.shape != y.shape:
        raise FitError(f"x has {x.size} points, y has {y.size}")
    if x.size < minimum:
        raise FitError(f"Need at least {minimum} points, got {x.size}")
    if not (np.all(np.isfinite(x)) and np.all(np.isfinite(y))):
        raise FitError("Data contains NaN or infinite values")
    if np.ptp(y) == 0:
        raise FitError("Data has no variation")
    return x, y


def _project(basis: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Fit ``y ≈ offset + amplitude * basis[k]`` for every row ``k`` in closed form.

    Returns the amplitude, the offset, and the residual sum of squares of each row.
    """
    y_centered = y - y.mean()
    basis_mean = basis.mean(axis=-1, keepdims=True)
    basis_centered = basis - basis_mean
    s_gy = basis_centered @ y_centered
    s_gg = np.einsum("...i,...i->...", basis_centered, basis_centered)
    with np.errstate(divide="ignore", invalid="ignore"):
        amplitude = np.where(s_gg > 0, s_gy / s_gg, 0.0)
        rss = np.einsum("i,i->", y_centered, y_centered) - np.where(s_gg > 0, s_gy**2 / s_gg, 0.0)
    offset = y.mean() - amplitude * basis_mean[..., 0]
    return amplitude, offset, np.maximum(rss, 0.0)


def _r2(y: np.ndarray, rss: float) -> float:
    tss = float(np.sum((y - y.mean()) ** 2))
    return 1.0 - rss / tss


def _covariance(jacobian: np.ndarray, rss: float) -> np.ndarray | None:
    """Return the linearized parameter covariance, or ``None`` when it is undefined."""
    dof = jacobian.shape[0] - jacobian.shape[1]
    if dof <= 0:
        return None
    try:
        return np.linalg.inv(jacobian.T @ jacobian) * (rss / dof)
    except np.linalg.LinAlgError:
        return None


def _sigma(variance: float) -> float | None:
    return math.sqrt(variance) if math.isfinite(variance) and variance >= 0 else None


def _errors(jacobian: np.ndarray, rss: float, names: tuple[str, ...]) -> Mapping[str, float | None]:
    covariance = _covariance(jacobian, rss)
    if covariance is None:
        return dict(zip(names, repeat(None), strict=False))
    return {name: _sigma(float(v)) for name, v in zip(names, np.diag(covariance), strict=True)}


def _propagated(covariance: np.ndarray | None, gradient: np.ndarray) -> float | None:
    """Return the one-sigma error of a derived value from its gradient (delta method)."""
    if covariance is None:
        return None
    return _sigma(float(gradient @ covariance @ gradient))


def _solve_linear(basis: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Least-squares fit ``y ≈ coefficients @ basis`` for every stacked basis.

    ``basis`` has shape ``(..., k, n)``; returns the coefficients ``(..., k)`` and the
    residual sum of squares ``(...)``. A degenerate basis gets the minimum-norm solution.
    """
    gram = np.einsum("...kn,...jn->...kj", basis, basis)
    moment = np.einsum("...kn,n->...k", basis, y)
    coefficients = np.einsum("...kj,...j->...k", np.linalg.pinv(gram), moment)
    residual = y - np.einsum("...k,...kn->...n", coefficients, basis)
    return coefficients, np.einsum("...n,...n->...", residual, residual)


def _sorted_distinct(x: np.ndarray, y: np.ndarray, what: str) -> tuple[np.ndarray, np.ndarray]:
    order = np.argsort(x)
    x, y = x[order], y[order]
    if float(np.min(np.diff(x))) <= 0:
        raise FitError(f"{what} must be distinct")
    return x, y


def _narrow(grid: np.ndarray, index: int, *, log: bool) -> np.ndarray:
    lo, hi = grid[max(index - 1, 0)], grid[min(index + 1, grid.size - 1)]
    return (np.geomspace if log else np.linspace)(lo, hi, _REFINE_POINTS)


def _at_edge(value: float, low: float, high: float) -> bool:
    return math.isclose(value, low, rel_tol=1e-9) or math.isclose(value, high, rel_tol=1e-9)


def fit_exponential_decay(t: np.ndarray, y: np.ndarray) -> FitResult:
    """Fit ``y = amplitude * exp(-t / tau) + offset``.

    ``tau`` is searched on a log grid from a quarter of the smallest spacing to ten times
    the longest delay, in the units of ``t``.

    Raises:
        FitError: If the data cannot be fitted.

    """
    t, y = _clean(t, y, minimum=4)
    spacing = float(np.min(np.diff(np.sort(t))))
    if spacing <= 0:
        raise FitError("Delays must be distinct")
    low, high = spacing / 4, 10 * float(np.max(t))
    taus = np.geomspace(low, high, _T1_GRID_POINTS)
    best = 0
    for _ in range(_REFINE_PASSES):
        basis = np.exp(-t[None, :] / taus[:, None])
        _, _, rss = _project(basis, y)
        best = int(np.argmin(rss))
        lo, hi = taus[max(best - 1, 0)], taus[min(best + 1, taus.size - 1)]
        if best in (0, taus.size - 1) or lo == hi:
            break
        taus = np.geomspace(lo, hi, 64)
    tau = float(taus[best])
    at_bound = math.isclose(tau, low, rel_tol=1e-9) or math.isclose(tau, high, rel_tol=1e-9)
    basis_row = np.exp(-t / tau)
    amplitude, offset, rss = (float(v[0]) for v in _project(basis_row[None, :], y))
    curve = amplitude * basis_row + offset
    jacobian = np.column_stack([basis_row, np.ones_like(t), amplitude * basis_row * t / tau**2])
    return FitResult(
        params={"amplitude": amplitude, "offset": offset, "tau": tau},
        errors=_errors(jacobian, rss, ("amplitude", "offset", "tau")),
        r2=_r2(y, rss),
        curve=curve,
        at_bound=at_bound,
        model=lambda x: amplitude * np.exp(-np.asarray(x, dtype=float) / tau) + offset,
    )


def _lorentzian(x: np.ndarray, center: np.ndarray, half_width: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + ((x - center) / half_width) ** 2)


def fit_lorentzian(f: np.ndarray, y: np.ndarray) -> FitResult:
    """Fit ``y = offset + amplitude / (1 + ((f - center) / half_width)**2)``.

    A dip has a negative amplitude. ``center`` is searched across the sweep and
    ``half_width`` on a log grid from half the point spacing to the sweep span.

    Raises:
        FitError: If the data cannot be fitted.

    """
    f, y = _clean(f, y, minimum=5)
    order = np.argsort(f)
    f, y = f[order], y[order]
    spacing = float(np.min(np.diff(f)))
    if spacing <= 0:
        raise FitError("Frequencies must be distinct")
    span = float(f[-1] - f[0])
    w_low, w_high = spacing / 2, span
    centers = np.linspace(f[0], f[-1], _LORENTZ_CENTER_OVERSAMPLE * f.size)
    widths = np.geomspace(w_low, w_high, _LORENTZ_WIDTH_POINTS)
    center, width = float(centers[0]), float(widths[0])
    for _ in range(_REFINE_PASSES):
        basis = _lorentzian(f[None, None, :], centers[:, None, None], widths[None, :, None])
        _, _, rss = _project(basis, y)
        i, j = np.unravel_index(int(np.argmin(rss)), rss.shape)
        center, width = float(centers[i]), float(widths[j])
        c_lo, c_hi = centers[max(i - 1, 0)], centers[min(i + 1, centers.size - 1)]
        w_lo, w_hi = widths[max(j - 1, 0)], widths[min(j + 1, widths.size - 1)]
        centers = np.linspace(c_lo, c_hi, 33)
        widths = np.geomspace(w_lo, w_hi, 33)
    at_bound = (
        math.isclose(center, f[0], rel_tol=0, abs_tol=spacing / 100)
        or math.isclose(center, f[-1], rel_tol=0, abs_tol=spacing / 100)
        or math.isclose(width, w_low, rel_tol=1e-9)
        or math.isclose(width, w_high, rel_tol=1e-9)
    )
    shape = _lorentzian(f, np.asarray(center), np.asarray(width))
    amplitude, offset, rss = (float(v[0]) for v in _project(shape[None, :], y))
    curve = offset + amplitude * shape
    u = (f - center) / width
    d_shape_d_u = -2 * u * shape**2
    jacobian = np.column_stack(
        [
            shape,
            np.ones_like(f),
            amplitude * d_shape_d_u * (-1 / width),
            amplitude * d_shape_d_u * (-u / width),
        ]
    )
    return FitResult(
        params={
            "amplitude": amplitude,
            "offset": offset,
            "center": center,
            "half_width": width,
        },
        errors=_errors(jacobian, rss, ("amplitude", "offset", "center", "half_width")),
        r2=_r2(y, rss),
        curve=curve,
        at_bound=at_bound,
        model=lambda x: (
            offset
            + amplitude
            * _lorentzian(np.asarray(x, dtype=float), np.asarray(center), np.asarray(width))
        ),
    )


def _oscillation_frequencies(x: np.ndarray) -> tuple[float, float]:
    """Return the frequency search range of a sweep: a quarter period over it to Nyquist."""
    span = float(x[-1] - x[0])
    return 0.25 / span, 0.5 * (x.size - 1) / span


def fit_cosine_rabi(x: np.ndarray, y: np.ndarray) -> FitResult:
    """Fit ``y = offset + amplitude * cos(2π * frequency * x + phase)`` to a power Rabi sweep.

    ``frequency`` is searched from a quarter period over the sweep up to the Nyquist
    frequency of its spacing, with ``amplitude >= 0``. ``pi_scale`` is the smallest positive
    ``x`` at which the signal reaches the extremum opposite to its value at ``x = 0``: the
    drive amplitude scale of a pi rotation.

    Raises:
        FitError: If the data cannot be fitted or the fitted oscillation has no amplitude.

    """
    x, y = _clean(x, y, minimum=5)
    x, y = _sorted_distinct(x, y, "Amplitudes")
    low, high = _oscillation_frequencies(x)
    frequencies = np.linspace(low, high, _OSCILLATION_OVERSAMPLE * x.size)
    frequency = float(frequencies[0])
    for _ in range(_REFINE_PASSES):
        phase = 2 * np.pi * frequencies[:, None] * x[None, :]
        basis = np.stack([np.ones_like(phase), np.cos(phase), np.sin(phase)], axis=-2)
        _, rss_grid = _solve_linear(basis, y)
        best = int(np.argmin(rss_grid))
        frequency = float(frequencies[best])
        frequencies = _narrow(frequencies, best, log=False)
    omega = 2 * np.pi * frequency
    cos, sin = np.cos(omega * x), np.sin(omega * x)
    coefficients, rss_value = _solve_linear(np.stack([np.ones_like(x), cos, sin])[None], y)
    offset, a, b = (float(v) for v in coefficients[0])
    rss = float(rss_value[0])
    amplitude = math.hypot(a, b)
    if amplitude == 0:
        raise FitError("The fitted Rabi oscillation has no amplitude")
    phase0 = math.atan2(-b, a)
    period = 1 / frequency
    target = math.pi if math.cos(phase0) >= 0 else 0.0
    pi_scale = ((target - phase0) / omega) % period
    if pi_scale <= 0:
        pi_scale += period
    jacobian = np.column_stack([np.ones_like(x), cos, sin, 2 * np.pi * x * (-a * sin + b * cos)])
    covariance = _covariance(jacobian, rss)
    a2 = amplitude**2
    errors: dict[str, float | None] = {
        "offset": None if covariance is None else _sigma(float(covariance[0, 0])),
        "frequency": None if covariance is None else _sigma(float(covariance[3, 3])),
        "amplitude": _propagated(covariance, np.array([0, a / amplitude, b / amplitude, 0])),
        "phase": _propagated(covariance, np.array([0, b / a2, -a / a2, 0])),
        "pi_scale": _propagated(
            covariance, np.array([0, -b / (a2 * omega), a / (a2 * omega), -pi_scale / frequency])
        ),
    }
    return FitResult(
        params={
            "offset": offset,
            "amplitude": amplitude,
            "frequency": frequency,
            "phase": phase0,
            "pi_scale": pi_scale,
        },
        errors=errors,
        r2=_r2(y, rss),
        curve=offset + a * cos + b * sin,
        at_bound=_at_edge(frequency, low, high),
        model=lambda v: offset + amplitude * np.cos(omega * np.asarray(v, dtype=float) + phase0),
    )


def fit_damped_cosine(t: np.ndarray, y: np.ndarray) -> FitResult:
    """Fit ``y = offset + amplitude * exp(-t / tau) * cos(2π * frequency * t + phase)``.

    ``frequency`` is searched from a quarter period over the sweep up to the Nyquist
    frequency of its spacing, and ``tau`` on a log grid from the smallest spacing to ten times
    the longest delay, both in the units of ``t``.

    Raises:
        FitError: If the data cannot be fitted or the fitted fringe has no amplitude.

    """
    t, y = _clean(t, y, minimum=6)
    t, y = _sorted_distinct(t, y, "Delays")
    f_low, f_high = _oscillation_frequencies(t)
    tau_low, tau_high = float(np.min(np.diff(t))), 10 * float(t[-1])
    frequencies = np.linspace(f_low, f_high, _OSCILLATION_OVERSAMPLE * t.size)
    taus = np.geomspace(tau_low, tau_high, _DECAY_GRID_POINTS)
    frequency, tau = float(frequencies[0]), float(taus[0])
    for _ in range(_REFINE_PASSES):
        phase = 2 * np.pi * frequencies[:, None, None] * t[None, None, :]
        envelope = np.exp(-t[None, None, :] / taus[None, :, None])
        cos, sin = envelope * np.cos(phase), envelope * np.sin(phase)
        basis = np.stack([np.ones_like(cos), cos, sin], axis=-2)
        _, rss_grid = _solve_linear(basis, y)
        i, j = np.unravel_index(int(np.argmin(rss_grid)), rss_grid.shape)
        frequency, tau = float(frequencies[i]), float(taus[j])
        frequencies = _narrow(frequencies, int(i), log=False)
        taus = _narrow(taus, int(j), log=True)
    omega = 2 * np.pi * frequency
    envelope = np.exp(-t / tau)
    cos, sin = envelope * np.cos(omega * t), envelope * np.sin(omega * t)
    coefficients, rss_value = _solve_linear(np.stack([np.ones_like(t), cos, sin])[None], y)
    offset, a, b = (float(v) for v in coefficients[0])
    rss = float(rss_value[0])
    amplitude = math.hypot(a, b)
    if amplitude == 0:
        raise FitError("The fitted fringe has no amplitude")
    phase0 = math.atan2(-b, a)
    oscillation = a * cos + b * sin
    jacobian = np.column_stack(
        [
            np.ones_like(t),
            cos,
            sin,
            2 * np.pi * t * (-a * sin + b * cos),
            oscillation * t / tau**2,
        ]
    )
    covariance = _covariance(jacobian, rss)
    a2 = amplitude**2
    errors: dict[str, float | None] = {
        "offset": None if covariance is None else _sigma(float(covariance[0, 0])),
        "frequency": None if covariance is None else _sigma(float(covariance[3, 3])),
        "tau": None if covariance is None else _sigma(float(covariance[4, 4])),
        "amplitude": _propagated(covariance, np.array([0, a / amplitude, b / amplitude, 0, 0])),
        "phase": _propagated(covariance, np.array([0, b / a2, -a / a2, 0, 0])),
    }
    return FitResult(
        params={
            "offset": offset,
            "amplitude": amplitude,
            "frequency": frequency,
            "phase": phase0,
            "tau": tau,
        },
        errors=errors,
        r2=_r2(y, rss),
        curve=offset + oscillation,
        at_bound=_at_edge(frequency, f_low, f_high) or _at_edge(tau, tau_low, tau_high),
        model=lambda v: (
            offset
            + amplitude
            * np.exp(-np.asarray(v, dtype=float) / tau)
            * np.cos(omega * np.asarray(v, dtype=float) + phase0)
        ),
    )


@dataclass(frozen=True, eq=False)
class IQClassification:
    """A linear single-shot discriminator between ``|0⟩`` and ``|1⟩``.

    Attributes:
        axis: Unit vector, as ``I + 1j * Q``, from the ``|0⟩`` mean to the ``|1⟩`` mean.
        threshold: Position along ``axis`` above which a shot is assigned ``|1⟩``.
        mean_0: Mean IQ of the shots prepared in ``|0⟩``.
        mean_1: Mean IQ of the shots prepared in ``|1⟩``.
        confusion: ``[[p(0|0), p(1|0)], [p(0|1), p(1|1)]]``; rows are the prepared state,
            columns the assigned one.
        snr: Distance between the projected means over their pooled standard deviation;
            infinite when both states project without spread.
        projected_0: Each ``|0⟩`` shot projected onto ``axis``.
        projected_1: Each ``|1⟩`` shot projected onto ``axis``.

    """

    axis: complex
    threshold: float
    mean_0: complex
    mean_1: complex
    confusion: np.ndarray
    snr: float
    projected_0: np.ndarray
    projected_1: np.ndarray

    @property
    def fidelity_0(self) -> float:
        """Probability that a ``|0⟩`` shot is assigned ``|0⟩``."""
        return float(self.confusion[0, 0])

    @property
    def fidelity_1(self) -> float:
        """Probability that a ``|1⟩`` shot is assigned ``|1⟩``."""
        return float(self.confusion[1, 1])

    @property
    def average_fidelity(self) -> float:
        """The assignment fidelity ``(p(0|0) + p(1|1)) / 2``."""
        return (self.fidelity_0 + self.fidelity_1) / 2


def classify_iq_blobs(iq_0: np.ndarray, iq_1: np.ndarray) -> IQClassification:
    """Find the threshold along the line through the state means that maximizes fidelity.

    Every midpoint between neighboring projected shots is a candidate, so the threshold is
    the exact optimum for these shots.

    Raises:
        FitError: If a state has fewer than two shots, a shot is not finite, or the two
            means coincide.

    """
    shots_0 = np.asarray(iq_0, dtype=np.complex128).ravel()
    shots_1 = np.asarray(iq_1, dtype=np.complex128).ravel()
    if shots_0.size < 2 or shots_1.size < 2:
        raise FitError("Need at least two shots of each state")
    if not (np.all(np.isfinite(shots_0)) and np.all(np.isfinite(shots_1))):
        raise FitError("IQ shots contain NaN or infinite values")
    mean_0, mean_1 = complex(shots_0.mean()), complex(shots_1.mean())
    separation = abs(mean_1 - mean_0)
    if separation == 0:
        raise FitError("The |0⟩ and |1⟩ means coincide; the states cannot be told apart")
    axis = (mean_1 - mean_0) / separation
    projected_0 = (shots_0 * np.conj(axis)).real
    projected_1 = (shots_1 * np.conj(axis)).real
    edges = np.sort(np.concatenate([projected_0, projected_1]))
    candidates = np.concatenate([[edges[0] - 1], (edges[1:] + edges[:-1]) / 2, [edges[-1] + 1]])
    p00 = np.searchsorted(np.sort(projected_0), candidates, side="right") / projected_0.size
    p11 = 1 - np.searchsorted(np.sort(projected_1), candidates, side="right") / projected_1.size
    best = int(np.argmax(p00 + p11))
    f0, f1 = float(p00[best]), float(p11[best])
    pooled = math.sqrt((float(projected_0.var(ddof=1)) + float(projected_1.var(ddof=1))) / 2)
    spread = float(projected_1.mean() - projected_0.mean())
    return IQClassification(
        axis=complex(axis),
        threshold=float(candidates[best]),
        mean_0=mean_0,
        mean_1=mean_1,
        confusion=np.array([[f0, 1 - f0], [1 - f1, f1]]),
        snr=abs(spread) / pooled if pooled > 0 else math.inf,
        projected_0=projected_0,
        projected_1=projected_1,
    )
