"""Report a Qubex task's fit R² from ``postprocess`` as a quality metric.

A Qubex task's ``run`` returns only the Qubex result. A task whose fit has an R² reads it
back from that result in ``postprocess`` with ``fit_r2`` and reports it as
``PostProcessResult.quality_metrics["r2"]``, which QDash judges against the task's
``r2_threshold``. :func:`reports_fit_r2` adds the metric to every result the decorated
``postprocess`` returns, so a single run, a batch qid, and a MUX member report it alike.
"""

from __future__ import annotations

import functools
import math
import numbers
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any, TypeVar, cast

import numpy as np

from qdash.plugin_sdk import PostProcessResult, RunResult, r2_quality_metrics

if TYPE_CHECKING:
    from qdash_qubex.backend import QubexBackend
    from qdash_qubex.tasks.base import QubexTask

__all__ = [
    "best_r2",
    "mean_r2",
    "optional_r2",
    "reports_fit_r2",
    "weakest_r2",
    "with_fit_r2",
]

# Bound to the decorated method itself so its exact signature, keyword parameters included,
# survives the decorator for protocol checks.
_PostprocessT = TypeVar("_PostprocessT", bound=Callable[..., PostProcessResult])


def _is_bool_like(value: object) -> bool:
    return isinstance(value, (bool, np.bool_))


def optional_r2(value: Any) -> float | None:
    """An R² a Qubex result reports, as a float, or ``None`` when it reports none.

    Only a real number is an R². A bool (Python or NumPy) or any other value becomes NaN,
    so it is refused rather than read as ``1.0``, a perfect fit. Every R² a task reads from
    a Qubex result goes through here before it is compared or aggregated.
    """
    if value is None:
        return None
    if _is_bool_like(value) or not isinstance(value, numbers.Real):
        return math.nan
    return float(value)


def _reported(values: Iterable[Any]) -> list[float]:
    return [r2 for r2 in map(optional_r2, values) if r2 is not None]


def best_r2(values: Iterable[Any]) -> float | None:
    """The highest finite R² of ``values``, for a task that keeps its best fit.

    NaN when R² is reported but none of it is finite, so the result is refused; ``None``
    when no R² is reported.
    """
    reported = _reported(values)
    finite = [r2 for r2 in reported if math.isfinite(r2)]
    if finite:
        return max(finite)
    return math.nan if reported else None


def weakest_r2(values: Iterable[Any]) -> float | None:
    """The lowest R² of ``values``, for a task that needs every fit to hold.

    ``None`` when any R² is missing and NaN when any is not finite.
    """
    r2_values = [optional_r2(value) for value in values]
    if not r2_values or any(r2 is None for r2 in r2_values):
        return None
    reported = [r2 for r2 in r2_values if r2 is not None]
    if not all(math.isfinite(r2) for r2 in reported):
        return math.nan
    return min(reported)


def mean_r2(values: Iterable[Any]) -> float | None:
    """The mean R² of repeated fits; ``None`` when there are none, NaN when any is invalid."""
    r2_values = [optional_r2(value) for value in values]
    if not r2_values:
        return None
    if any(r2 is None or not math.isfinite(r2) for r2 in r2_values):
        return math.nan
    return math.fsum(r2 for r2 in r2_values if r2 is not None) / len(r2_values)


def with_fit_r2(task: QubexTask, result: PostProcessResult, r2: float | None) -> PostProcessResult:
    """``result`` reporting ``r2`` as its ``"r2"`` quality metric.

    A finite R² is added to ``quality_metrics``, also on a rejected result, and QDash
    judges it against ``r2_threshold``. A missing or non-finite R² is no metric: it
    rejects an accepted result instead, so a fit without a usable R² is never stored.
    A result the task rejected keeps its own reason.
    """
    metrics = r2_quality_metrics(r2)
    if metrics:
        return result.model_copy(update={"quality_metrics": {**result.quality_metrics, **metrics}})
    if bool(result.validation_error):
        return result
    problem = "is missing" if r2 is None else f"is not finite: {r2!r}"
    return result.model_copy(update={"validation_error": f"{task.name} R² value {problem}"})


def reports_fit_r2(postprocess: _PostprocessT) -> _PostprocessT:
    """Decorate a task's ``postprocess`` to report the task's ``fit_r2`` of the raw result.

    See :func:`with_fit_r2`. When the result is already rejected and its raw result holds
    no R² for ``qid``, the rejection is returned as is.
    """

    @functools.wraps(postprocess)
    def wrapper(
        task: QubexTask, backend: QubexBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        result = postprocess(task, backend, qid, run_result)
        try:
            r2 = task.fit_r2(backend, qid, run_result.raw_result)
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            if bool(result.validation_error):
                return result
            raise
        return with_fit_r2(task, result, r2)

    return cast("_PostprocessT", wrapper)
