from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, ClassVar

import numpy as np
from typing_extensions import override

from qdash.common.units import Unit
from qdash.datamodel.parameter_spec import inputs, outputs
from qdash.datamodel.task import (
    InputParameterSpec,
    OutputParameterSpec,
    RunParameterSpec,
    TaskDocumentation,
)
from qdash.workflow.calibtasks.base import PostProcessResult, RunResult
from qdash_qibocal import params
from qdash_qibocal.backend import finite_or_none
from qdash_qibocal.tasks.base import QibocalTask, qubit_entry, signal_figure
from qdash_qibocal.units import ns_to_us

if TYPE_CHECKING:
    from qdash.workflow.backends.base import BaseBackend

_FIT_PARAMETER_COUNT = 3


def _value_and_error(entry: Any) -> tuple[float | None, float | None]:
    """Split a Qibocal fit entry, a value or a ``[value, error]`` pair."""
    if isinstance(entry, Sequence) and not isinstance(entry, str):
        value = finite_or_none(entry[0]) if len(entry) > 0 else None
        error = finite_or_none(entry[1]) if len(entry) > 1 else None
        return value, error
    return finite_or_none(entry), None


def _decay_curve(fitted: Any, waits_ns: np.ndarray) -> np.ndarray | None:
    """Evaluate Qibocal's T1 model ``p0 - p1 * exp(-t / p2)`` over ``waits_ns``."""
    if not isinstance(fitted, Sequence) or len(fitted) != _FIT_PARAMETER_COUNT:
        return None
    p0, p1, p2 = (finite_or_none(value) for value in fitted)
    if p0 is None or p1 is None or p2 is None or p2 == 0:
        return None
    return p0 - p1 * np.exp(-waits_ns / p2)


class CheckT1(QibocalTask):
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
        "shots": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=1024,
            description="Number of shots per delay point",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.t1,
    )

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        start, stop, step = (int(v) for v in self.run_value("delay_range"))
        return self.run_protocol(
            backend,
            qid,
            {
                "delay_before_readout_start": start,
                "delay_before_readout_end": stop,
                "delay_before_readout_step": step,
                "nshots": self.run_value("shots"),
            },
        )

    @override
    def postprocess(
        self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        output = self.protocol_output(run_result)
        target = self.qibocal_backend(backend).target(qid)
        trace = qubit_entry(output.data.data, target)
        waits_ns = np.asarray(trace.wait, dtype=float)
        try:
            t1_ns, t1_err_ns = _value_and_error(qubit_entry(output.results.t1, target))
            fitted = qubit_entry(output.results.fitted_parameters, target)
        except KeyError:
            t1_ns, t1_err_ns, fitted = None, None, None
        fit_y = _decay_curve(fitted, waits_ns)
        figure = signal_figure(
            title=f"T1 Q{qid}",
            x=[ns_to_us(wait) for wait in waits_ns],
            y=trace.signal,
            x_title="Delay before readout (μs)",
            y_title="Signal (a.u.)",
            fit_x=None if fit_y is None else [ns_to_us(wait) for wait in waits_ns],
            fit_y=fit_y,
        )
        if t1_ns is None or t1_ns <= 0:
            return PostProcessResult(
                output_parameters={},
                figures=[figure],
                validation_error=f"T1 fit failed for qid={qid}",
            )
        self.output_parameters["t1"].value = ns_to_us(t1_ns)
        self.output_parameters["t1"].error = None if t1_err_ns is None else ns_to_us(t1_err_ns)
        return PostProcessResult(
            output_parameters=self.attach_execution_id(execution_id), figures=[figure]
        )
