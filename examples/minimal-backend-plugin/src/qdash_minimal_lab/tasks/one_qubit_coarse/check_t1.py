"""``CheckT1``: the energy relaxation time from an exponential decay.

The task builds its experiment explicitly: :func:`t1_experiment` describes the T1 sweep as an
:class:`~qdash_minimal_lab.backend.experiment.ExperimentRequest`, and ``CheckT1.run`` runs it through the
session's generic ``run``, as a new task does with its own request. It also shows the SDK
1.3.0 idioms: ``input_spec`` and ``output_spec`` built
with ``inputs`` and ``outputs`` from the backend's own ``ParameterDef`` registry in
:mod:`~qdash_minimal_lab.tasks.params`, and a ``run_spec`` with units; the typed accessors
``run_sweep``, ``run_int``, and ``input_float``; raw data saved as ``PreFitRawData`` by the
base task before the fit; and ``accept`` or ``reject`` with figures and quality metrics. The
fit uses only the standard library.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar, Final

from qdash.plugin_sdk import (
    FigureArtifact,
    InputParameterSpec,
    OutputParameterSpec,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
    inputs,
    outputs,
)
from typing_extensions import override

from qdash_minimal_lab.backend.experiment import ExperimentRequest
from qdash_minimal_lab.tasks import params
from qdash_minimal_lab.tasks.base import (
    MinimalLabTask,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from qdash.plugin_sdk import BaseBackend, PostProcessResult

    from qdash_minimal_lab.backend.config import (
        MinimalLabConfig,
    )

_FIT_GRID_POINTS: Final = 400
MIN_DELAY_POINTS: Final = 3


@dataclass(frozen=True)
class DecayFit:
    """A fit of ``amplitude * exp(-t / t1) + offset`` to a decay.

    Attributes:
        t1_us: The fitted relaxation time in μs, or ``None`` when the fit hit the edge of
            the searched range.
        amplitude: The fitted amplitude.
        offset: The fitted offset.
        r2: The coefficient of determination, 0 for a flat signal.
    """

    t1_us: float | None
    amplitude: float
    offset: float
    r2: float

    def model(self, delays_us: Sequence[float]) -> list[float]:
        """The fitted curve at ``delays_us``."""
        if self.t1_us is None:
            return [self.offset for _ in delays_us]
        t1 = self.t1_us
        return [self.amplitude * math.exp(-delay / t1) + self.offset for delay in delays_us]


def _linear_fit(x: Sequence[float], y: Sequence[float]) -> tuple[float, float, float]:
    """Least squares ``y = slope * x + intercept``; return slope, intercept, and the SSE."""
    n = len(x)
    mean_x = sum(x) / n
    mean_y = sum(y) / n
    sxx = sum((xi - mean_x) ** 2 for xi in x)
    slope = (
        0.0
        if sxx == 0
        else sum((xi - mean_x) * (yi - mean_y) for xi, yi in zip(x, y, strict=True)) / sxx
    )
    intercept = mean_y - slope * mean_x
    sse = sum((yi - slope * xi - intercept) ** 2 for xi, yi in zip(x, y, strict=True))
    return slope, intercept, sse


def fit_decay(delays_us: Sequence[float], signal: Sequence[float]) -> DecayFit:
    """Fit an exponential decay by a log-spaced search over T1, linear in the rest."""
    mean = sum(signal) / len(signal)
    total = sum((value - mean) ** 2 for value in signal)
    span = max(delays_us) - min(delays_us)
    if span <= 0 or total == 0:
        return DecayFit(t1_us=None, amplitude=0.0, offset=mean, r2=0.0)
    lowest = span / 100.0
    log_range = math.log(1000.0)
    best: tuple[int, float, float, float, float] | None = None
    for step in range(_FIT_GRID_POINTS):
        t1 = lowest * math.exp(log_range * step / (_FIT_GRID_POINTS - 1))
        basis = [math.exp(-delay / t1) for delay in delays_us]
        amplitude, offset, sse = _linear_fit(basis, signal)
        if amplitude > 0 and (best is None or sse < best[4]):
            best = (step, t1, amplitude, offset, sse)
    if best is None:
        return DecayFit(t1_us=None, amplitude=0.0, offset=mean, r2=0.0)
    step, t1, amplitude, offset, sse = best
    # A best fit at the edge of the searched range has no minimum: T1 is out of reach.
    at_edge = step in {0, _FIT_GRID_POINTS - 1}
    return DecayFit(
        t1_us=None if at_edge else t1,
        amplitude=amplitude,
        offset=offset,
        r2=max(0.0, 1.0 - sse / total),
    )


def t1_experiment(
    qid: str,
    *,
    delays_us: Sequence[float],
    shots: int,
    qubit_frequency_ghz: float,
) -> ExperimentRequest:
    """The T1 experiment on qubit ``qid``: a pi pulse at the qubit frequency, then each delay."""
    return ExperimentRequest(
        experiment="t1",
        qid=qid,
        axis="delay_us",
        sweep=tuple(delays_us),
        shots=shots,
        parameters={"qubit_frequency_ghz": qubit_frequency_ghz},
    )


def decay_figure(
    qid: str, delays_us: Sequence[float], signal: Sequence[float], fit: DecayFit
) -> FigureArtifact:
    """The measured decay and its fit, as Plotly JSON QDash saves without Plotly installed."""
    return FigureArtifact(
        plotly_json={
            "data": [
                {
                    "type": "scatter",
                    "mode": "markers",
                    "name": "data",
                    "x": list(delays_us),
                    "y": list(signal),
                },
                {
                    "type": "scatter",
                    "mode": "lines",
                    "name": "fit",
                    "x": list(delays_us),
                    "y": fit.model(delays_us),
                },
            ],
            "layout": {
                "title": {"text": f"Q{qid} T1"},
                "xaxis": {"title": {"text": "Delay (μs)"}},
                "yaxis": {"title": {"text": "Excited population"}},
            },
        }
    )


class CheckT1(MinimalLabTask):
    """Measure the energy relaxation time T1."""

    name: str = "CheckT1"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation | None] = TaskDocumentation(
        description="Sweeps the delay after a pi pulse and fits the exponential decay.",
        when_to_use="Run it after the qubit frequency and pi pulse are calibrated.",
    )
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = inputs(
        params.qubit_frequency.or_default(5.0),
    )
    run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
        "delays": RunParameterSpec(
            unit=Unit.us,
            value_type="np.linspace",
            default=(0.0, 200.0, 41),
            description="Delays after the pi pulse",
        ),
        "shots": RunParameterSpec(value_type="int", default=1024, description="Shots per delay"),
    }
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = outputs(
        params.t1,
    )

    @override
    def validate_run(self, config: MinimalLabConfig, qid: str) -> None:
        delays = self.run_sweep("delays")
        if len(delays) < MIN_DELAY_POINTS:
            raise ValueError(
                f"{self.name} needs at least {MIN_DELAY_POINTS} delays, got {len(delays)}"
            )
        if min(delays) < 0 or any(b <= a for a, b in itertools.pairwise(delays)):
            raise ValueError(f"{self.name} delays must be non-negative and increasing")
        if self.run_int("shots") <= 0:
            raise ValueError(f"{self.name} needs a positive number of shots")
        self.qubit_frequency_ghz()

    def qubit_frequency_ghz(self) -> float:
        """The resolved qubit frequency in GHz.

        Raises:
            ValueError: If it is missing or not positive.
        """
        frequency = self.input_float("qubit_frequency", unit=Unit.GHz)
        if frequency is None or frequency <= 0:
            raise ValueError(f"{self.name} needs a positive qubit_frequency, got {frequency!r}")
        return frequency

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        request = t1_experiment(
            qid,
            delays_us=self.run_sweep("delays"),
            shots=self.run_int("shots"),
            qubit_frequency_ghz=self.qubit_frequency_ghz(),
        )
        return RunResult(raw_result=self.session(backend).run(request))

    @override
    def postprocess(
        self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        acquisition = self.acquisition(run_result)
        delays, signal = acquisition.sweep, acquisition.signal
        fit = fit_decay(delays, signal)
        figure = decay_figure(qid, delays, signal, fit)
        metrics = {"r2": fit.r2}
        if fit.t1_us is None or self.r2_is_lower_than_threshold(fit.r2):
            return self.reject(
                f"T1 fit is poor (R² = {fit.r2:.3f}); widen the delay sweep or add shots",
                figures=[figure],
                quality_metrics=metrics,
            )
        t1 = round(fit.t1_us, 3)
        return self.accept(outputs={"t1": t1}, figures=[figure], quality_metrics=metrics)
