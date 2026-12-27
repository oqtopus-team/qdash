"""T1: the laboneq-applications ``lifetime_measurement`` experiment."""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar, Final

import numpy as np
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
    inputs,
    outputs,
)
from qdash_laboneq.analysis.fitting import FitError, FitResult, fit_exponential_decay
from qdash_laboneq.analysis.plotting import fit_figure
from qdash_laboneq.analysis.signal import projected_signal
from qdash_laboneq.backend import ExperimentRequest
from qdash_laboneq.tasks import params
from qdash_laboneq.tasks.base import DEFAULT_COUNT, LabOneQTask

if TYPE_CHECKING:
    from qdash_laboneq.backend.qpu import QuantumElementView

_S_PER_NS: Final = 1e-9
_US_PER_S: Final = 1e6


class CheckT1(LabOneQTask):
    """Measure the energy relaxation time with the native LabOne Q lifetime measurement."""

    name: str = "CheckT1"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs the laboneq-applications lifetime_measurement experiment: a ge pi pulse, a "
            "swept delay, and readout, with |g> and |e> calibration traces. It fits an "
            "exponential decay to the excited-state population and writes T1 in microseconds. "
            "Stored qubit_frequency, readout_frequency, and pi_amplitude override the QPU "
            "baseline for this experiment only."
        ),
        when_to_use="Run it once CheckRabi has calibrated the pi amplitude.",
        prerequisites=(
            "A TunableTransmonQubit for the qid with a calibrated ge pi pulse and readout.",
            "Optionally, values stored by the spectroscopies and CheckRabi.",
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.qubit_frequency.optional(),
        params.readout_frequency.optional(),
        params.pi_amplitude.optional(),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "delay_range": RunParameterSpec(
            unit=Unit.ns,
            value_type="np.linspace",
            default=(0, 120_000, 61),
            description="Delay between the pi pulse and the readout as [start, stop, num]",
        ),
        "count": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=DEFAULT_COUNT,
            description="Averages per delay",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.t1.with_description("T1 fitted from the decay of the excited-state population"),
    )

    @override
    def sweep_axis(self) -> str:
        return "delay_s"

    @override
    def build_request(self, uid: str, baseline: QuantumElementView) -> ExperimentRequest:
        """Convert the delays to seconds.

        Raises:
            ValueError: If a delay is negative, or the count or an input is invalid.

        """
        delays_ns = self.increasing_points("delay_range", self.run_sweep("delay_range"))
        if delays_ns[0] < 0:
            raise ValueError("delay_range must not be negative")
        return ExperimentRequest(
            experiment="lifetime_measurement",
            qubit=uid,
            sweep=delays_ns * _S_PER_NS,
            temporary_parameters=self.temporary_parameters(),
            options={"count": self.positive_count("count", self.run_int("count"))},
        )

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        laboneq, request = self._request(backend, qid)
        return RunResult(raw_result=laboneq.run_experiment(request))

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        """Fit the decay and store T1, or reject a fit that cannot be trusted."""
        result = self.acquisition(run_result)
        delays = np.asarray(result.request.sweep)
        signal, y_title = result.data.real, "IQ signal (a.u.)"
        fit: FitResult | None = None
        problem: str | None
        try:
            signal, y_title = projected_signal(result.data, result.cal_traces)
            fit = fit_exponential_decay(delays, signal)
        except FitError as e:
            problem = f"the T1 data cannot be fitted: {e}"
        else:
            problem = self.check_fit(fit, "tau")
        t1_us = None if fit is None else fit.params["tau"] * _US_PER_S
        figure = fit_figure(
            title=self.title("T1", qid, result),
            x=delays,
            y=signal,
            x_title="Delay (μs)",
            y_title=y_title,
            fit=fit,
            x_scale=_US_PER_S,
            marker=t1_us,
            marker_label="T1",
        )
        if problem is not None or fit is None or t1_us is None:
            return self.reject_fit(qid, problem or "no fit", figure, result, fit)
        if t1_us <= 0:
            return self.reject_fit(
                qid, f"the fitted T1 {t1_us} μs is not positive", figure, result, fit
            )
        error = fit.errors["tau"]
        return self.accept_fit(
            result, figure, fit, {params.t1: (t1_us, None if error is None else error * _US_PER_S)}
        )
