from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, ClassVar

import numpy as np
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    PreFitRawData,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    TaskRunParams,
    Unit,
    inputs,
    outputs,
    run_param,
)
from qdash_qibocal_emulator.tasks import params
from qdash_qibocal_emulator.tasks.base import (
    ProtocolRequest,
    QibocalEmulatorTask,
    finite_or_none,
    fitted_entry,
    polar_complex,
    qubit_entry,
    signal_figure,
)
from qdash_qibocal_emulator.tasks.fits import decay_curve
from qdash_qibocal_emulator.units import ns_to_us


def _value_and_error(entry: Any) -> tuple[float | None, float | None]:
    """Split a Qibocal fit entry, a value or a ``[value, error]`` pair."""
    if isinstance(entry, Sequence) and not isinstance(entry, str):
        value = finite_or_none(entry[0]) if len(entry) > 0 else None
        error = finite_or_none(entry[1]) if len(entry) > 1 else None
        return value, error
    return finite_or_none(entry), None


if TYPE_CHECKING:
    from qdash_qibocal_emulator.backend import ProtocolOutput, QubitTarget


class CheckT1(QibocalEmulatorTask):
    """Measure the energy relaxation time with Qibocal ``t1_signal``."""

    name: str = "CheckT1"
    task_type: str = "qubit"
    protocol: ClassVar[str] = "t1_signal"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Applies the calibrated pi pulse, sweeps the delay before readout with Qibocal "
            "t1_signal, fits the exponential decay, and writes t1 in microseconds."
        ),
        when_to_use="Run it after CheckRabi to characterize or track T1.",
        prerequisites=(
            "pi_amplitude and pi_duration stored by CheckRabi.",
            "qubit_frequency and readout_frequency stored for the qubit.",
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.qubit_frequency,
        params.readout_frequency,
        params.pi_amplitude,
        params.pi_duration,
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "delay_range": RunParameterSpec(
            unit=Unit.ns,
            value_type="np.arange",
            default=(16, 200_000, 4_000),
            description="Delay before readout as [start, stop, step] in ns",
        ),
    }

    class RunParams(TaskRunParams):
        shots: int = run_param(1024, description="Number of shots per delay point")

    run_params = RunParams.bind()

    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.t1,
    )

    @override
    def build_request(self) -> ProtocolRequest:
        run_params = self.run_params
        start, stop, step = self.integer_run_bounds("delay_range")
        return self.protocol_request(
            {
                "delay_before_readout_start": start,
                "delay_before_readout_end": stop,
                "delay_before_readout_step": step,
                "nshots": run_params.shots,
            },
        )

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return self.run_protocol(backend, qid, self.build_request())

    @override
    def pre_fit_raw_data(self, output: ProtocolOutput, target: QubitTarget) -> PreFitRawData:
        """Return the complex readout response against the delay before readout in ns."""
        trace = qubit_entry(output.data.data, target)
        return self.raw_data(
            target, polar_complex(trace.signal, trace.phase), {"delay_ns": trace.wait}
        )

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        output = self.protocol_output(run_result)
        target = self.qibocal_backend(backend).target(qid)
        trace = qubit_entry(output.data.data, target)
        waits_ns = np.asarray(trace.wait, dtype=float)
        try:
            t1_ns, t1_err_ns = _value_and_error(qubit_entry(output.results.t1, target))
        except KeyError:
            t1_ns, t1_err_ns = None, None
        fit_y = decay_curve(fitted_entry(output.results, target), waits_ns)
        waits_us = [ns_to_us(wait) for wait in waits_ns]
        figure = signal_figure(
            title=f"T1 Q{qid}",
            x=waits_us,
            y=trace.signal,
            x_title="Delay before readout (μs)",
            y_title="Signal (a.u.)",
            fit_x=None if fit_y is None else waits_us,
            fit_y=fit_y,
        )
        if t1_ns is None or t1_ns <= 0:
            return self.reject(f"T1 fit failed for qid={qid}", figures=[figure])
        t1_err_us = None if t1_err_ns is None else ns_to_us(t1_err_ns)
        return self.accept(outputs={params.t1: (ns_to_us(t1_ns), t1_err_us)}, figures=[figure])
