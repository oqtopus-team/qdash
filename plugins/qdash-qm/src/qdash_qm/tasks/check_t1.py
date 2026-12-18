from __future__ import annotations

from typing import ClassVar

from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    OutputParameterSpec,
    PostProcessResult,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
    outputs,
)
from qdash_qm.experiments import T1Experiment
from qdash_qm.fitting import FitError, FitResult, fit_exponential_decay, project_iq
from qdash_qm.tasks import params
from qdash_qm.tasks.base import QMTask, fit_figure

_NS_PER_US = 1_000.0


class CheckT1(QMTask):
    """Measure the energy relaxation time with a native QUA T1 program."""

    name: str = "CheckT1"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs a QUA program that plays the QuAM x180 pulse on the qubit, waits a swept "
            "delay, and reads out, averaging on the controller. It projects the averaged IQ "
            "onto its principal axis, fits an exponential decay, and writes T1 in "
            "microseconds."
        ),
        when_to_use=(
            "Run it once the QuAM state holds a calibrated x180 pulse and readout, to "
            "characterize or track T1."
        ),
        prerequisites=(
            "A QuAM qubit for the qid with xy and resonator channels.",
            "An x180 operation on the xy channel and a readout operation on the resonator.",
        ),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "delay_range": RunParameterSpec(
            unit=Unit.ns,
            value_type="np.arange",
            default=(16, 200_000, 4_000),
            description="Delay between the pi pulse and the readout as [start, stop, step]",
        ),
        "n_avg": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=500,
            description="Repetitions averaged on the controller per delay",
        ),
        "relaxation_ns": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=500_000,
            description="Wait after each readout for the qubit to relax",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.t1.with_description("T1 fitted from the decay of the projected IQ signal"),
    )

    @override
    def build_experiment(self, qubit: str) -> T1Experiment:
        return T1Experiment(
            qubit=qubit,
            delays_ns=self.run_sweep("delay_range"),
            n_avg=self.run_int("n_avg"),
            relaxation_ns=self.run_int("relaxation_ns"),
        )

    @override
    def postprocess(
        self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        """Fit the decay and store T1, or reject a fit that cannot be trusted."""
        result = self.experiment_result(run_result)
        delays_ns = result.axes["delay_ns"]
        fit: FitResult | None = None
        signal = result.iq.real
        problem: str | None
        try:
            signal = project_iq(result.iq)
            fit = fit_exponential_decay(delays_ns, signal)
        except FitError as e:
            problem = f"the T1 data cannot be fitted: {e}"
        else:
            problem = self.check_fit(fit, "tau")
        t1_us = None if fit is None else fit.params["tau"] / _NS_PER_US
        figure = fit_figure(
            title=f"T1 {qid} ({result.experiment.qubit})",
            x=delays_ns,
            y=signal,
            x_title="Delay (μs)",
            y_title="Projected IQ signal (a.u.)",
            fit=fit,
            x_scale=1 / _NS_PER_US,
            marker=t1_us,
            marker_label="T1",
        )
        if problem is not None or fit is None or t1_us is None:
            return self.reject(qid, problem or "no fit", figure)
        if t1_us <= 0:
            return self.reject(qid, f"the fitted T1 {t1_us} μs is not positive", figure)
        error = fit.errors["tau"]
        self.output_parameters["t1"].value = t1_us
        self.output_parameters["t1"].error = None if error is None else error / _NS_PER_US
        return PostProcessResult(
            output_parameters=self.attach_execution_id(execution_id), figures=[figure]
        )
