"""NumPy-only fits for the ``qm`` tasks, with R² and standard errors.

Each model is linear in its amplitude and offset and nonlinear in one or two shape
parameters, so the fits search the shape parameters on a grid, solve the linear part in
closed form at every grid point (variable projection), and refine around the best point.
This needs no SciPy and has no starting-guess sensitivity. The errors come from the
linearized covariance at the optimum.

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


def _errors(jacobian: np.ndarray, rss: float, names: tuple[str, ...]) -> Mapping[str, float | None]:
    unknown: dict[str, float | None] = dict(zip(names, repeat(None), strict=False))
    dof = jacobian.shape[0] - jacobian.shape[1]
    if dof <= 0:
        return unknown
    try:
        covariance = np.linalg.inv(jacobian.T @ jacobian) * (rss / dof)
    except np.linalg.LinAlgError:
        return unknown
    variances = np.diag(covariance)
    return {
        name: math.sqrt(v) if math.isfinite(v) and v >= 0 else None
        for name, v in zip(names, variances, strict=True)
    }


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
