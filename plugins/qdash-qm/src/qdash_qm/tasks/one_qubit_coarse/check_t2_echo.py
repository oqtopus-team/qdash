"""T2 Hahn echo: x90, half the wait, x180, half the wait, x90, as a native QUA program."""

from __future__ import annotations

from functools import cached_property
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
from qdash_qm.analysis.fitting import FitError, FitResult, fit_exponential_decay, project_iq
from qdash_qm.analysis.plotting import fit_figure
from qdash_qm.backend import BuiltProgram, ProgramBuilder, QuaProgramRequest
from qdash_qm.tasks import params
from qdash_qm.tasks.base import (
    CLOCK_CYCLE_NS,
    MIN_WAIT_NS,
    QMTask,
    check_count,
    check_scaled_peak,
    check_sweep,
    check_wait_ns,
    fit_quality,
    retune,
)
from qdash_qm.tasks.batch import QMBatchRunner
from qdash_qm.tasks.sweep import QubitSweep, batch_sweep, sweep_program

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash_qm.backend import BatchProgramBuilder

PROGRAM_NAME: Final = "qm.qua.t2_echo"
_NS_PER_US: Final = 1_000.0
# Each half of the echo wait is a QUA wait: a multiple of 4 ns of at least 16 ns.
_ECHO_GRID_NS: Final = 2 * CLOCK_CYCLE_NS
_MIN_ECHO_NS: Final = 2 * MIN_WAIT_NS


def t2_echo_program(
    *,
    delays_ns: tuple[int, ...],
    n_avg: int,
    relaxation_ns: int,
    half_pi_operation: str = "x90",
    pi_operation: str = "x180",
    drive_frequency_hz: float | None = None,
    readout_frequency_hz: float | None = None,
    readout_operation: str = "readout",
) -> ProgramBuilder:
    """Return the builder of the Hahn echo program for the given total echo waits.

    Each point waits half its total delay before and after the refocusing ``x180``; the
    pulse durations are not counted in the delay.

    Raises:
        ValueError: When building, if an operation is missing or would clip, or a stored
            frequency leaves the OPX range.

    """

    def build(qubit: Any) -> BuiltProgram:
        sweep = _echo_sweep(
            qubit,
            drive_frequency_hz=drive_frequency_hz,
            readout_frequency_hz=readout_frequency_hz,
            half_pi_operation=half_pi_operation,
            pi_operation=pi_operation,
        )
        program = sweep_program(
            [sweep],
            variable="int",
            values=[d // _ECHO_GRID_NS for d in delays_ns],
            n_avg=n_avg,
            relaxation_ns=relaxation_ns,
            readout_operation=readout_operation,
            stream_names=[("I", "Q")],
        )
        return BuiltProgram(program=program, metadata=dict(sweep.metadata))

    return build


def _echo_sweep(
    qubit: Any,
    *,
    drive_frequency_hz: float | None,
    readout_frequency_hz: float | None,
    half_pi_operation: str = "x90",
    pi_operation: str = "x180",
) -> QubitSweep:
    for operation in (half_pi_operation, pi_operation):
        check_scaled_peak(qubit.xy, operation, (1.0,))

    def drive(qubit: Any, half: Any) -> None:
        xy = qubit.xy
        xy.play(half_pi_operation)
        xy.wait(half)
        xy.play(pi_operation)
        xy.wait(half)
        xy.play(half_pi_operation)

    retuning = retune(
        qubit, drive_frequency_hz=drive_frequency_hz, readout_frequency_hz=readout_frequency_hz
    )
    return QubitSweep(qubit, drive, retuning, retuning.metadata)


def t2_echo_batch_program(requests: Sequence[QuaProgramRequest]) -> BatchProgramBuilder:
    """Return the builder of one Hahn echo program on the qubits of ``requests`` at once.

    Each qubit keeps its own stored drive and readout frequencies.

    Raises:
        ValueError: If the requests differ in repetitions or relaxation.

    """
    return batch_sweep(
        requests,
        lambda qubit, request: _echo_sweep(
            qubit,
            drive_frequency_hz=request.parameters["qubit_frequency_hz"],
            readout_frequency_hz=request.parameters["readout_frequency_hz"],
        ),
        variable="int",
        values=[int(d) // _ECHO_GRID_NS for d in requests[0].axes["delay_ns"]],
    )


class CheckT2Echo(QMTask):
    """Measure the Hahn echo coherence time with a native QUA program."""

    name: str = "CheckT2Echo"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs a QUA Hahn echo program (x90, half the wait, x180, half the wait, x90) with "
            "a swept total wait, averaging on the controller. It projects the averaged IQ onto "
            "its principal axis, fits an exponential decay, and writes T2 echo in "
            "microseconds."
        ),
        when_to_use=(
            "Run it once the QuAM state holds calibrated x90 and x180 pulses, to characterize "
            "or track the echo coherence time."
        ),
        prerequisites=(
            "A QuAM qubit for the qid with xy and resonator channels.",
            (
                "Calibrated x90 and x180 operations on the xy channel and a readout operation on "
                "the resonator."
            ),
            "Optionally, qubit_frequency and readout_frequency stored by earlier tasks.",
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
            default=(32, 120_032, 3_000),
            description="Total echo wait, split evenly around the x180, as [start, stop, step]",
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
        params.t2_echo.with_description("T2 echo fitted from the decay of the projected IQ signal"),
    )

    @override
    def build_request(self, qubit: str) -> QuaProgramRequest:
        """Validate the echo waits against QUA timing rules and return the request.

        Raises:
            ValueError: If a total wait is not a multiple of 8 ns of at least 32 ns, so that
                each half is a valid QUA wait, or a count is invalid.

        """
        delays_ns = check_sweep("delay_range", self.run_int_sweep("delay_range"))
        if delays_ns[0] < _MIN_ECHO_NS or any(d % _ECHO_GRID_NS for d in delays_ns):
            raise ValueError(
                f"delay_range must be multiples of {_ECHO_GRID_NS} ns of at least "
                f"{_MIN_ECHO_NS} ns, so each half is a valid QUA wait"
            )
        n_avg = check_count("n_avg", self.run_int("n_avg"))
        relaxation_ns = check_wait_ns("relaxation_ns", self.run_int("relaxation_ns"))
        drive_hz = self.inputs.get(params.qubit_frequency, unit=Unit.Hz)
        readout_hz = self.inputs.get(params.readout_frequency, unit=Unit.Hz)
        return QuaProgramRequest(
            name=PROGRAM_NAME,
            qubit=qubit,
            build=t2_echo_program(
                delays_ns=delays_ns,
                n_avg=n_avg,
                relaxation_ns=relaxation_ns,
                drive_frequency_hz=drive_hz,
                readout_frequency_hz=readout_hz,
            ),
            axes={"delay_ns": np.asarray(delays_ns, dtype=np.float64)},
            parameters={
                "n_avg": n_avg,
                "relaxation_ns": relaxation_ns,
                "qubit_frequency_hz": drive_hz,
                "readout_frequency_hz": readout_hz,
            },
        )

    @override
    def batch_program(self, requests: Sequence[QuaProgramRequest]) -> BatchProgramBuilder:
        return t2_echo_batch_program(requests)

    @cached_property
    @override
    def batch_runner(self) -> QMBatchRunner:
        """Measures a batch's qubits simultaneously, in one Hahn echo program per run setting."""
        return QMBatchRunner(self)

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        qm_backend = self.qm_backend(backend)
        request = self.build_request(qm_backend.resolve_qubit(qid))
        return RunResult(raw_result=qm_backend.run_qua_program(request))

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        """Fit the echo decay and store T2 echo, or reject a fit that cannot be trusted."""
        result = self.program_result(run_result)
        delays_ns = np.asarray(result.request.axes["delay_ns"])
        iq = result.iq()
        signal = iq.real
        fit: FitResult | None = None
        problem: str | None
        try:
            signal = project_iq(iq)
            fit = fit_exponential_decay(delays_ns, signal)
        except FitError as e:
            problem = f"the echo data cannot be fitted: {e}"
        else:
            problem = self.check_fit(fit, "tau")
        t2_us = None if fit is None else fit.params["tau"] / _NS_PER_US
        figure = fit_figure(
            title=f"T2 echo {qid} ({result.request.qubit})",
            x=delays_ns,
            y=signal,
            x_title="Total echo delay (μs)",
            y_title="Projected IQ signal (a.u.)",
            fit=fit,
            x_scale=1 / _NS_PER_US,
            marker=t2_us,
            marker_label="T2 echo",
        )
        quality = fit_quality(fit)
        if problem is not None or fit is None or t2_us is None:
            return self.reject(
                self.rejection(qid, problem or "no fit"), figures=[figure], quality_metrics=quality
            )
        if t2_us <= 0:
            return self.reject(
                self.rejection(qid, f"the fitted T2 echo {t2_us} μs is not positive"),
                figures=[figure],
                quality_metrics=quality,
            )
        error = fit.errors["tau"]
        return self.accept(
            outputs={params.t2_echo: (t2_us, None if error is None else error / _NS_PER_US)},
            figures=[figure],
            quality_metrics=quality,
        )
