"""Qubit spectroscopy: a weak square drive swept around the element's ``f01`` clock."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar, Final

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
from qdash_qblox.analysis.fitting import FitError, FitResult, fit_lorentzian, project_iq
from qdash_qblox.analysis.plotting import fit_figure
from qdash_qblox.backend import ScheduleBuilder, ScheduleRequest
from qdash_qblox.tasks import params
from qdash_qblox.tasks.base import (
    TIME_GRID_NS,
    QbloxTask,
    check_amplitudes,
    check_count,
    check_uniform_sweep,
)
from qdash_qblox.tasks.schedules import Sweep, averaged_sweep, clock_name, drive_port

if TYPE_CHECKING:
    from qdash_qblox.backend import MeasurementResult, NativeConfig

PROGRAM_NAME: Final = "qblox.qubit_spectroscopy"
_HZ_PER_GHZ: Final = 1e9
_NS_PER_S: Final = 1e9


def qubit_spectroscopy_schedule(
    *,
    frequencies_hz: tuple[float, ...],
    amplitude: float,
    duration_s: float,
    readout_frequency_hz: float | None,
    repetitions: int,
) -> ScheduleBuilder:
    """Return the builder of the qubit spectroscopy schedule.

    Each point sets the drive clock to the swept frequency, resets the qubit, plays a square
    saturation pulse on the element's microwave port, and measures. With
    ``readout_frequency_hz`` the readout clock is set there first.
    """

    def body(qs: Any, element: Any, frequency: Any) -> list[Any]:
        drive_clock = clock_name(element, "01")
        return [
            qs.SetClockFrequency(clock=drive_clock, frequency=frequency),
            qs.Reset(element.name),
            qs.SquarePulse(
                amplitude=amplitude,
                duration=duration_s,
                port=drive_port(element),
                clock=drive_clock,
            ),
        ]

    return averaged_sweep(
        PROGRAM_NAME,
        repetitions=repetitions,
        sweep=Sweep(
            frequencies_hz[0], frequencies_hz[-1], len(frequencies_hz), "FREQUENCY", "frequency"
        ),
        clocks=() if readout_frequency_hz is None else (("ro", readout_frequency_hz),),
        body=body,
    )


def drive_axis_hz(result: MeasurementResult) -> np.ndarray:
    """Return the absolute drive frequency of each point of a qubit spectroscopy result."""
    center = result.request.inputs.get("qubit_frequency_hz")
    if center is None:
        raise ValueError("The spectroscopy request records no drive frequency")
    return np.asarray(result.request.axes["detuning_hz"]) + center


class CheckQubitSpectroscopy(QbloxTask):
    """Find the qubit frequency with a native Qblox two-tone spectroscopy schedule."""

    name: str = "CheckQubitSpectroscopy"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs a Qblox Scheduler schedule that sweeps the element's drive clock around its "
            "configured clock_freqs.f01, plays a weak square pulse, and reads out. It projects "
            "the averaged IQ onto its principal axis, fits a Lorentzian, and writes "
            "qubit_frequency in GHz. A stored readout_frequency moves the readout there."
        ),
        when_to_use="Run it after CheckResonatorSpectroscopy to locate the qubit.",
        prerequisites=(
            "A device element with clock_freqs.f01 and its microwave port wired.",
            "Optionally, readout_frequency stored by CheckResonatorSpectroscopy.",
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.readout_frequency.optional(),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "detuning_range": RunParameterSpec(
            unit=Unit.Hz,
            value_type="np.linspace",
            default=(-5_000_000.0, 5_000_000.0, 201),
            description="Offset from the element's f01 clock as [start, stop, num]",
        ),
        "spec_amplitude": RunParameterSpec(
            unit=Unit.au,
            value_type="float",
            default=0.02,
            description="Amplitude of the saturation pulse, a fraction of full scale",
        ),
        "spec_duration_ns": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=4_000,
            description="Length of the saturation pulse",
        ),
        "repetitions": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=1024,
            description="Repetitions averaged per frequency",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.qubit_frequency.with_description(
            "Qubit frequency fitted from two-tone spectroscopy"
        ),
    )

    @override
    def build_request(self, element: str, config: NativeConfig) -> ScheduleRequest:
        """Validate the sweep and the pulse and return the spectroscopy request.

        Raises:
            ValueError: If the sweep, the amplitude, the duration, or a count is invalid.

        """
        detunings = check_uniform_sweep("detuning_range", self.run_sweep("detuning_range"))
        [amplitude] = check_amplitudes("spec_amplitude", [self.run_float("spec_amplitude")])
        duration_ns = check_count("spec_duration_ns", self.run_int("spec_duration_ns"))
        if duration_ns % TIME_GRID_NS:
            raise ValueError(f"spec_duration_ns must be a multiple of {TIME_GRID_NS} ns")
        repetitions = check_count("repetitions", self.run_int("repetitions"))
        center = self.element_hz(config, element, "f01")
        readout = self.input_hz(params.readout_frequency)
        frequencies = tuple(center + d for d in detunings)
        if frequencies[0] <= 0:
            raise ValueError("detuning_range reaches a non-positive drive frequency")
        return ScheduleRequest(
            name=PROGRAM_NAME,
            element=element,
            build=qubit_spectroscopy_schedule(
                frequencies_hz=frequencies,
                amplitude=amplitude,
                duration_s=duration_ns / _NS_PER_S,
                readout_frequency_hz=readout,
                repetitions=repetitions,
            ),
            axes={"detuning_hz": np.asarray(detunings)},
            parameters={
                "repetitions": repetitions,
                "spec_amplitude": amplitude,
                "spec_duration_ns": duration_ns,
            },
            inputs={
                "qubit_frequency_hz": center,
                "readout_frequency_hz": self.frequency_hz(
                    params.readout_frequency, config, element, "readout"
                ),
            },
        )

    @override
    def raw_axes(self, result: MeasurementResult) -> dict[str, np.ndarray]:
        """Save the absolute drive frequency next to the detuning."""
        return {**super().raw_axes(result), "frequency_hz": drive_axis_hz(result)}

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        qblox = self.qblox_backend(backend)
        request = self.build_request(qblox.resolve_element(qid), qblox.native_config)
        return RunResult(raw_result=qblox.run_schedule(request))

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        """Fit the qubit line and store its frequency, or reject an untrustworthy fit."""
        result = self.measurement(run_result)
        frequency_hz = drive_axis_hz(result)
        signal = result.signal.real
        fit: FitResult | None = None
        problem: str | None
        try:
            signal = project_iq(result.signal)
            fit = fit_lorentzian(frequency_hz, signal)
        except FitError as e:
            problem = f"the spectroscopy data cannot be fitted: {e}"
        else:
            problem = self.check_fit(fit, "center")
        center_ghz = None if fit is None else fit.params["center"] / _HZ_PER_GHZ
        figure = fit_figure(
            title=self.title(result, f"Qubit spectroscopy {qid} ({result.request.element})"),
            x=frequency_hz,
            y=signal,
            x_title="Drive frequency (GHz)",
            y_title="Projected IQ signal (V)",
            fit=fit,
            x_scale=1 / _HZ_PER_GHZ,
            marker=center_ghz,
            marker_label="qubit_frequency",
        )
        if problem is not None or fit is None or center_ghz is None:
            return self.reject_fit(qid, problem or "no fit", result, figure, fit)
        error = fit.errors["center"]
        return self.accept_fit(
            result,
            figure,
            fit,
            {params.qubit_frequency: (center_ghz, None if error is None else error / _HZ_PER_GHZ)},
        )
