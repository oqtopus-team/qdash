"""Amplitude Rabi: the laboneq-applications ``amplitude_rabi`` experiment."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, ClassVar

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
from qdash_laboneq.analysis.fitting import FitError, FitResult, fit_cosine_rabi
from qdash_laboneq.analysis.plotting import fit_figure
from qdash_laboneq.analysis.signal import projected_signal
from qdash_laboneq.backend import ExperimentRequest
from qdash_laboneq.tasks import params
from qdash_laboneq.tasks.base import DEFAULT_COUNT, LabOneQTask

if TYPE_CHECKING:
    from qdash_laboneq.backend.qpu import QuantumElementView


def half_pi_amplitude(fit: FitResult) -> float:
    """Return the drive amplitude of a pi/2 rotation from a fitted Rabi oscillation.

    It is where the oscillation has turned half as far as at the pi amplitude, counted from the
    same phase, so it does not assume the oscillation starts at zero amplitude.
    """
    frequency = fit.params["frequency"]
    omega = 2 * math.pi * frequency
    phase = fit.params["phase"]
    target = math.pi if math.cos(phase) >= 0 else 0.0
    return ((target - math.pi / 2 - phase) / omega) % (1 / frequency)


class CheckRabi(LabOneQTask):
    """Calibrate the ge pi and pi/2 amplitudes with the native LabOne Q amplitude Rabi."""

    name: str = "CheckRabi"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs the laboneq-applications amplitude_rabi experiment, sweeping the amplitude "
            "of the ge drive pulse, with |g> and |e> calibration traces. It converts the "
            "acquired IQ into the excited-state population with the calibration traces, fits "
            "A·cos(2πfa + φ) + C, and writes pi_amplitude, hpi_amplitude, and rabi_amplitude "
            "as fractions of the drive output range."
        ),
        when_to_use="Run it once the qubit frequency is known, before the coherence tasks.",
        prerequisites=(
            "A TunableTransmonQubit for the qid with a ge drive pulse and readout.",
            "Optionally, qubit_frequency and readout_frequency stored by the spectroscopies.",
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.qubit_frequency.optional(),
        params.readout_frequency.optional(),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "amplitude_range": RunParameterSpec(
            unit=Unit.au,
            value_type="np.linspace",
            default=(0.0, 1.0, 41),
            description="Drive amplitudes, as fractions of the output range, as [start, stop, num]",
        ),
        "count": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=DEFAULT_COUNT,
            description="Averages per amplitude",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.pi_amplitude.with_description("Drive amplitude of a ge pi rotation"),
        params.hpi_amplitude.with_description("Drive amplitude of a ge pi/2 rotation"),
        params.rabi_amplitude.with_description(
            "Amplitude of the fitted oscillation of the excited-state population"
        ),
    )

    @override
    def sweep_axis(self) -> str:
        return "amplitude"

    @override
    def build_request(self, uid: str, baseline: QuantumElementView) -> ExperimentRequest:
        """Sweep the drive amplitude within the output range.

        Raises:
            ValueError: If an amplitude lies outside [0, 1], or the count or an input is
                invalid.

        """
        amplitudes = self.increasing_points("amplitude_range", self.run_sweep("amplitude_range"))
        if amplitudes[0] < 0 or amplitudes[-1] > 1:
            raise ValueError("amplitude_range must lie within [0, 1] of the drive output range")
        return ExperimentRequest(
            experiment="amplitude_rabi",
            qubit=uid,
            sweep=amplitudes,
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
        """Fit the oscillation and store the pi and pi/2 amplitudes, or reject the fit."""
        result = self.acquisition(run_result)
        amplitudes = np.asarray(result.request.sweep)
        signal, y_title = result.data.real, "IQ signal (a.u.)"
        fit: FitResult | None = None
        problem: str | None
        try:
            signal, y_title = projected_signal(result.data, result.cal_traces)
            fit = fit_cosine_rabi(amplitudes, signal)
        except FitError as e:
            problem = f"the Rabi oscillation cannot be fitted: {e}"
        else:
            problem = self.check_fit(fit, "frequency")
        pi = None if fit is None else fit.params["pi_scale"]
        figure = fit_figure(
            title=self.title("Amplitude Rabi", qid, result),
            x=amplitudes,
            y=signal,
            x_title="Drive amplitude (fraction of range)",
            y_title=y_title,
            fit=fit,
            marker=pi,
            marker_label="pi",
        )
        if problem is not None or fit is None or pi is None:
            return self.reject_fit(qid, problem or "no fit", figure, result, fit)
        if not 0 < pi <= min(float(amplitudes[-1]), 1.0):
            return self.reject_fit(
                qid,
                f"the pi amplitude {pi:.4f} lies beyond the swept amplitudes",
                figure,
                result,
                fit,
            )
        return self.accept_fit(
            result,
            figure,
            fit,
            {
                params.pi_amplitude: (pi, fit.errors["pi_scale"]),
                params.hpi_amplitude: half_pi_amplitude(fit),
                params.rabi_amplitude: (fit.params["amplitude"], fit.errors["amplitude"]),
            },
        )
