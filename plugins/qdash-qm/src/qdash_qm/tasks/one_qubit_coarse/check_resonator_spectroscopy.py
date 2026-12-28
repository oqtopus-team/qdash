"""Resonator spectroscopy: a readout pulse swept in frequency, as a native QUA program."""

from __future__ import annotations

from typing import Any, ClassVar, Final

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
from qdash_qm.analysis.fitting import FitError, FitResult, fit_lorentzian
from qdash_qm.analysis.plotting import fit_figure
from qdash_qm.backend import BuiltProgram, ProgramBuilder, QuaProgramRequest, QuaProgramResult
from qdash_qm.tasks import params
from qdash_qm.tasks.base import (
    QMTask,
    check_count,
    check_intermediate_frequency,
    check_sweep,
    check_wait_ns,
    fit_quality,
    rf_frequency_hz,
)
from qdash_qm.tasks.qua_compat import declare_output_stream, settle_after_readout

PROGRAM_NAME: Final = "qm.qua.resonator_spectroscopy"
_HZ_PER_GHZ: Final = 1e9


def resonator_spectroscopy_program(
    *,
    detunings_hz: tuple[int, ...],
    n_avg: int,
    relaxation_ns: int,
    readout_operation: str = "readout",
) -> ProgramBuilder:
    """Return the builder of the resonator spectroscopy program for the given sweep.

    The builder steps the resonator channel's intermediate frequency through its configured
    value plus each detuning, measuring with the QuAM readout operation, and averages in real
    time on the controller. It records the channel's RF and intermediate frequencies, from
    which the task computes the absolute readout frequency of each point.

    Raises:
        ValueError: When building, if a swept intermediate frequency leaves the OPX range or
            the channel reports no RF frequency.

    """
    points = len(detunings_hz)

    def build(qubit: Any) -> BuiltProgram:
        resonator = qubit.resonator
        center_if = int(resonator.intermediate_frequency)
        rf = rf_frequency_hz(resonator)
        frequencies = [center_if + d for d in detunings_hz]
        for frequency in (frequencies[0], frequencies[-1]):
            check_intermediate_frequency(str(resonator.name), frequency)
        from qm.qua import (
            declare,
            fixed,
            for_,
            for_each_,
            program,
            save,
            stream_processing,
        )

        with program() as prog:
            n = declare(int)
            frequency = declare(int)
            i = declare(fixed)
            q = declare(fixed)
            i_stream = declare_output_stream()
            q_stream = declare_output_stream()
            with for_(n, 0, n < n_avg, n + 1), for_each_(frequency, frequencies):
                resonator.update_frequency(frequency)
                resonator.measure(readout_operation, qua_vars=(i, q))
                save(i, i_stream)
                save(q, q_stream)
                settle_after_readout(qubit.xy, resonator, relaxation_ns)
            with stream_processing():
                i_stream.buffer(points).average().save("I")
                q_stream.buffer(points).average().save("Q")
        return BuiltProgram(
            program=prog,
            metadata={
                "resonator_rf_frequency_hz": rf,
                "resonator_intermediate_frequency_hz": center_if,
            },
        )

    return build


def frequency_axis_hz(result: QuaProgramResult) -> np.ndarray:
    """Return the absolute readout frequency of each point, in Hz.

    Raises:
        ValueError: If the result does not record the resonator's RF frequency.

    """
    rf = result.metadata.get("resonator_rf_frequency_hz")
    if isinstance(rf, bool) or not isinstance(rf, (int, float)) or not np.isfinite(rf):
        raise ValueError(f"{result.request.name} recorded no resonator RF frequency")
    return float(rf) + np.asarray(result.request.axes["detuning_hz"], dtype=np.float64)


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
    def build_request(self, qubit: str) -> QuaProgramRequest:
        """Validate the sweep and return the resonator spectroscopy request.

        Raises:
            ValueError: If the sweep is not strictly increasing integers or a count is invalid.

        """
        detunings_hz = check_sweep("detuning_range", self.run_int_sweep("detuning_range"))
        n_avg = check_count("n_avg", self.run_int("n_avg"))
        relaxation_ns = check_wait_ns("relaxation_ns", self.run_int("relaxation_ns"))
        return QuaProgramRequest(
            name=PROGRAM_NAME,
            qubit=qubit,
            build=resonator_spectroscopy_program(
                detunings_hz=detunings_hz, n_avg=n_avg, relaxation_ns=relaxation_ns
            ),
            axes={"detuning_hz": np.asarray(detunings_hz, dtype=np.float64)},
            parameters={"n_avg": n_avg, "relaxation_ns": relaxation_ns},
        )

    @override
    def raw_axes(self, result: QuaProgramResult) -> dict[str, np.ndarray]:
        """Save the absolute readout frequency next to the detuning."""
        return {**super().raw_axes(result), "frequency_hz": frequency_axis_hz(result)}

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        qm_backend = self.qm_backend(backend)
        request = self.build_request(qm_backend.resolve_qubit(qid))
        return RunResult(raw_result=qm_backend.run_qua_program(request))

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        """Fit the resonance and store its frequency, or reject an untrustworthy fit."""
        result = self.program_result(run_result)
        frequency_hz = frequency_axis_hz(result)
        magnitude = np.abs(result.iq())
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
            title=f"Resonator spectroscopy {qid} ({result.request.qubit})",
            x=frequency_hz,
            y=magnitude,
            x_title="Readout frequency (GHz)",
            y_title="|IQ| (a.u.)",
            fit=fit,
            x_scale=1 / _HZ_PER_GHZ,
            marker=center_ghz,
            marker_label="readout_frequency",
        )
        quality = fit_quality(fit)
        if problem is not None or fit is None or center_ghz is None:
            return self.reject(
                self.rejection(qid, problem or "no fit"), figures=[figure], quality_metrics=quality
            )
        if center_ghz <= 0:
            return self.reject(
                self.rejection(qid, f"the fitted resonance {center_ghz} GHz is not positive"),
                figures=[figure],
                quality_metrics=quality,
            )
        error = fit.errors["center"]
        return self.accept(
            outputs={
                params.readout_frequency: (
                    center_ghz,
                    None if error is None else error / _HZ_PER_GHZ,
                )
            },
            figures=[figure],
            quality_metrics=quality,
        )
