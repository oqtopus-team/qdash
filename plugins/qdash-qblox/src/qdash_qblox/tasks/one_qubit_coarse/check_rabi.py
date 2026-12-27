"""Amplitude Rabi: the element's X gate with a swept ``amp180``, then readout."""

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
from qdash_qblox.analysis.fitting import FitError, FitResult, fit_cosine_rabi, project_iq
from qdash_qblox.analysis.plotting import fit_figure
from qdash_qblox.backend import ScheduleBuilder, ScheduleRequest
from qdash_qblox.tasks import params
from qdash_qblox.tasks.base import (
    QbloxTask,
    check_amplitudes,
    check_count,
    check_uniform_sweep,
)
from qdash_qblox.tasks.schedules import Sweep, averaged_sweep

if TYPE_CHECKING:
    from qdash_qblox.backend import NativeConfig

PROGRAM_NAME: Final = "qblox.rabi"


def frequency_clocks(
    *, qubit_frequency_hz: float | None, readout_frequency_hz: float | None
) -> tuple[tuple[str, float], ...]:
    """Return the clock settings that drive and read out at stored frequencies."""
    clocks: list[tuple[str, float]] = []
    if qubit_frequency_hz is not None:
        clocks.append(("01", qubit_frequency_hz))
    if readout_frequency_hz is not None:
        clocks.append(("ro", readout_frequency_hz))
    return tuple(clocks)


def rabi_schedule(
    *,
    amplitudes: tuple[float, ...],
    repetitions: int,
    qubit_frequency_hz: float | None,
    readout_frequency_hz: float | None,
) -> ScheduleBuilder:
    """Return the builder of the amplitude Rabi schedule.

    Each point resets the qubit, plays the element's ``X`` gate with ``amp180`` set to the
    swept amplitude, and measures.
    """

    def body(qs: Any, element: Any, amplitude: Any) -> list[Any]:
        return [qs.Reset(element.name), qs.X(element.name, amp180=amplitude)]

    return averaged_sweep(
        PROGRAM_NAME,
        repetitions=repetitions,
        sweep=Sweep(amplitudes[0], amplitudes[-1], len(amplitudes), "AMPLITUDE", "amplitude"),
        clocks=frequency_clocks(
            qubit_frequency_hz=qubit_frequency_hz, readout_frequency_hz=readout_frequency_hz
        ),
        body=body,
    )


class CheckRabi(QbloxTask):
    """Calibrate the pi-pulse amplitude with a native Qblox amplitude Rabi schedule."""

    name: str = "CheckRabi"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs a Qblox Scheduler schedule that plays the element's X gate with a swept "
            "amp180 and reads out. It projects the averaged IQ onto its principal axis, fits "
            "a cosine, and writes the amplitude of a pi rotation as pi_amplitude and the "
            "oscillation amplitude as rabi_amplitude. Stored qubit_frequency and "
            "readout_frequency set the drive and readout clocks."
        ),
        when_to_use="Run it once the qubit frequency is known, to calibrate the X gate.",
        prerequisites=(
            "A device element with rxy settings and a wired microwave port.",
            "Optionally, qubit_frequency and readout_frequency from the spectroscopies.",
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
            default=(0.0, 0.3, 61),
            description="amp180 of the X gate as [start, stop, num], a fraction of full scale",
        ),
        "repetitions": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=1024,
            description="Repetitions averaged per amplitude",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.pi_amplitude.with_description("amp180 of the X gate that makes a pi rotation"),
        params.rabi_amplitude.with_description("Amplitude of the fitted Rabi oscillation (V)"),
    )

    @override
    def build_request(self, element: str, config: NativeConfig) -> ScheduleRequest:
        """Validate the amplitudes and return the Rabi request.

        Raises:
            ValueError: If an amplitude exceeds full scale, the sweep is uneven, or the count
                is invalid.

        """
        amplitudes = check_amplitudes(
            "amplitude_range",
            check_uniform_sweep("amplitude_range", self.run_sweep("amplitude_range")),
        )
        repetitions = check_count("repetitions", self.run_int("repetitions"))
        qubit = self.input_hz(params.qubit_frequency)
        readout = self.input_hz(params.readout_frequency)
        return ScheduleRequest(
            name=PROGRAM_NAME,
            element=element,
            build=rabi_schedule(
                amplitudes=amplitudes,
                repetitions=repetitions,
                qubit_frequency_hz=qubit,
                readout_frequency_hz=readout,
            ),
            axes={"amplitude": np.asarray(amplitudes)},
            parameters={"repetitions": repetitions},
            inputs={
                "qubit_frequency_hz": self.frequency_hz(
                    params.qubit_frequency, config, element, "f01"
                ),
                "readout_frequency_hz": self.frequency_hz(
                    params.readout_frequency, config, element, "readout"
                ),
            },
        )

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        qblox = self.qblox_backend(backend)
        request = self.build_request(qblox.resolve_element(qid), qblox.native_config)
        return RunResult(raw_result=qblox.run_schedule(request))

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        """Fit the oscillation and store the pi amplitude, or reject an untrustworthy fit."""
        result = self.measurement(run_result)
        amplitudes = np.asarray(result.request.axes["amplitude"])
        signal = result.signal.real
        fit: FitResult | None = None
        problem: str | None
        try:
            signal = project_iq(result.signal)
            fit = fit_cosine_rabi(amplitudes, signal)
        except FitError as e:
            problem = f"the Rabi data cannot be fitted: {e}"
        else:
            problem = self.check_fit(fit, "frequency")
        pi_amplitude = None if fit is None else fit.params["pi_scale"]
        figure = fit_figure(
            title=self.title(result, f"Amplitude Rabi {qid} ({result.request.element})"),
            x=amplitudes,
            y=signal,
            x_title="amp180 (fraction of full scale)",
            y_title="Projected IQ signal (V)",
            fit=fit,
            marker=pi_amplitude,
            marker_label="pi_amplitude",
        )
        if problem is not None or fit is None or pi_amplitude is None:
            return self.reject_fit(qid, problem or "no fit", result, figure, fit)
        if not amplitudes[0] < pi_amplitude <= amplitudes[-1]:
            return self.reject_fit(
                qid,
                f"the pi rotation at amp180={pi_amplitude:.4f} lies outside the swept "
                f"{amplitudes[0]:.4f}..{amplitudes[-1]:.4f}",
                result,
                figure,
                fit,
            )
        return self.accept_fit(
            result,
            figure,
            fit,
            {
                params.pi_amplitude: (pi_amplitude, fit.errors["pi_scale"]),
                params.rabi_amplitude: (fit.params["amplitude"], fit.errors["amplitude"]),
            },
        )
