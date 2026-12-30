"""Measure static ZZ interaction with Qubex JAZZ."""

from functools import cached_property
from typing import Any, ClassVar

import numpy as np
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL, DEFAULT_SHOTS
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
from qdash_qubex import params
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks._multiplexed.two_qubit import TwoQubitBatchRunner
from qdash_qubex.tasks._runtime.fit_quality import optional_r2, reports_fit_r2
from qdash_qubex.tasks._runtime.output_units import from_ghz
from qdash_qubex.tasks._runtime.validation import finite_value_error
from qdash_qubex.tasks.base import (
    QubexTask,
    readout_duration_run_parameter,
    required_rabi_normalization_inputs,
)


class CheckJAZZ(QubexTask):
    """Measure ZZ for a coupling; the first qid is measured, the second is the spectator."""

    name: str = "CheckJAZZ"
    task_type: str = "coupling"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Measures the static ZZ interaction with a JAZZ echo sequence (Ramsey on the "
            "measured qubit with simultaneous pi pulses on both qubits) and writes the signed "
            "static_zz_interaction in kHz."
        ),
        when_to_use=(
            "Run it to quantify residual ZZ crosstalk on a coupling. Use CheckCouplingStrength "
            "instead to also estimate the qubit-qubit coupling strength."
        ),
        prerequisites=(
            "The first qid is the measured qubit and the second the spectator.",
            (
                "Both qubits have Rabi parameters, control_frequency (or qubit_frequency), "
                "hpi_amplitude, hpi_duration, readout_frequency (or resonator_frequency), and "
                "readout_amplitude stored."
            ),
        ),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=DEFAULT_INTERVAL,
            description="Time interval between shots",
        ),
        "time_range": RunParameterSpec(
            unit=Unit.ns,
            value_type="np.arange",
            default=(0, 20001, 400),
            description="Wait time in each half of the JAZZ echo sequence",
        ),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=DEFAULT_SHOTS,
            description="Number of shots",
        ),
    }

    # Input parameters from control and target qubits
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        **required_rabi_normalization_inputs(prefix="control_", qid_role="control"),
        control_qubit_frequency=params.control_frequency.role("control").required(
            fallback_parameter_names=("qubit_frequency",)
        ),
        control_hpi_amplitude=params.hpi_amplitude.role("control"),
        control_hpi_duration=params.hpi_duration.role("control"),
        control_readout_frequency=params.readout_frequency.role("control").required(
            fallback_parameter_names=("resonator_frequency",)
        ),
        control_readout_amplitude=params.readout_amplitude.role("control"),
        **required_rabi_normalization_inputs(prefix="target_", qid_role="target"),
        target_qubit_frequency=params.control_frequency.role("target").required(
            fallback_parameter_names=("qubit_frequency",)
        ),
        target_hpi_amplitude=params.hpi_amplitude.role("target"),
        target_hpi_duration=params.hpi_duration.role("target"),
        target_readout_frequency=params.readout_frequency.role("target").required(
            fallback_parameter_names=("resonator_frequency",)
        ),
        target_readout_amplitude=params.readout_amplitude.role("target"),
    )

    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.static_zz_interaction.role("coupling"),
    )

    @override
    def fit_r2(self, backend: QubexBackend, qid: str, result: Any) -> float | None:
        """The R² Qubex reports in ``result.data["r2"]``, or ``None``."""
        return optional_r2(result.data.get("r2"))

    @override
    @reports_fit_r2
    def postprocess(
        self, backend: QubexBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        data = run_result.raw_result.data
        zeta = data.get("zeta")
        figures = [figure] if (figure := data.get("fig")) is not None else []
        # Qubex reports zeta in GHz; QDash stores static ZZ in kHz.
        static_zz = from_ghz(zeta, Unit.kHz)
        error = finite_value_error(zeta, "static_zz_interaction")
        if error is not None or static_zz is None:
            return self.reject(error or "static_zz_interaction is missing", figures=figures)
        return self.accept(outputs={"static_zz_interaction": static_zz}, figures=figures)

    @cached_property
    @override
    def batch_runner(self) -> TwoQubitBatchRunner:
        """Runs a batch of couplings in one session, saving the note once at its end."""
        return TwoQubitBatchRunner(self)

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        measured, spectator = self.get_coupling_labels(backend, qid)
        result = exp.jazz_experiment(
            target_qubit=measured,
            spectator_qubit=spectator,
            time_range=np.asarray(self.run_sweep("time_range")),
            x90={measured: exp.hpi_pulse[measured]},
            x180={
                measured: exp.hpi_pulse[measured].repeated(2),
                spectator: exp.hpi_pulse[spectator].repeated(2),
            },
            n_shots=self.run_int("shots"),
            shot_interval=self.run_int("interval"),
            plot=False,
        )
        return RunResult(raw_result=result)
