from __future__ import annotations

from typing import ClassVar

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
from qdash_qm.experiments import ResonatorSpectroscopyExperiment
from qdash_qm.fitting import FitError, FitResult, fit_lorentzian
from qdash_qm.tasks import params
from qdash_qm.tasks.base import QMTask, fit_figure

_HZ_PER_GHZ = 1e9


class CheckResonatorSpectroscopy(QMTask):
    """Find the readout resonator frequency with a native QUA frequency sweep."""

    name: str = "CheckResonatorSpectroscopy"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs a QUA program that sweeps the QuAM readout pulse's intermediate frequency "
            "around the resonator's configured frequency, averaging on the controller. It "
            "fits a Lorentzian to the IQ magnitude and writes the resonance as "
            "readout_frequency in GHz."
        ),
        when_to_use=(
            "Run it first on a new qubit, or whenever the readout resonator may have moved."
        ),
        prerequisites=(
            "A QuAM qubit for the qid with xy and resonator channels.",
            "A readout operation on the resonator with an RF frequency near the resonance.",
        ),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "detuning_range": RunParameterSpec(
            unit=Unit.Hz,
            value_type="np.arange",
            default=(-5_000_000, 5_000_000, 100_000),
            description="Offset from the resonator's configured frequency as [start, stop, step]",
        ),
        "n_avg": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=1_000,
            description="Repetitions averaged on the controller per frequency",
        ),
        "relaxation_ns": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=10_000,
            description="Wait after each readout for the resonator to ring down",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.readout_frequency.with_description(
            "Resonance fitted with a Lorentzian to the IQ magnitude"
        ),
    )

    @override
    def build_experiment(self, qubit: str) -> ResonatorSpectroscopyExperiment:
        return ResonatorSpectroscopyExperiment(
            qubit=qubit,
            detunings_hz=self.run_sweep("detuning_range"),
            n_avg=self.run_int("n_avg"),
            relaxation_ns=self.run_int("relaxation_ns"),
        )

    @override
    def postprocess(
        self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        """Fit the resonance and store its frequency, or reject an untrustworthy fit."""
        result = self.experiment_result(run_result)
        frequency_hz = result.axes["frequency_hz"]
        magnitude = np.abs(result.iq)
        fit: FitResult | None = None
        problem: str | None
        try:
            fit = fit_lorentzian(frequency_hz, magnitude)
        except FitError as e:
            problem = f"the spectroscopy data cannot be fitted: {e}"
        else:
            problem = self.check_fit(fit, "center")
        center_ghz = None if fit is None else fit.params["center"] / _HZ_PER_GHZ
        figure = fit_figure(
            title=f"Resonator spectroscopy {qid} ({result.experiment.qubit})",
            x=frequency_hz,
            y=magnitude,
            x_title="Readout frequency (GHz)",
            y_title="|IQ| (a.u.)",
            fit=fit,
            x_scale=1 / _HZ_PER_GHZ,
            marker=center_ghz,
            marker_label="readout_frequency",
        )
        if problem is not None or fit is None or center_ghz is None:
            return self.reject(qid, problem or "no fit", figure)
        if center_ghz <= 0:
            return self.reject(
                qid, f"the fitted resonance {center_ghz} GHz is not positive", figure
            )
        error = fit.errors["center"]
        self.output_parameters["readout_frequency"].value = center_ghz
        self.output_parameters["readout_frequency"].error = (
            None if error is None else error / _HZ_PER_GHZ
        )
        return PostProcessResult(
            output_parameters=self.attach_execution_id(execution_id), figures=[figure]
        )
