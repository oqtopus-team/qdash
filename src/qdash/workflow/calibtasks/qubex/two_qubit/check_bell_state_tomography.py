from typing import Any, ClassVar

import plotly.graph_objects as go
from plotly.subplots import make_subplots
from qubex.experiment.experiment_constants import CALIBRATION_SHOTS
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL
from typing_extensions import override

from qdash.common.units import Unit
from qdash.datamodel.parameter_spec import inputs, outputs
from qdash.datamodel.task import (
    InputParameterSpec,
    OutputParameterSpec,
    RunParameterSpec,
    TaskDocumentation,
)
from qdash.workflow.calibtasks.base import (
    PostProcessResult,
    RunResult,
)
from qdash.workflow.calibtasks.qubex import params
from qdash.workflow.calibtasks.qubex.base import (
    QubexTask,
    readout_duration_run_parameter,
)
from qdash.workflow.engine.backend.qubex import QubexBackend


class CheckBellStateTomography(QubexTask):
    """Task to check the bell state tomography."""

    name: str = "CheckBellStateTomography"
    task_type: str = "coupling"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Prepares a Bell state with the stored ZX90 gate, measures it in all nine Pauli "
            "basis pairs with readout mitigation, reconstructs the density matrix by linear "
            "inversion, and writes bell_state_fidelity."
        ),
        when_to_use=(
            "Run it after CreateZX90 to quantify entanglement quality, including state "
            "preparation and readout effects that interleaved benchmarking excludes."
        ),
        prerequisites=(
            (
                "The coupling qid is control-target; control-qubit and target-qubit inputs are "
                "read from each qubit's stored calibration."
            ),
            (
                "DRAG half-pi pulses (CreateDRAGHPIPulse) on both qubits and a DRAG pi pulse "
                "(CreateDRAGPIPulse) on the control qubit."
            ),
            (
                "CR and ZX90 parameters (cr_*, cancel_*, rotary_amplitude, zx_rotation_rate, "
                "zx90_gate_time) stored by CreateZX90 for the pair."
            ),
        ),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=CALIBRATION_SHOTS,
            description="Number of shots",
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=DEFAULT_INTERVAL,
            description="Time interval",
        ),
    }

    # Input parameters from control and target qubits
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        # CR parameters (from previous calibration)
        params.cr_duration.role("coupling"),
        params.cr_amplitude.role("control"),
        params.cr_phase.role("control"),
        params.cr_beta.role("control"),
        params.cancel_amplitude.role("target"),
        params.cancel_phase.role("target"),
        params.cancel_beta.role("target"),
        params.rotary_amplitude.role("control"),
        params.zx_rotation_rate.role("coupling"),
        params.cr_ramptime.role("coupling"),
        params.zx90_gate_time.role("coupling"),
        # Control qubit parameters
        control_qubit_frequency=params.control_frequency.role("control").or_default(
            0, fallback_parameter_names=("qubit_frequency",)
        ),
        control_drag_hpi_amplitude=params.drag_hpi_amplitude.role("control"),
        control_drag_hpi_duration=params.drag_hpi_duration.role("control").required(
            parameter_aliases=("drag_hpi_length",)
        ),
        control_drag_hpi_beta=params.drag_hpi_beta.role("control"),
        control_drag_pi_amplitude=params.drag_pi_amplitude.role("control"),
        control_drag_pi_duration=params.drag_pi_duration.role("control").required(
            parameter_aliases=("drag_pi_length",)
        ),
        control_drag_pi_beta=params.drag_pi_beta.role("control"),
        control_readout_frequency=params.readout_frequency.role("control").or_default(
            0, fallback_parameter_names=("resonator_frequency",)
        ),
        control_readout_amplitude=params.readout_amplitude.role("control").or_default(0),
        # Target qubit parameters
        target_qubit_frequency=params.control_frequency.role("target").or_default(
            0, fallback_parameter_names=("qubit_frequency",)
        ),
        target_drag_hpi_amplitude=params.drag_hpi_amplitude.role("target"),
        target_drag_hpi_duration=params.drag_hpi_duration.role("target").required(
            parameter_aliases=("drag_hpi_length",)
        ),
        target_drag_hpi_beta=params.drag_hpi_beta.role("target"),
        target_readout_frequency=params.readout_frequency.role("target").or_default(
            0, fallback_parameter_names=("resonator_frequency",)
        ),
        target_readout_amplitude=params.readout_amplitude.role("target").or_default(0),
    )

    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.bell_state_fidelity.role("coupling"),
    )

    def make_figure(self, result: dict[str, Any], label: str) -> go.Figure:
        """Create a figure from the result."""
        # Assuming result contains a 'figure' key with the figure data
        fig = make_subplots(
            rows=1,
            cols=2,
            subplot_titles=("Re", "Im"),
        )

        # Real part
        fig.add_trace(
            go.Heatmap(
                z=result["density_matrix"].real,
                zmin=-1,
                zmax=1,
                colorscale="RdBu_r",
            ),
            row=1,
            col=1,
        )

        # Imaginary part
        fig.add_trace(
            go.Heatmap(
                z=result["density_matrix"].imag,
                zmin=-1,
                zmax=1,
                colorscale="RdBu_r",
            ),
            row=1,
            col=2,
        )
        fig.update_layout(
            title=f"Bell state tomography: {label}",
            annotations=[
                {
                    "x": 0.5,
                    "y": 1.05,
                    "xref": "paper",
                    "yref": "paper",
                    "text": f"Fidelity: {result['fidelity']:.2f}",
                    "showarrow": False,
                }
            ],
            xaxis1={
                "tickmode": "array",
                "tickvals": [0, 1, 2, 3],
                "ticktext": ["00", "01", "10", "11"],
                "scaleanchor": "y1",
                "tickangle": 0,
            },
            yaxis1={
                "tickmode": "array",
                "tickvals": [0, 1, 2, 3],
                "ticktext": ["00", "01", "10", "11"],
                "scaleanchor": "x1",
                "autorange": "reversed",
            },
            xaxis2={
                "tickmode": "array",
                "tickvals": [0, 1, 2, 3],
                "ticktext": ["00", "01", "10", "11"],
                "scaleanchor": "y2",
                "tickangle": 0,
            },
            yaxis2={
                "tickmode": "array",
                "tickvals": [0, 1, 2, 3],
                "ticktext": ["00", "01", "10", "11"],
                "scaleanchor": "x2",
                "autorange": "reversed",
            },
            width=600,
            height=356,
            margin={"l": 70, "r": 70, "t": 90, "b": 70},
        )
        return fig

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        exp = self.get_experiment(backend)
        label = "-".join(
            [exp.get_qubit_label(int(q)) for q in qid.split("-")]
        )  # e.g., "0-1" → "Q00-Q01"
        result = run_result.raw_result
        self.output_parameters["bell_state_fidelity"].value = result["fidelity"]
        output_parameters = self.attach_execution_id(execution_id)
        result["figure"] = self.make_figure(result, label)
        figures: list[Any] = [result["figure"]]
        raw_data: list[Any] = []
        return PostProcessResult(
            output_parameters=output_parameters, figures=figures, raw_data=raw_data
        )

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        control, target = (
            exp.get_qubit_label(int(q)) for q in qid.split("-")
        )  # e.g., "0-1" → "Q00","Q01"
        x180 = {control: exp.drag_pi_pulse[control]}
        zx90 = exp.zx90(control, target, x180=x180, **self._resolved_zx90_kwargs())
        result = exp.bell_state_tomography(
            control,
            target,
            zx90=zx90,
            n_shots=self.run_parameters["shots"].get_value(),
            shot_interval=self.run_parameters["interval"].get_value(),
        )
        self.save_calibration(backend)
        return RunResult(raw_result=result)
