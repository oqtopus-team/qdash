"""Resonator spectroscopy: the laboneq-applications ``resonator_spectroscopy`` experiment."""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar, Final

import numpy as np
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
from qdash_laboneq.analysis.fitting import FitError, FitResult, fit_lorentzian
from qdash_laboneq.analysis.plotting import fit_figure
from qdash_laboneq.analysis.signal import magnitude
from qdash_laboneq.backend import ExperimentRequest
from qdash_laboneq.tasks import params
from qdash_laboneq.tasks.base import DEFAULT_COUNT, LabOneQTask

if TYPE_CHECKING:
    from qdash_laboneq.backend.qpu import QuantumElementView

_HZ_PER_GHZ: Final = 1e9


class CheckResonatorSpectroscopy(LabOneQTask):
    """Find the readout resonator with the native LabOne Q resonator spectroscopy."""

    name: str = "CheckResonatorSpectroscopy"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs the laboneq-applications resonator_spectroscopy experiment, sweeping the "
            "measure line around the quantum element's readout_resonator_frequency. It fits a "
            "Lorentzian dip to the magnitude of the acquired IQ signal and writes "
            "readout_frequency in GHz."
        ),
        when_to_use="Run it first on a new qubit, before any task that reads out the qubit.",
        prerequisites=(
            (
                "A TunableTransmonQubit for the qid in the serialized QPU, with drive, measure, "
                "and acquire signals wired in the device setup descriptor."
            ),
            "A readout_resonator_frequency and readout_lo_frequency in its parameters.",
        ),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "detuning_range": RunParameterSpec(
            unit=Unit.Hz,
            value_type="np.arange",
            default=(-5_000_000, 5_000_000, 100_000),
            description="Detuning from the baseline readout frequency as [start, stop, step]",
        ),
        "count": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=DEFAULT_COUNT,
            description="Averages per frequency",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.readout_frequency.with_description(
            "Center of the Lorentzian dip fitted to the resonator response"
        ),
    )

    @override
    def sweep_axis(self) -> str:
        return "frequency_hz"

    @override
    def build_request(self, uid: str, baseline: QuantumElementView) -> ExperimentRequest:
        """Center the sweep on the baseline readout frequency.

        Raises:
            ValueError: If the sweep or count is invalid or the baseline has no frequency.

        """
        center = self.native_or_baseline({}, baseline, "readout_resonator_frequency")
        return ExperimentRequest(
            experiment="resonator_spectroscopy",
            qubit=uid,
            sweep=center
            + self.increasing_points("detuning_range", self.run_sweep("detuning_range")),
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
        """Fit the dip and store the resonance, or reject a fit that cannot be trusted."""
        result = self.acquisition(run_result)
        frequencies = np.asarray(result.request.sweep)
        signal = np.abs(result.data)
        fit: FitResult | None = None
        problem: str | None
        try:
            signal = magnitude(result.data)
            fit = fit_lorentzian(frequencies, signal)
        except FitError as e:
            problem = f"the resonator response cannot be fitted: {e}"
        else:
            problem = self.check_fit(fit, "center")
            if problem is None and fit.params["amplitude"] >= 0:
                problem = "the fitted resonance is a peak, not the dip of a readout resonator"
        center_ghz = None if fit is None else fit.params["center"] / _HZ_PER_GHZ
        figure = fit_figure(
            title=self.title("Resonator spectroscopy", qid, result),
            x=frequencies,
            y=signal,
            x_title="Frequency (GHz)",
            y_title="|IQ| (a.u.)",
            fit=fit,
            x_scale=1 / _HZ_PER_GHZ,
            marker=center_ghz,
            marker_label="readout",
        )
        if problem is not None or fit is None or center_ghz is None:
            return self.reject_fit(qid, problem or "no fit", figure, result, fit)
        error = fit.errors["center"]
        return self.accept_fit(
            result,
            figure,
            fit,
            {
                params.readout_frequency: (
                    center_ghz,
                    None if error is None else error / _HZ_PER_GHZ,
                )
            },
        )
