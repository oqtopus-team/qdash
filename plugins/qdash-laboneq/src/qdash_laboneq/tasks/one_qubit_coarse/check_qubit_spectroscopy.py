"""Qubit spectroscopy: the laboneq-applications ``qubit_spectroscopy`` experiment."""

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
from qdash_laboneq.analysis.fitting import FitError, FitResult, fit_lorentzian
from qdash_laboneq.analysis.plotting import fit_figure
from qdash_laboneq.analysis.signal import projected_signal
from qdash_laboneq.backend import ExperimentRequest
from qdash_laboneq.tasks import params
from qdash_laboneq.tasks.base import DEFAULT_COUNT, LabOneQTask

if TYPE_CHECKING:
    from qdash_laboneq.backend.qpu import QuantumElementView

_HZ_PER_GHZ: Final = 1e9


class CheckQubitSpectroscopy(LabOneQTask):
    """Find the qubit's ge transition with the native LabOne Q qubit spectroscopy."""

    name: str = "CheckQubitSpectroscopy"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs the laboneq-applications qubit_spectroscopy experiment, sweeping the drive "
            "line around the quantum element's resonance_frequency_ge with its spectroscopy "
            "pulse. It projects the acquired IQ onto its principal axis, fits a Lorentzian, "
            "and writes qubit_frequency in GHz. A stored readout_frequency moves the readout "
            "there for this experiment only."
        ),
        when_to_use="Run it after CheckResonatorSpectroscopy to locate the qubit.",
        prerequisites=(
            (
                "A TunableTransmonQubit for the qid with a resonance_frequency_ge, a "
                "drive_lo_frequency, and spectroscopy pulse parameters."
            ),
            "Optionally, readout_frequency stored by CheckResonatorSpectroscopy.",
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.readout_frequency.optional(),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "detuning_range": RunParameterSpec(
            unit=Unit.Hz,
            value_type="np.arange",
            default=(-5_000_000, 5_000_000, 100_000),
            description="Detuning from the baseline qubit frequency as [start, stop, step]",
        ),
        "count": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=DEFAULT_COUNT,
            description="Averages per frequency",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.qubit_frequency.with_description("Center of the fitted qubit spectroscopy line"),
    )

    @override
    def sweep_axis(self) -> str:
        return "frequency_hz"

    @override
    def build_request(self, uid: str, baseline: QuantumElementView) -> ExperimentRequest:
        """Center the sweep on the baseline qubit frequency.

        Raises:
            ValueError: If the sweep, count, or an input is invalid.

        """
        temporary = self.temporary_parameters()
        center = self.native_or_baseline({}, baseline, "resonance_frequency_ge")
        return ExperimentRequest(
            experiment="qubit_spectroscopy",
            qubit=uid,
            sweep=center
            + self.increasing_points("detuning_range", self.run_sweep("detuning_range")),
            temporary_parameters=temporary,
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
        """Fit the line and store the qubit frequency, or reject an untrustworthy fit."""
        result = self.acquisition(run_result)
        frequencies = np.asarray(result.request.sweep)
        signal, y_title = result.data.real, "IQ signal (a.u.)"
        fit: FitResult | None = None
        problem: str | None
        try:
            signal, y_title = projected_signal(result.data, result.cal_traces)
            fit = fit_lorentzian(frequencies, signal)
        except FitError as e:
            problem = f"the qubit line cannot be fitted: {e}"
        else:
            problem = self.check_fit(fit, "center")
        center_ghz = None if fit is None else fit.params["center"] / _HZ_PER_GHZ
        figure = fit_figure(
            title=self.title("Qubit spectroscopy", qid, result),
            x=frequencies,
            y=signal,
            x_title="Drive frequency (GHz)",
            y_title=y_title,
            fit=fit,
            x_scale=1 / _HZ_PER_GHZ,
            marker=center_ghz,
            marker_label="qubit",
        )
        if problem is not None or fit is None or center_ghz is None:
            return self.reject_fit(qid, problem or "no fit", figure, result, fit)
        error = fit.errors["center"]
        return self.accept_fit(
            result,
            figure,
            fit,
            {params.qubit_frequency: (center_ghz, None if error is None else error / _HZ_PER_GHZ)},
        )
