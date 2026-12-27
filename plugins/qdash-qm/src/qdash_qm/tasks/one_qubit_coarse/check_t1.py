"""T1: pi pulse, variable wait, readout, as a native QUA program on the QuAM qubit."""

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
from qdash_qm.analysis.fitting import FitError, FitResult, fit_exponential_decay, project_iq
from qdash_qm.analysis.plotting import fit_figure
from qdash_qm.backend import BuiltProgram, ProgramBuilder, QuaProgramRequest
from qdash_qm.tasks import params
from qdash_qm.tasks.base import (
    CLOCK_CYCLE_NS,
    QMTask,
    check_count,
    check_delay_sweep,
    check_wait_ns,
    fit_quality,
    retuned_intermediate_frequency,
)
from qdash_qm.tasks.qua_compat import declare_output_stream, settle_after_readout

PROGRAM_NAME: Final = "qm.qua.t1"
_NS_PER_US: Final = 1_000.0


def t1_program(
    *,
    delays_ns: tuple[int, ...],
    n_avg: int,
    relaxation_ns: int,
    readout_frequency_hz: float | None = None,
    pi_operation: str = "x180",
    readout_operation: str = "readout",
) -> ProgramBuilder:
    """Return the builder of the T1 program for the given sweep.

    The builder drives the QuAM channels of one qubit directly (``play``, ``wait``,
    ``measure``), so the program uses whatever pulses and integration weights the QuAM state
    defines. It averages in real time on the controller and saves the ``I`` and ``Q``
    streams. With ``readout_frequency_hz`` it first moves the resonator's intermediate
    frequency so the readout plays at that RF frequency; the local oscillator stays put.
    """
    delays_cycles = [d // CLOCK_CYCLE_NS for d in delays_ns]
    points = len(delays_ns)

    def build(qubit: Any) -> BuiltProgram:
        xy, resonator = qubit.xy, qubit.resonator
        metadata: dict[str, Any] = {}
        readout_if: int | None = None
        if readout_frequency_hz is not None:
            readout_if = retuned_intermediate_frequency(resonator, readout_frequency_hz)
            metadata = {
                "resonator_rf_frequency_hz": readout_frequency_hz,
                "resonator_intermediate_frequency_hz": readout_if,
            }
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
            delay = declare(int)
            i = declare(fixed)
            q = declare(fixed)
            i_stream = declare_output_stream()
            q_stream = declare_output_stream()
            if readout_if is not None:
                resonator.update_frequency(readout_if)
            with for_(n, 0, n < n_avg, n + 1), for_each_(delay, delays_cycles):
                xy.play(pi_operation)
                xy.wait(delay)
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


class CheckT1(QMTask):
    """Measure the energy relaxation time with a native QUA T1 program."""

    name: str = "CheckT1"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs a QUA program that plays the QuAM x180 pulse on the qubit, waits a swept "
            "delay, and reads out, averaging on the controller. It projects the averaged IQ "
            "onto its principal axis, fits an exponential decay, and writes T1 in "
            "microseconds. A stored readout_frequency moves the readout there; without one "
            "the QuAM readout frequency is used."
        ),
        when_to_use=(
            "Run it once the QuAM state holds a calibrated x180 pulse and readout, to "
            "characterize or track T1."
        ),
        prerequisites=(
            "A QuAM qubit for the qid with xy and resonator channels.",
            "An x180 operation on the xy channel and a readout operation on the resonator.",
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
            default=(16, 200_000, 4_000),
            description="Delay between the pi pulse and the readout as [start, stop, step]",
        ),
        "n_avg": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=500,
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
        params.t1.with_description("T1 fitted from the decay of the projected IQ signal"),
    )

    @override
    def build_request(self, qubit: str) -> QuaProgramRequest:
        """Validate the sweep against QUA timing rules and return the T1 request.

        Raises:
            ValueError: If a delay is off the 4 ns grid or below 16 ns, a count is invalid,
                or the stored readout frequency is not a finite number.

        """
        delays_ns = check_delay_sweep("delay_range", self.run_int_sweep("delay_range"))
        n_avg = check_count("n_avg", self.run_int("n_avg"))
        relaxation_ns = check_wait_ns("relaxation_ns", self.run_int("relaxation_ns"))
        readout_hz = self.inputs.get(params.readout_frequency, unit=Unit.Hz)
        return QuaProgramRequest(
            name=PROGRAM_NAME,
            qubit=qubit,
            build=t1_program(
                delays_ns=delays_ns,
                n_avg=n_avg,
                relaxation_ns=relaxation_ns,
                readout_frequency_hz=readout_hz,
            ),
            axes={"delay_ns": np.asarray(delays_ns, dtype=np.float64)},
            parameters={
                "n_avg": n_avg,
                "relaxation_ns": relaxation_ns,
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
        """Fit the decay and store T1, or reject a fit that cannot be trusted."""
        result = self.program_result(run_result)
        delays_ns = np.asarray(result.request.axes["delay_ns"])
        iq = result.iq()
        fit: FitResult | None = None
        signal = iq.real
        problem: str | None
        try:
            signal = project_iq(iq)
            fit = fit_exponential_decay(delays_ns, signal)
        except FitError as e:
            problem = f"the T1 data cannot be fitted: {e}"
        else:
            problem = self.check_fit(fit, "tau")
        t1_us = None if fit is None else fit.params["tau"] / _NS_PER_US
        figure = fit_figure(
            title=f"T1 {qid} ({result.request.qubit})",
            x=delays_ns,
            y=signal,
            x_title="Delay (μs)",
            y_title="Projected IQ signal (a.u.)",
            fit=fit,
            x_scale=1 / _NS_PER_US,
            marker=t1_us,
            marker_label="T1",
        )
        quality = fit_quality(fit)
        if problem is not None or fit is None or t1_us is None:
            return self.reject(
                self.rejection(qid, problem or "no fit"), figures=[figure], quality_metrics=quality
            )
        if t1_us <= 0:
            return self.reject(
                self.rejection(qid, f"the fitted T1 {t1_us} μs is not positive"),
                figures=[figure],
                quality_metrics=quality,
            )
        error = fit.errors["tau"]
        return self.accept(
            outputs={params.t1: (t1_us, None if error is None else error / _NS_PER_US)},
            figures=[figure],
            quality_metrics=quality,
        )
