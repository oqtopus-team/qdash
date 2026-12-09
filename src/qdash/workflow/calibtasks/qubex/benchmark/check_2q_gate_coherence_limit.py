from typing import ClassVar

from qubex.analysis.util import calc_2q_gate_coherence_limit
from typing_extensions import override

from qdash.datamodel.parameter_spec import inputs, outputs
from qdash.datamodel.task import (
    InputParameterSpec,
    OutputParameterSpec,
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


class Check2QGateCoherenceLimit(QubexTask):
    """Task to calculate 2Q gate coherence limit from T1, T2, and gate duration."""

    name: str = "Check2QGateCoherenceLimit"
    task_type: str = "coupling"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Computes the coherence-limited two-qubit gate fidelity from both qubits' "
            "t1_average and t2_echo_average and the pair's zx90_gate_time. It measures nothing."
        ),
        when_to_use=(
            "Run it after CreateZX90 and the averaged coherence tasks to compare ZX90 "
            "benchmarking with the decoherence limit."
        ),
        prerequisites=(
            "zx90_gate_time stored by CreateZX90; the task fails when it is missing.",
            (
                "t1_average and t2_echo_average stored for both qubits; missing values default "
                "to 0 and give no meaningful limit."
            ),
        ),
    )

    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.zx90_gate_time.role("coupling").or_default(0),
        control_t1_average=params.t1_average.role("control").or_default(0),
        control_t2_echo_average=params.t2_echo_average.role("control").or_default(0),
        target_t1_average=params.t1_average.role("target").or_default(0),
        target_t2_echo_average=params.t2_echo_average.role("target").or_default(0),
    )

    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.two_qubit_gate_coherence_limit.role("coupling"),
    )

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        gate_time = self._get_calibration_value("zx90_gate_time")
        if gate_time <= 0:
            raise ValueError(
                f"zx90_gate_time is {gate_time} for {qid}. Skipping coherence limit calculation."
            )

        control_t1_us = self._get_calibration_value("control_t1_average")
        control_t2_us = self._get_calibration_value("control_t2_echo_average")
        target_t1_us = self._get_calibration_value("target_t1_average")
        target_t2_us = self._get_calibration_value("target_t2_echo_average")

        # Convert μs to ns to match gate_time unit
        control_t1_ns = control_t1_us * 1000
        control_t2_ns = control_t2_us * 1000
        target_t1_ns = target_t1_us * 1000
        target_t2_ns = target_t2_us * 1000

        result = calc_2q_gate_coherence_limit(
            gate_time=gate_time,
            t1=(control_t1_ns, target_t1_ns),
            t2=(control_t2_ns, target_t2_ns),
        )
        return RunResult(
            raw_result={
                "fidelity": result["fidelity"],
                "gate_time": gate_time,
                "control_t1_ns": control_t1_ns,
                "control_t2_ns": control_t2_ns,
                "target_t1_ns": target_t1_ns,
                "target_t2_ns": target_t2_ns,
            }
        )

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        result = run_result.raw_result
        self.output_parameters["two_qubit_gate_coherence_limit"].value = result["fidelity"]
        output_parameters = self.attach_execution_id(execution_id)
        control_t1_ns = result["control_t1_ns"]
        control_t2_ns = result["control_t2_ns"]
        target_t1_ns = result["target_t1_ns"]
        target_t2_ns = result["target_t2_ns"]
        fig = make_gate_time_sweep_figure(
            gate_time=result["gate_time"],
            fidelity=result["fidelity"],
            coherence_limit=lambda gt: calc_2q_gate_coherence_limit(
                gate_time=gt,
                t1=(control_t1_ns, target_t1_ns),
                t2=(control_t2_ns, target_t2_ns),
            )["fidelity"],
            title=(
                f"2Q Gate Coherence Limit - {qid}"
                f" (Ctrl T1={control_t1_ns / 1000:.1f} μs, T2={control_t2_ns / 1000:.1f} μs,"
                f" Tgt T1={target_t1_ns / 1000:.1f} μs, T2={target_t2_ns / 1000:.1f} μs)"
            ),
        )
        return PostProcessResult(output_parameters=output_parameters, figures=[fig])
