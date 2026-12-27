"""Resonator spectroscopy: readout swept in frequency around the element's readout clock."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar, Final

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
from qdash_qblox.analysis.fitting import FitError, FitResult, fit_lorentzian
from qdash_qblox.analysis.plotting import fit_figure
from qdash_qblox.backend import ScheduleBuilder, ScheduleRequest
from qdash_qblox.tasks import params
from qdash_qblox.tasks.base import QbloxTask, check_count, check_uniform_sweep
from qdash_qblox.tasks.schedules import Sweep, averaged_sweep, clock_name

if TYPE_CHECKING:
    from qdash_qblox.backend import MeasurementResult, NativeConfig

PROGRAM_NAME: Final = "qblox.resonator_spectroscopy"
_HZ_PER_GHZ: Final = 1e9


def resonator_spectroscopy_schedule(
    *, frequencies_hz: tuple[float, ...], repetitions: int
) -> ScheduleBuilder:
    """Return the builder of the resonator spectroscopy schedule.

    Each point sets the element's readout clock to the swept frequency, resets the qubit, and
    measures with the element's own readout pulse and integration settings.
    """

    def body(qs: Any, element: Any, frequency: Any) -> list[Any]:
        return [
            qs.SetClockFrequency(clock=clock_name(element, "ro"), frequency=frequency),
            qs.Reset(element.name),
        ]

    return averaged_sweep(
        PROGRAM_NAME,
        repetitions=repetitions,
        sweep=Sweep(
            frequencies_hz[0], frequencies_hz[-1], len(frequencies_hz), "FREQUENCY", "frequency"
        ),
        clocks=(),
        body=body,
    )


def frequency_axis_hz(result: MeasurementResult) -> np.ndarray:
    """Return the absolute readout frequency of each point of a spectroscopy result."""
    center = result.request.inputs.get("readout_frequency_hz")
    if center is None:
        raise ValueError("The spectroscopy request records no readout frequency")
    return np.asarray(result.request.axes["detuning_hz"]) + center


class CheckResonatorSpectroscopy(QbloxTask):
    """Find the readout resonator frequency with a native Qblox spectroscopy schedule."""

    name: str = "CheckResonatorSpectroscopy"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs a Qblox Scheduler schedule that sweeps the element's readout clock around "
            "its configured clock_freqs.readout and measures with the element's readout "
            "pulse. It fits a Lorentzian to the averaged |S21| and writes the resonance as "
            "readout_frequency in GHz."
        ),
        when_to_use="Run it first on a new qubit, or when the readout drifts.",
        prerequisites=(
            "A device element for the qid with clock_freqs.readout and measure settings.",
            "The element's readout port wired in the hardware configuration.",
        ),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "detuning_range": RunParameterSpec(
            unit=Unit.Hz,
            value_type="np.linspace",
            default=(-4_000_000.0, 4_000_000.0, 161),
            description="Offset from the element's readout clock as [start, stop, num]",
        ),
        "repetitions": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=1024,
            description="Repetitions averaged per frequency",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.readout_frequency.with_description("Readout resonator frequency fitted from |S21|"),
    )

    @override
    def build_request(self, element: str, config: NativeConfig) -> ScheduleRequest:
        """Validate the sweep and return the spectroscopy request.

        Raises:
            ValueError: If the sweep is not evenly spaced or the count is invalid.

        """
        detunings = check_uniform_sweep("detuning_range", self.run_sweep("detuning_range"))
        repetitions = check_count("repetitions", self.run_int("repetitions"))
        center = self.element_hz(config, element, "readout")
        frequencies = tuple(center + d for d in detunings)
        if frequencies[0] <= 0:
            raise ValueError("detuning_range reaches a non-positive readout frequency")
        return ScheduleRequest(
            name=PROGRAM_NAME,
            element=element,
            build=resonator_spectroscopy_schedule(
                frequencies_hz=frequencies, repetitions=repetitions
            ),
            axes={"detuning_hz": np.asarray(detunings)},
            parameters={"repetitions": repetitions},
            inputs={"readout_frequency_hz": center},
        )

    @override
    def raw_axes(self, result: MeasurementResult) -> dict[str, np.ndarray]:
        """Save the absolute readout frequency next to the detuning."""
        return {**super().raw_axes(result), "frequency_hz": frequency_axis_hz(result)}

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        qblox = self.qblox_backend(backend)
        request = self.build_request(qblox.resolve_element(qid), qblox.native_config)
        return RunResult(raw_result=qblox.run_schedule(request))

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        """Fit the resonance and store its frequency, or reject an untrustworthy fit."""
        result = self.measurement(run_result)
        frequency_hz = frequency_axis_hz(result)
        magnitude = np.abs(result.signal)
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
            title=self.title(result, f"Resonator spectroscopy {qid} ({result.request.element})"),
            x=frequency_hz,
            y=magnitude,
            x_title="Readout frequency (GHz)",
            y_title="|S21| (V)",
            fit=fit,
            x_scale=1 / _HZ_PER_GHZ,
            marker=center_ghz,
            marker_label="readout_frequency",
        )
        if problem is not None or fit is None or center_ghz is None:
            return self.reject_fit(qid, problem or "no fit", result, figure, fit)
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
