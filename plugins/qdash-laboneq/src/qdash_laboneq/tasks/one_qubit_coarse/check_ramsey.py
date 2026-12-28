"""Ramsey: the laboneq-applications ``ramsey`` experiment with a virtual detuning."""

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
from qdash_laboneq.analysis.fitting import (
    FitError,
    FitResult,
    fit_damped_cosine,
    oscillation_frequency_range,
)
from qdash_laboneq.analysis.plotting import fit_figure
from qdash_laboneq.analysis.signal import projected_signal
from qdash_laboneq.backend import ExperimentRequest
from qdash_laboneq.tasks import params
from qdash_laboneq.tasks.base import DEFAULT_COUNT, LabOneQTask

if TYPE_CHECKING:
    from qdash_laboneq.backend.qpu import QuantumElementView

_S_PER_NS: Final = 1e-9
_US_PER_S: Final = 1e6
_HZ_PER_MHZ: Final = 1e6
_HZ_PER_GHZ: Final = 1e9


class CheckRamsey(LabOneQTask):
    """Measure T2* and refine the qubit frequency with the native LabOne Q Ramsey."""

    name: str = "CheckRamsey"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs the laboneq-applications ramsey experiment: two ge pi/2 pulses separated by "
            "a swept delay, the second advanced in phase by the virtual detuning, with |g> and "
            "|e> calibration traces. It fits A·exp(-t/T)·cos(2πft + φ) + C to the excited-state "
            "population and writes t2_star (μs), the fringe frequency as ramsey_frequency (MHz), "
            "and qubit_frequency (GHz) as drive frequency + detuning - fringe, the "
            "laboneq-applications convention."
        ),
        when_to_use="Run it after CheckRabi to measure dephasing and refine the qubit frequency.",
        prerequisites=(
            "A TunableTransmonQubit for the qid with a calibrated ge pi/2 pulse and readout.",
            (
                "A detuning larger than the qubit's offset from the drive, and between a quarter "
                "period over the delay span and the Nyquist frequency of the mean delay step."
            ),
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.qubit_frequency.optional(),
        params.readout_frequency.optional(),
        params.hpi_amplitude.optional(),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "delay_range": RunParameterSpec(
            unit=Unit.ns,
            value_type="np.linspace",
            default=(0, 20_000, 101),
            description="Delay between the pi/2 pulses as [start, stop, num]",
        ),
        "detuning": RunParameterSpec(
            unit=Unit.Hz,
            value_type="float",
            default=1_000_000.0,
            description="Virtual detuning added through the phase of the second pi/2 pulse",
        ),
        "count": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=DEFAULT_COUNT,
            description="Averages per delay",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.t2_star.with_description("Decay time of the fitted Ramsey fringe"),
        params.ramsey_frequency.with_description("Frequency of the fitted Ramsey fringe"),
        params.qubit_frequency.with_description(
            "Drive frequency + detuning - fringe frequency, refined by the Ramsey fringe"
        ),
    )

    @override
    def sweep_axis(self) -> str:
        return "delay_s"

    @override
    def build_request(self, uid: str, baseline: QuantumElementView) -> ExperimentRequest:
        """Convert the delays to seconds and check the detuning resolves on the delay grid.

        Raises:
            ValueError: If a delay is negative, the detuning lies outside the frequencies the
                fringe fit resolves on the delay grid, or the count or an input is invalid.

        """
        delays = self.increasing_points("delay_range", self.run_sweep("delay_range")) * _S_PER_NS
        detuning = self.run_float("detuning")
        if delays[0] < 0:
            raise ValueError("delay_range must not be negative")
        # The fringe fit searches this range; on a nonuniform grid its upper end is set by
        # the mean delay step, not the smallest one.
        lowest, highest = oscillation_frequency_range(delays)
        if not lowest < detuning < highest:
            raise ValueError(
                f"detuning must lie between {lowest:.0f} Hz (a quarter period over the delays) "
                f"and {highest:.0f} Hz (the Nyquist frequency of the mean delay step), the "
                "range the fringe fit resolves"
            )
        temporary = self.temporary_parameters()
        drive = self.native_or_baseline(temporary, baseline, "resonance_frequency_ge")
        return ExperimentRequest(
            experiment="ramsey",
            qubit=uid,
            sweep=delays,
            temporary_parameters=temporary,
            options={
                "count": self.positive_count("count", self.run_int("count")),
                "detuning": detuning,
                "drive_frequency": drive,
            },
        )

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        laboneq, request = self._request(backend, qid)
        return RunResult(raw_result=laboneq.run_experiment(request))

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        """Fit the fringe and store T2* and the refined frequency, or reject the fit."""
        result = self.acquisition(run_result)
        delays = np.asarray(result.request.sweep)
        signal, y_title = result.data.real, "IQ signal (a.u.)"
        fit: FitResult | None = None
        problem: str | None
        try:
            signal, y_title = projected_signal(result.data, result.cal_traces)
            fit = fit_damped_cosine(delays, signal)
        except FitError as e:
            problem = f"the Ramsey fringe cannot be fitted: {e}"
        else:
            problem = self.check_fit(fit, "frequency") or self.check_fit(fit, "tau")
        t2_star_us = None if fit is None else fit.params["tau"] * _US_PER_S
        figure = fit_figure(
            title=self.title("Ramsey", qid, result),
            x=delays,
            y=signal,
            x_title="Delay (μs)",
            y_title=y_title,
            fit=fit,
            x_scale=_US_PER_S,
        )
        if problem is not None or fit is None or t2_star_us is None:
            return self.reject_fit(qid, problem or "no fit", figure, result, fit)
        fringe = fit.params["frequency"]
        detuning = float(result.request.options["detuning"])
        drive = float(result.request.options["drive_frequency"])
        tau_error = fit.errors["tau"]
        frequency_error = fit.errors["frequency"]
        return self.accept_fit(
            result,
            figure,
            fit,
            {
                params.t2_star: (t2_star_us, None if tau_error is None else tau_error * _US_PER_S),
                params.ramsey_frequency: (
                    fringe / _HZ_PER_MHZ,
                    None if frequency_error is None else frequency_error / _HZ_PER_MHZ,
                ),
                params.qubit_frequency: (
                    (drive + detuning - fringe) / _HZ_PER_GHZ,
                    None if frequency_error is None else frequency_error / _HZ_PER_GHZ,
                ),
            },
        )
