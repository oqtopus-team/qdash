"""Ramsey with a virtual detuning of either sign, as a native QUA program.

Each shot is ``x90``, a swept wait ``t``, a frame rotation of ``sign * detuning * t``, and a
second ``x90``. The frame is reset before every shot, and the rotation is wrapped to
``[-0.5, 0.5)`` turns, so QUA's fixed-point phase never overflows and rotations never
accumulate.

The program runs the whole delay sweep with the detuning added (``sign = +1``) and then with
it subtracted (``sign = -1``). The fringes oscillate at ``|detuning - offset|`` and
``|detuning + offset|``, where ``offset = f_qubit - f_drive``, so while the qubit is closer to
the drive than the virtual detuning the two frequencies give the offset with its sign:
``offset = (f_minus - f_plus) / 2``. One fringe alone cannot tell the sign.

When the qubit is further from the drive than the detuning, the fringes average to ``|offset|``
instead of the detuning, and the slower fringe runs at ``|offset| - detuning``. A result is
rejected rather than stored with the wrong offset when its mean fringe frequency is more than
5 % from the detuning, or when its slower fringe is at or below 5 % of the detuning. Together
the two rule out every ``|offset| >= detuning``: beyond 1.05 times the detuning the mean is off,
and between 1 and 1.05 times it the slower fringe is too slow.
"""

from __future__ import annotations

import math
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
from qdash_qm.analysis.fitting import FitError, FitResult, fit_damped_cosine, project_iq
from qdash_qm.analysis.plotting import Series, series_figure
from qdash_qm.backend import BuiltProgram, ProgramBuilder, QuaProgramRequest, QuaProgramResult
from qdash_qm.tasks import params
from qdash_qm.tasks.base import (
    CLOCK_CYCLE_NS,
    QMTask,
    check_count,
    check_delay_sweep,
    check_scaled_peak,
    check_wait_ns,
    fit_quality,
    retune,
    rf_frequency_hz,
)
from qdash_qm.tasks.qua_compat import declare_output_stream, settle_after_readout

PROGRAM_NAME: Final = "qm.qua.ramsey"
DETUNING_SIGNS: Final = (1, -1)
_NS_PER_US: Final = 1_000.0
_S_PER_NS: Final = 1e-9
_HZ_PER_GHZ: Final = 1e9
_HZ_PER_MHZ: Final = 1e6
# The two fringe frequencies average to the virtual detuning while the qubit is closer to the
# drive than the detuning, and to |offset| when it is not. A mean more than 5 % from the
# detuning, or a slower fringe at or below 5 % of it, means the qubit may be at or past the
# detuning, where the offset is ambiguous (see the module docstring).
_DETUNING_CONSISTENCY: Final = 0.05


def wrapped_phases(delays_ns: tuple[int, ...], detuning_hz: float, sign: int) -> list[float]:
    """Return the virtual-detuning frame rotation of each delay in turns, in ``[-0.5, 0.5)``."""
    turns = sign * detuning_hz * np.asarray(delays_ns, dtype=np.float64) * _S_PER_NS
    return [float(v) for v in (turns + 0.5) % 1.0 - 0.5]


def ramsey_program(
    *,
    delays_ns: tuple[int, ...],
    detuning_hz: float,
    n_avg: int,
    relaxation_ns: int,
    half_pi_operation: str = "x90",
    drive_frequency_hz: float | None = None,
    readout_frequency_hz: float | None = None,
    readout_operation: str = "readout",
) -> ProgramBuilder:
    """Return the builder of the two-sided Ramsey program.

    The sweep is ``delays_ns`` with the detuning added, then ``delays_ns`` with it
    subtracted, in one ``for_each_`` over (wait, phase) pairs, so the averaged streams hold
    ``2 * len(delays_ns)`` points in the order of the request's axes. The builder records the
    RF frequency the xy channel drives at.

    Raises:
        ValueError: When building, if the operation is missing or would clip, a channel
            reports no RF frequency, or a stored frequency leaves the OPX range.

    """
    cycles = [d // CLOCK_CYCLE_NS for d in delays_ns] * len(DETUNING_SIGNS)
    phases = [p for sign in DETUNING_SIGNS for p in wrapped_phases(delays_ns, detuning_hz, sign)]
    points = len(cycles)

    def build(qubit: Any) -> BuiltProgram:
        xy, resonator = qubit.xy, qubit.resonator
        check_scaled_peak(xy, half_pi_operation, (1.0,))
        retuning = retune(
            qubit,
            drive_frequency_hz=drive_frequency_hz,
            readout_frequency_hz=readout_frequency_hz,
        )
        metadata = {"xy_rf_frequency_hz": rf_frequency_hz(xy), **retuning.metadata}
        from qm.qua import (
            align,
            declare,
            fixed,
            for_,
            for_each_,
            program,
            reset_frame,
            save,
            stream_processing,
        )

        with program() as prog:
            n = declare(int)
            wait_cycles = declare(int)
            phase = declare(fixed)
            i = declare(fixed)
            q = declare(fixed)
            i_stream = declare_output_stream()
            q_stream = declare_output_stream()
            retuning.apply()
            with (
                for_(n, 0, n < n_avg, n + 1),
                for_each_((wait_cycles, phase), (cycles, phases)),
            ):
                reset_frame(xy.name)
                xy.play(half_pi_operation)
                xy.wait(wait_cycles)
                xy.frame_rotation_2pi(phase)
                xy.play(half_pi_operation)
                align(xy.name, resonator.name)
                resonator.measure(readout_operation, qua_vars=(i, q))
                save(i, i_stream)
                save(q, q_stream)
                settle_after_readout(xy, resonator, relaxation_ns)
            with stream_processing():
                i_stream.buffer(points).average().save("I")
                q_stream.buffer(points).average().save("Q")
        return BuiltProgram(program=prog, metadata=metadata)

    return build


class CheckRamsey(QMTask):
    """Measure T2* and the qubit frequency with a native QUA two-sided Ramsey."""

    name: str = "CheckRamsey"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs a QUA Ramsey program (x90, swept wait, virtual detuning by frame rotation, "
            "x90) with the detuning added and then subtracted, averaging on the controller. It "
            "projects the averaged IQ onto its principal axis and fits a damped cosine to each "
            "fringe. It writes T2* in microseconds, the fringe frequency of the added detuning "
            "as ramsey_frequency in MHz, and the qubit frequency the two fringes imply, in GHz."
        ),
        when_to_use=(
            "Run it after CheckRabi to measure T2* and refine the qubit frequency to well "
            "below the spectroscopy linewidth."
        ),
        prerequisites=(
            "A QuAM qubit for the qid with xy and resonator channels.",
            (
                "A calibrated x90 operation on the xy channel and a readout operation on the "
                "resonator."
            ),
            (
                "The qubit within the virtual detuning of the drive frequency: qubit_frequency "
                "stored by CheckQubitSpectroscopy, or the QuAM xy frequency."
            ),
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
            default=(16, 40_016, 500),
            description="Wait between the two x90 pulses as [start, stop, step]",
        ),
        "detuning": RunParameterSpec(
            unit=Unit.Hz,
            value_type="int",
            default=250_000,
            description="Virtual detuning applied by frame rotation, with either sign",
        ),
        "n_avg": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=200,
            description="Repetitions averaged on the controller per delay",
        ),
        "relaxation_ns": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=500_000,
            description="Wait after each readout for the qubit to relax",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.ramsey_frequency.with_description(
            "Fringe frequency fitted with the virtual detuning added"
        ),
        params.qubit_frequency.with_description(
            "Drive frequency plus the offset the two Ramsey fringes imply"
        ),
        params.t2_star.with_description("Mean T2* of the two Ramsey fringes"),
    )

    @override
    def build_request(self, qubit: str) -> QuaProgramRequest:
        """Validate the sweep and detuning and return the two-sided Ramsey request.

        Raises:
            ValueError: If a delay is off the 4 ns grid or below 16 ns, the detuning is not
                positive or exceeds the Nyquist frequency of the delay step, or a count is
                invalid.

        """
        delays_ns = check_delay_sweep("delay_range", self.run_int_sweep("delay_range"))
        detuning_hz = self.run_int("detuning")
        if detuning_hz <= 0:
            raise ValueError(f"detuning must be a positive number of Hz, got {detuning_hz}")
        largest_step_s = float(np.max(np.diff(delays_ns))) * _S_PER_NS
        if detuning_hz * largest_step_s >= 0.5:
            raise ValueError(
                f"detuning {detuning_hz} Hz is above the Nyquist frequency of the "
                f"{largest_step_s / _S_PER_NS:.0f} ns delay step; shorten the step"
            )
        n_avg = check_count("n_avg", self.run_int("n_avg"))
        relaxation_ns = check_wait_ns("relaxation_ns", self.run_int("relaxation_ns"))
        drive_hz = self.inputs.get(params.qubit_frequency, unit=Unit.Hz)
        readout_hz = self.inputs.get(params.readout_frequency, unit=Unit.Hz)
        signs = np.repeat(np.asarray(DETUNING_SIGNS, dtype=np.float64), len(delays_ns))
        return QuaProgramRequest(
            name=PROGRAM_NAME,
            qubit=qubit,
            build=ramsey_program(
                delays_ns=delays_ns,
                detuning_hz=detuning_hz,
                n_avg=n_avg,
                relaxation_ns=relaxation_ns,
                drive_frequency_hz=drive_hz,
                readout_frequency_hz=readout_hz,
            ),
            axes={
                "delay_ns": np.tile(np.asarray(delays_ns, dtype=np.float64), len(DETUNING_SIGNS)),
                "detuning_sign": signs,
            },
            parameters={
                "n_avg": n_avg,
                "relaxation_ns": relaxation_ns,
                "detuning_hz": detuning_hz,
                "qubit_frequency_hz": drive_hz,
                "readout_frequency_hz": readout_hz,
            },
        )

    @staticmethod
    def drive_frequency_hz(result: QuaProgramResult) -> float:
        """Return the RF frequency the program drove the qubit at.

        Raises:
            ValueError: If the result does not record it.

        """
        rf = result.metadata.get("xy_rf_frequency_hz")
        if isinstance(rf, bool) or not isinstance(rf, (int, float)) or not np.isfinite(rf):
            raise ValueError(f"{result.request.name} recorded no xy RF frequency")
        return float(rf)

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        qm_backend = self.qm_backend(backend)
        request = self.build_request(qm_backend.resolve_qubit(qid))
        return RunResult(raw_result=qm_backend.run_qua_program(request))

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        """Fit both fringes and store T2* and the qubit frequency, or reject the result."""
        result = self.program_result(run_result)
        delays_ns = np.asarray(result.request.axes["delay_ns"])
        signs = np.asarray(result.request.axes["detuning_sign"])
        detuning_hz = float(result.request.parameters["detuning_hz"])
        drive_hz = self.drive_frequency_hz(result)
        iq = result.iq()
        signal = iq.real
        fits: dict[int, FitResult] = {}
        problem: str | None = None
        try:
            # One projection for both fringes, so they share the IQ axis and its sign.
            signal = project_iq(iq)
            for sign in DETUNING_SIGNS:
                mask = signs == sign
                fits[sign] = fit_damped_cosine(delays_ns[mask], signal[mask])
        except FitError as e:
            problem = f"the Ramsey data cannot be fitted: {e}"
        for fit in fits.values():
            problem = problem or self.check_fit(fit, "frequency") or self.check_fit(fit, "tau")
        series = [
            Series(
                name=f"{'+' if sign > 0 else '-'}detuning",
                x=delays_ns[signs == sign],
                y=signal[signs == sign],
                fit=fits.get(sign),
            )
            for sign in DETUNING_SIGNS
        ]
        figure = series_figure(
            title=f"Ramsey {qid} ({result.request.qubit}), ±{detuning_hz / 1e3:.0f} kHz",
            series=series,
            x_title="Delay (μs)",
            y_title="Projected IQ signal (a.u.)",
            x_scale=1 / _NS_PER_US,
        )
        # Both fringes must hold, so the worse fit's R² is the result's quality.
        quality = fit_quality(*fits.values())

        def refuse(reason: str) -> PostProcessResult:
            return self.reject(
                self.rejection(qid, reason), figures=[figure], quality_metrics=quality
            )

        if problem is not None or len(fits) != len(DETUNING_SIGNS):
            return refuse(problem or "no fit")
        # Fit frequencies are in cycles per ns.
        f_plus = fits[1].params["frequency"] / _S_PER_NS
        f_minus = fits[-1].params["frequency"] / _S_PER_NS
        if abs((f_plus + f_minus) / 2 - detuning_hz) > _DETUNING_CONSISTENCY * detuning_hz:
            return refuse(
                f"the fringes at {f_plus / 1e3:.1f} and {f_minus / 1e3:.1f} kHz do not average "
                f"to the {detuning_hz / 1e3:.1f} kHz detuning; the qubit may be further from "
                "the drive than the detuning"
            )
        if min(f_plus, f_minus) <= _DETUNING_CONSISTENCY * detuning_hz:
            return refuse(
                f"the slower fringe at {min(f_plus, f_minus) / 1e3:.1f} kHz is too close to zero: "
                f"the qubit may be about {detuning_hz / 1e3:.1f} kHz or more from the drive, "
                "where the offset is ambiguous; run again with a larger detuning"
            )
        qubit_hz = drive_hz + (f_minus - f_plus) / 2
        t2_us = (fits[1].params["tau"] + fits[-1].params["tau"]) / 2 / _NS_PER_US
        if qubit_hz <= 0 or t2_us <= 0:
            return refuse("the fitted qubit frequency or T2* is not positive")
        plus_f_error = fits[1].errors["frequency"]
        minus_f_error = fits[-1].errors["frequency"]
        plus_tau_error = fits[1].errors["tau"]
        minus_tau_error = fits[-1].errors["tau"]
        return self.accept(
            outputs={
                params.ramsey_frequency: (
                    f_plus / _HZ_PER_MHZ,
                    None if plus_f_error is None else plus_f_error / _S_PER_NS / _HZ_PER_MHZ,
                ),
                params.qubit_frequency: (
                    qubit_hz / _HZ_PER_GHZ,
                    None
                    if plus_f_error is None or minus_f_error is None
                    else math.hypot(plus_f_error, minus_f_error) / 2 / _S_PER_NS / _HZ_PER_GHZ,
                ),
                params.t2_star: (
                    t2_us,
                    None
                    if plus_tau_error is None or minus_tau_error is None
                    else math.hypot(plus_tau_error, minus_tau_error) / 2 / _NS_PER_US,
                ),
            },
            figures=[figure],
            quality_metrics=quality,
        )
