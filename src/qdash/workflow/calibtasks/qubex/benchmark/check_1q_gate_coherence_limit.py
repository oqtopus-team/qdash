from typing import ClassVar

from qubex.analysis.util import calc_1q_gate_coherence_limit
from typing_extensions import override

from qdash.common.units import Unit
from qdash.datamodel.parameter_spec import inputs, outputs
from qdash.datamodel.task import (
    InputParameterSpec,
    OutputParameterSpec,
    RunParameterSpec,
    TaskDocumentation,
)
from qdash.workflow.backends.qubex import QubexBackend
from qdash.workflow.calibtasks.base import (
    PostProcessResult,
    RunResult,
)
from qdash.workflow.calibtasks.qubex import params
from qdash.workflow.calibtasks.qubex.base import QubexTask
from qdash.workflow.calibtasks.qubex.benchmark._coherence_limit import make_gate_time_sweep_figure


class Check1QGateCoherenceLimit(QubexTask):
    """Task to calculate 1Q gate coherence limit from T1, T2, and gate duration."""

    name: str = "Check1QGateCoherenceLimit"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Computes the coherence-limited single-qubit gate fidelity from stored t1_average "
            "and t2_echo_average and a gate time (drag_hpi_duration run parameter, 16 ns by "
            "default). It measures nothing."
        ),
        when_to_use=(
            "Run it after CheckT1Average and CheckT2EchoAverage to compare benchmarked fidelity"
            " with the decoherence limit."
        ),
        prerequisites=(
            "t1_average and t2_echo_average stored by CheckT1Average and CheckT2EchoAverage.",
        ),
    )

    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.t1_average,
        params.t2_echo_average,
    )

    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "drag_hpi_duration": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=16,
            description="DRAG half-pi pulse duration",
        ),
    }

    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.one_qubit_gate_coherence_limit,
    )

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        gate_time = self.run_parameters["drag_hpi_duration"].get_value()
        t1_us = self._get_calibration_value("t1_average")
        t2_us = self._get_calibration_value("t2_echo_average")

        # Convert μs to ns to match gate_time unit
        t1_ns = t1_us * 1000
        t2_ns = t2_us * 1000

        result = calc_1q_gate_coherence_limit(
            gate_time=gate_time,
            t1=t1_ns,
            t2=t2_ns,
        )
        return RunResult(
            raw_result={
                "fidelity": result["fidelity"],
                "gate_time": gate_time,
                "t1_ns": t1_ns,
                "t2_ns": t2_ns,
            }
        )

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        result = run_result.raw_result
        self.output_parameters["one_qubit_gate_coherence_limit"].value = result["fidelity"]
        output_parameters = self.attach_execution_id(execution_id)
        t1_ns = result["t1_ns"]
        t2_ns = result["t2_ns"]
        fig = make_gate_time_sweep_figure(
            gate_time=result["gate_time"],
            fidelity=result["fidelity"],
            coherence_limit=lambda gt: calc_1q_gate_coherence_limit(
                gate_time=gt, t1=t1_ns, t2=t2_ns
            )["fidelity"],
            title=(
                f"1Q Gate Coherence Limit - {qid} "
                f"(T1={t1_ns / 1000:.1f} μs, T2={t2_ns / 1000:.1f} μs)"
            ),
        )
        return PostProcessResult(output_parameters=output_parameters, figures=[fig])
