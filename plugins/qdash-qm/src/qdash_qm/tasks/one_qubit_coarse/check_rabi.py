"""Power Rabi: the x180 pulse swept in amplitude scale, as a native QUA program."""

from __future__ import annotations

from typing import Any, ClassVar, Final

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
from qdash_qm.analysis.fitting import FitError, FitResult, fit_cosine_rabi, project_iq
from qdash_qm.analysis.plotting import fit_figure
from qdash_qm.backend import BuiltProgram, ProgramBuilder, QuaProgramRequest
from qdash_qm.tasks import params
from qdash_qm.tasks.base import (
    QUA_AMPLITUDE_STEP,
    QMTask,
    check_amplitude_scales,
    check_count,
    check_name,
    check_scaled_peak,
    check_wait_ns,
    fit_quality,
    retune,
)
from qdash_qm.tasks.qua_compat import declare_output_stream, settle_after_readout

PROGRAM_NAME: Final = "qm.qua.power_rabi"


def power_rabi_program(
    *,
    amplitude_scales: tuple[float, ...],
    n_avg: int,
    relaxation_ns: int,
    pi_operation: str,
    drive_frequency_hz: float | None = None,
    readout_frequency_hz: float | None = None,
    readout_operation: str = "readout",
) -> ProgramBuilder:
    """Return the builder of the power Rabi program for the given amplitude scales.

    The builder plays ``pi_operation`` on the xy channel scaled by each ``amplitude_scale``
    and reads out, averaging on the controller. It refuses scales whose waveform would reach
    the DAC full scale, and records the pulse's QuAM amplitude, from which the task derives
    the pi amplitude.

    Raises:
        ValueError: When building, if the operation is missing, has no amplitude, or would
            clip at the largest scale, or a stored frequency leaves the OPX range.

    """
    points = len(amplitude_scales)

    def build(qubit: Any) -> BuiltProgram:
        xy, resonator = qubit.xy, qubit.resonator
        pulse_amplitude = check_scaled_peak(xy, pi_operation, amplitude_scales)
        retuning = retune(
            qubit,
            drive_frequency_hz=drive_frequency_hz,
            readout_frequency_hz=readout_frequency_hz,
        )
        from qm.qua import (
            align,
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
            scale = declare(fixed)
            i = declare(fixed)
            q = declare(fixed)
            i_stream = declare_output_stream()
            q_stream = declare_output_stream()
            retuning.apply()
            with for_(n, 0, n < n_avg, n + 1), for_each_(scale, list(amplitude_scales)):
                xy.play(pi_operation, amplitude_scale=scale)
                align(xy.name, resonator.name)
                resonator.measure(readout_operation, qua_vars=(i, q))
                save(i, i_stream)
                save(q, q_stream)
                settle_after_readout(xy, resonator, relaxation_ns)
            with stream_processing():
                i_stream.buffer(points).average().save("I")
                q_stream.buffer(points).average().save("Q")
        return BuiltProgram(
            program=prog, metadata={**retuning.metadata, "pulse_amplitude": pulse_amplitude}
        )

    return build


class CheckRabi(QMTask):
    """Find the x180 amplitude scale of a pi rotation with a native QUA power Rabi."""

    name: str = "CheckRabi"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs a QUA power Rabi program that plays the QuAM x180 pulse with a swept "
            "amplitude_scale before each readout, averaging on the controller. It projects "
            "the averaged IQ onto its principal axis, fits a cosine, and writes the scale of a "
            "pi rotation (pi_scale), the pi amplitude it implies for the QuAM pulse "
            "(pi_amplitude), and the oscillation amplitude (rabi_amplitude). The QuAM pulse "
            "itself is not changed."
        ),
        when_to_use=(
            "Run it once the qubit frequency is known, to check or recalibrate the amplitude "
            "of the x180 pulse."
        ),
        prerequisites=(
            "A QuAM qubit for the qid with xy and resonator channels.",
            (
                "An x180 operation with a numeric amplitude on the xy channel and a readout "
                "operation on the resonator."
            ),
            (
                "Optionally, qubit_frequency and readout_frequency stored by the spectroscopy "
                "tasks; without them the QuAM frequencies are used."
            ),
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.qubit_frequency.optional(),
        params.readout_frequency.optional(),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "amplitude_range": RunParameterSpec(
            unit=Unit.none,
            value_type="np.linspace",
            default=(0.0, 1.99, 41),
            description="QUA amplitude_scale of the x180 pulse as [start, stop, num]",
        ),
        "pi_operation": RunParameterSpec(
            unit=Unit.none,
            value_type="str",
            default="x180",
            description="QuAM xy operation whose amplitude is swept",
        ),
        "n_avg": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=200,
            description="Repetitions averaged on the controller per amplitude",
        ),
        "relaxation_ns": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=500_000,
            description="Wait after each readout for the qubit to relax",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.pi_scale,
        params.pi_amplitude.with_description(
            "QuAM x180 amplitude multiplied by the fitted pi_scale"
        ),
        params.rabi_amplitude.with_description(
            "Amplitude of the cosine fitted to the projected IQ signal"
        ),
    )

    @override
    def build_request(self, qubit: str) -> QuaProgramRequest:
        """Validate the amplitude sweep against QUA's fixed-point range and return the request.

        Raises:
            ValueError: If the sweep is not strictly increasing, leaves the QUA
                ``amplitude_scale`` range, steps below its resolution, or a count is invalid.

        """
        scales = check_amplitude_scales("amplitude_range", self.run_sweep("amplitude_range"))
        if len(scales) < 2:
            raise ValueError("amplitude_range needs at least two points")
        steps = np.diff(scales)
        if np.any(steps <= 0):
            raise ValueError("amplitude_range must be strictly increasing")
        if float(np.min(steps)) < QUA_AMPLITUDE_STEP:
            raise ValueError("amplitude_range steps below the QUA amplitude resolution 2^-16")
        n_avg = check_count("n_avg", self.run_int("n_avg"))
        relaxation_ns = check_wait_ns("relaxation_ns", self.run_int("relaxation_ns"))
        pi_operation = check_name("pi_operation", self.run_str("pi_operation"))
        drive_hz = self.inputs.get(params.qubit_frequency, unit=Unit.Hz)
        readout_hz = self.inputs.get(params.readout_frequency, unit=Unit.Hz)
        return QuaProgramRequest(
            name=PROGRAM_NAME,
            qubit=qubit,
            build=power_rabi_program(
                amplitude_scales=scales,
                n_avg=n_avg,
                relaxation_ns=relaxation_ns,
                pi_operation=pi_operation,
                drive_frequency_hz=drive_hz,
                readout_frequency_hz=readout_hz,
            ),
            axes={"amplitude_scale": np.asarray(scales, dtype=np.float64)},
            parameters={
                "n_avg": n_avg,
                "relaxation_ns": relaxation_ns,
                "pi_operation": pi_operation,
                "qubit_frequency_hz": drive_hz,
                "readout_frequency_hz": readout_hz,
            },
        )

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        qm_backend = self.qm_backend(backend)
        request = self.build_request(qm_backend.resolve_qubit(qid))
        return RunResult(raw_result=qm_backend.run_qua_program(request))

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        """Fit the Rabi oscillation and store the pi scale, or reject an untrustworthy fit."""
        result = self.program_result(run_result)
        scales = np.asarray(result.request.axes["amplitude_scale"])
        iq = result.iq()
        signal = iq.real
        fit: FitResult | None = None
        problem: str | None
        try:
            signal = project_iq(iq)
            fit = fit_cosine_rabi(scales, signal)
        except FitError as e:
            problem = f"the Rabi data cannot be fitted: {e}"
        else:
            problem = self.check_fit(fit, "pi_scale")
        pi_scale = None if fit is None else fit.params["pi_scale"]
        figure = fit_figure(
            title=f"Power Rabi {qid} ({result.request.qubit})",
            x=scales,
            y=signal,
            x_title="amplitude_scale",
            y_title="Projected IQ signal (a.u.)",
            fit=fit,
            marker=pi_scale,
            marker_label="pi_scale",
        )
        quality = fit_quality(fit)
        if problem is not None or fit is None or pi_scale is None:
            return self.reject(
                self.rejection(qid, problem or "no fit"),
                figures=[figure],
                quality_metrics=quality,
            )
        if pi_scale <= 0 or not float(scales.min()) <= pi_scale <= float(scales.max()):
            return self.reject(
                self.rejection(
                    qid,
                    f"the fitted pi_scale {pi_scale:.4f} lies outside the swept amplitude scales",
                ),
                figures=[figure],
                quality_metrics=quality,
            )
        pulse_amplitude = result.metadata.get("pulse_amplitude")
        if isinstance(pulse_amplitude, bool) or not isinstance(pulse_amplitude, (int, float)):
            raise TypeError(f"{result.request.name} recorded no pulse amplitude")
        pi_error = fit.errors["pi_scale"]
        return self.accept(
            outputs={
                params.pi_scale: (pi_scale, pi_error),
                params.pi_amplitude: (
                    float(pulse_amplitude) * pi_scale,
                    None if pi_error is None else abs(float(pulse_amplitude)) * pi_error,
                ),
                params.rabi_amplitude: (fit.params["amplitude"], fit.errors["amplitude"]),
            },
            figures=[figure],
            quality_metrics=quality,
        )
