"""T1: the element's X gate, a swept idle time, readout."""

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
from qdash_qblox.analysis.fitting import FitError, FitResult, fit_exponential_decay, project_iq
from qdash_qblox.analysis.plotting import fit_figure
from qdash_qblox.backend import ScheduleBuilder, ScheduleRequest
from qdash_qblox.tasks import params
from qdash_qblox.tasks.base import QbloxTask, check_count, check_delays_ns
from qdash_qblox.tasks.schedules import Sweep, averaged_sweep

if TYPE_CHECKING:
    from qdash_qblox.backend import NativeConfig

PROGRAM_NAME: Final = "qblox.t1"
_NS_PER_US: Final = 1_000.0


def t1_schedule(
    *, delays_s: np.ndarray, repetitions: int, readout_frequency_hz: float | None
) -> ScheduleBuilder:
    """Return the builder of the T1 schedule.

    Each point resets the qubit, plays the element's ``X`` gate, idles for the swept delay,
    and measures.
    """

    def body(qs: Any, element: Any, delay: Any) -> list[Any]:
        return [qs.Reset(element.name), qs.X(element.name), qs.IdlePulse(duration=delay)]

    return averaged_sweep(
        PROGRAM_NAME,
        repetitions=repetitions,
        sweep=Sweep(float(delays_s[0]), float(delays_s[-1]), delays_s.size, "TIME", "delay"),
        clocks=() if readout_frequency_hz is None else (("ro", readout_frequency_hz),),
        body=body,
    )


class CheckT1(QbloxTask):
    """Measure the energy relaxation time with a native Qblox T1 schedule."""

    name: str = "CheckT1"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs a Qblox Scheduler schedule that plays the element's X gate, idles for a "
            "swept delay, and reads out. It projects the averaged IQ onto its principal axis, "
            "fits an exponential decay, and writes T1 in microseconds."
        ),
        when_to_use="Run it once the X gate is calibrated, to characterize or track T1.",
        prerequisites=(
            "A device element whose rxy.amp180 makes a pi rotation (see CheckRabi).",
            "Optionally, readout_frequency stored by CheckResonatorSpectroscopy.",
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.readout_frequency.optional(),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "delay_range": RunParameterSpec(
            unit=Unit.ns,
            value_type="np.arange",
            default=(16, 200_016, 4_000),
            description="Idle time after the X gate as [start, stop, step]",
        ),
        "repetitions": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=1024,
            description="Repetitions averaged per delay",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.t1.with_description("T1 fitted from the decay of the projected IQ signal"),
    )

    @override
    def build_request(self, element: str, config: NativeConfig) -> ScheduleRequest:
        """Validate the delays and return the T1 request.

        Raises:
            ValueError: If a delay is off the 4 ns grid, the sweep is uneven, or the count is
                invalid.

        """
        delays_ns = check_delays_ns("delay_range", self.run_int_sweep("delay_range"))
        repetitions = check_count("repetitions", self.run_int("repetitions"))
        readout = self.input_hz(params.readout_frequency)
        return ScheduleRequest(
            name=PROGRAM_NAME,
            element=element,
            build=t1_schedule(
                delays_s=self.seconds(delays_ns),
                repetitions=repetitions,
                readout_frequency_hz=readout,
            ),
            axes={"delay_ns": np.asarray(delays_ns, dtype=np.float64)},
            parameters={"repetitions": repetitions},
            inputs={
                "readout_frequency_hz": self.frequency_hz(
                    params.readout_frequency, config, element, "readout"
                )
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
        """Fit the decay and store T1, or reject a fit that cannot be trusted."""
        result = self.measurement(run_result)
        delays_ns = np.asarray(result.request.axes["delay_ns"])
        signal = result.signal.real
        fit: FitResult | None = None
        problem: str | None
        try:
            signal = project_iq(result.signal)
            fit = fit_exponential_decay(delays_ns, signal)
        except FitError as e:
            problem = f"the T1 data cannot be fitted: {e}"
        else:
            problem = self.check_fit(fit, "tau")
        t1_us = None if fit is None else fit.params["tau"] / _NS_PER_US
        figure = fit_figure(
            title=self.title(result, f"T1 {qid} ({result.request.element})"),
            x=delays_ns,
            y=signal,
            x_title="Delay (μs)",
            y_title="Projected IQ signal (V)",
            fit=fit,
            x_scale=1 / _NS_PER_US,
            marker=t1_us,
            marker_label="T1",
        )
        if problem is not None or fit is None or t1_us is None:
            return self.reject_fit(qid, problem or "no fit", result, figure, fit)
        if t1_us <= 0:
            return self.reject_fit(
                qid, f"the fitted T1 {t1_us} μs is not positive", result, figure, fit
            )
        error = fit.errors["tau"]
        return self.accept_fit(
            result, figure, fit, {params.t1: (t1_us, None if error is None else error / _NS_PER_US)}
        )
