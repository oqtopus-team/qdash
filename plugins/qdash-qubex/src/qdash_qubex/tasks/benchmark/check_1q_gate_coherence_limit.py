from typing import ClassVar

from qubex.analysis.util import calc_1q_gate_coherence_limit
from typing_extensions import override

from qdash.plugin_sdk import (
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
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks import params
from qdash_qubex.tasks._runtime.output_units import from_ns, to_ns
from qdash_qubex.tasks.base import QubexTask
from qdash_qubex.tasks.benchmark._coherence_limit import make_gate_time_sweep_figure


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
        # Qubex takes T1 and T2 in ns, the unit of gate_time.
        t1_ns = to_ns(self._get_calibration_value("t1_average"), Unit.us)
        t2_ns = to_ns(self._get_calibration_value("t2_echo_average"), Unit.us)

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
                f"(T1={from_ns(t1_ns, Unit.us):.1f} μs, T2={from_ns(t2_ns, Unit.us):.1f} μs)"
            ),
        )
        return PostProcessResult(output_parameters=output_parameters, figures=[fig])
