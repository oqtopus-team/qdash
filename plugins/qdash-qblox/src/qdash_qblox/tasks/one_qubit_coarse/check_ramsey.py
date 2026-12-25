"""Ramsey: two X90 gates around a swept idle time, driven off resonance by ``detuning``."""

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
from qdash_qblox.analysis.fitting import FitError, FitResult, fit_damped_cosine, project_iq
from qdash_qblox.analysis.plotting import fit_figure
from qdash_qblox.backend import ScheduleBuilder, ScheduleRequest
from qdash_qblox.tasks import params
from qdash_qblox.tasks.base import QbloxTask, check_count, check_delays_ns
from qdash_qblox.tasks.one_qubit_coarse.check_rabi import frequency_clocks
from qdash_qblox.tasks.schedules import Sweep, averaged_sweep

if TYPE_CHECKING:
    from qdash_qblox.backend import NativeConfig

PROGRAM_NAME: Final = "qblox.ramsey"
_NS_PER_US: Final = 1_000.0
_HZ_PER_MHZ: Final = 1e6
_NS_PER_S: Final = 1e9


def ramsey_schedule(
    *,
    delays_s: np.ndarray,
    repetitions: int,
    drive_frequency_hz: float,
    readout_frequency_hz: float | None,
) -> ScheduleBuilder:
    """Return the builder of the Ramsey schedule.

    The drive clock is set ``detuning`` away from the qubit frequency, so the fringes
    oscillate at about ``|detuning|``. Each point resets the qubit, plays ``X90``, idles for
    the swept delay, plays ``X90`` again, and measures.
    """

    def body(qs: Any, element: Any, delay: Any) -> list[Any]:
        return [
            qs.Reset(element.name),
            qs.X90(element.name),
            qs.IdlePulse(duration=delay),
            qs.X90(element.name),
        ]

    return averaged_sweep(
        PROGRAM_NAME,
        repetitions=repetitions,
        sweep=Sweep(float(delays_s[0]), float(delays_s[-1]), delays_s.size, "TIME", "delay"),
        clocks=frequency_clocks(
            qubit_frequency_hz=drive_frequency_hz, readout_frequency_hz=readout_frequency_hz
        ),
        body=body,
    )


class CheckRamsey(QbloxTask):
    """Measure T2* and the Ramsey fringe frequency with a native Qblox Ramsey schedule."""

    name: str = "CheckRamsey"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs a Qblox Scheduler schedule of two X90 gates around a swept idle time, with "
            "the drive clock detuned from the qubit frequency by detuning. It projects the "
            "averaged IQ onto its principal axis, fits a damped cosine, and writes T2* in "
            "microseconds and the fringe frequency as ramsey_frequency in MHz. A single-sided "
            "Ramsey cannot tell the sign of the qubit's offset from the drive, so the task "
            "does not update qubit_frequency."
        ),
        when_to_use="Run it after CheckRabi to characterize dephasing.",
        prerequisites=(
            "A device element whose X90 gate is calibrated (see CheckRabi).",
            "Optionally, qubit_frequency and readout_frequency from the spectroscopies.",
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.qubit_frequency.optional(),
        params.readout_frequency.optional(),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "delay_range": RunParameterSpec(
            unit=Unit.ns,
            value_type="np.arange",
            default=(16, 20_016, 100),
            description="Idle time between the X90 gates as [start, stop, step]",
        ),
        "detuning": RunParameterSpec(
            unit=Unit.Hz,
            value_type="float",
            default=500_000.0,
            description="Offset of the drive clock from the qubit frequency",
        ),
        "repetitions": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=1024,
            description="Repetitions averaged per delay",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.t2_star.with_description("T2* fitted from the decay of the Ramsey fringes"),
        params.ramsey_frequency.with_description("Frequency of the fitted Ramsey fringes"),
    )

    @override
    def build_request(self, element: str, config: NativeConfig) -> ScheduleRequest:
        """Validate the delays and the detuning and return the Ramsey request.

        Raises:
            ValueError: If a delay is off the 4 ns grid, the detuning is zero or above the
                Nyquist frequency of the delay step, or the count is invalid.

        """
        delays_ns = check_delays_ns("delay_range", self.run_int_sweep("delay_range"))
        detuning = self.run_float("detuning")
        step_s = (delays_ns[1] - delays_ns[0]) / _NS_PER_S
        nyquist = 0.5 / step_s
        if detuning == 0 or abs(detuning) >= nyquist:
            raise ValueError(
                f"detuning must be non-zero and below the {nyquist / _HZ_PER_MHZ:.3f} MHz "
                "Nyquist frequency of the delay step"
            )
        repetitions = check_count("repetitions", self.run_int("repetitions"))
        qubit = self.frequency_hz(params.qubit_frequency, config, element, "f01")
        readout = self.input_hz(params.readout_frequency)
        return ScheduleRequest(
            name=PROGRAM_NAME,
            element=element,
            build=ramsey_schedule(
                delays_s=self.seconds(delays_ns),
                repetitions=repetitions,
                drive_frequency_hz=qubit + detuning,
                readout_frequency_hz=readout,
            ),
            axes={"delay_ns": np.asarray(delays_ns, dtype=np.float64)},
            parameters={"repetitions": repetitions, "detuning_hz": detuning},
            inputs={
                "qubit_frequency_hz": qubit,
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
        """Fit the fringes and store T2* and their frequency, or reject an untrustworthy fit."""
        result = self.measurement(run_result)
        delays_ns = np.asarray(result.request.axes["delay_ns"])
        signal = result.signal.real
        fit: FitResult | None = None
        problem: str | None
        try:
            signal = project_iq(result.signal)
            fit = fit_damped_cosine(delays_ns, signal)
        except FitError as e:
            problem = f"the Ramsey data cannot be fitted: {e}"
        else:
            problem = self.check_fit(fit, "tau")
        t2_us = None if fit is None else fit.params["tau"] / _NS_PER_US
        figure = fit_figure(
            title=self.title(result, f"Ramsey {qid} ({result.request.element})"),
            x=delays_ns,
            y=signal,
            x_title="Delay (μs)",
            y_title="Projected IQ signal (V)",
            fit=fit,
            x_scale=1 / _NS_PER_US,
        )
        if problem is not None or fit is None or t2_us is None:
            return self.reject_fit(qid, problem or "no fit", result, figure, fit)
        # The fit's frequency is in cycles per ns.
        fringe_mhz = fit.params["frequency"] * _NS_PER_S / _HZ_PER_MHZ
        frequency_error = fit.errors["frequency"]
        tau_error = fit.errors["tau"]
        return self.accept_fit(
            result,
            figure,
            fit,
            {
                params.t2_star: (t2_us, None if tau_error is None else tau_error / _NS_PER_US),
                params.ramsey_frequency: (
                    fringe_mhz,
                    None if frequency_error is None else frequency_error * _NS_PER_S / _HZ_PER_MHZ,
                ),
            },
        )
