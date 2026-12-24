from functools import cached_property
from typing import ClassVar

import numpy as np
from qubex.measurement.measurement_defaults import (
    DEFAULT_INTERVAL,
    DEFAULT_SHOTS,
)
from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    RunResult,
    TaskDocumentation,
    TaskRunParams,
    Unit,
    inputs,
    outputs,
    run_param,
    sweep_param,
)
from qdash_qubex import params
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks._multiplexed.one_qubit import (
    OneQubitBatchRunner,
)
from qdash_qubex.tasks._runtime.fit_quality import reports_fit_r2
from qdash_qubex.tasks._runtime.output_units import from_ns
from qdash_qubex.tasks.base import (
    QubexTask,
    readout_duration_param,
    required_rabi_normalization_inputs,
)


class CheckT2Echo(QubexTask):
    """Task to check the T2 echo time."""

    name: str = "CheckT2Echo"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Measures the Hahn echo coherence time with a half-pi pulse, a Y pi pulse at mid "
            "delay, and a final half-pi pulse over a logarithmic delay sweep, then writes "
            "t2_echo in microseconds."
        ),
        when_to_use=(
            "Run it to characterize dephasing with low-frequency noise refocused; compare with "
            "CheckRamsey's T2*. Use CheckT2EchoAverage for repeated statistics."
        ),
        prerequisites=(
            (
                "Rabi parameters from a CheckRabi run under the current readout_duration, with "
                "rabi_r2 at or above the R² threshold; they normalize the IQ data."
            ),
            "hpi_amplitude and hpi_duration stored by CreateHPIPulse.",
            "pi_amplitude and pi_duration stored by CreatePIPulse.",
            (
                "control_frequency (or qubit_frequency), readout_frequency (or "
                "resonator_frequency), and readout_amplitude are stored for the qubit."
            ),
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.control_frequency.required(fallback_parameter_names=("qubit_frequency",)),
        params.hpi_amplitude,
        params.hpi_duration,
        params.pi_amplitude,
        params.pi_duration.required(parameter_aliases=("pi_length",)),
        params.readout_amplitude,
        params.readout_frequency.required(fallback_parameter_names=("resonator_frequency",)),
        # RabiParam normalizes measured IQ values; its readout duration is validated.
        **required_rabi_normalization_inputs(),
    )

    class RunParams(TaskRunParams):
        readout_duration: float = readout_duration_param()
        time_range: tuple[float, ...] = sweep_param(
            "np.logspace",
            (np.log10(300), np.log10(100 * 1000), 51),
            unit=Unit.ns,
            description="Time range for T2 echo time",
        )
        shots: int = run_param(
            DEFAULT_SHOTS,
            unit=Unit.none,
            description="Number of shots for T2 echo time",
        )
        interval: int = run_param(
            DEFAULT_INTERVAL,
            unit=Unit.ns,
            description="Time interval for T2 echo time",
        )

    run_params = RunParams.bind()

    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.t2_echo,
    )

    @override
    @reports_fit_r2
    def postprocess(
        self, backend: QubexBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        label = self.get_qubit_label(backend, qid)
        result = run_result.raw_result
        data = result.data[label]
        return self.accept(
            outputs={"t2_echo": (from_ns(data.t2, Unit.us), from_ns(data.t2_err, Unit.us))},
            figures=[data.fit()["fig"]],
        )

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        with self.session_overrides(
            backend,
            readout_amplitude={label: self.inputs[params.readout_amplitude]},
            frequencies=self._control_frequency_override(backend, qid),
        ):
            result = exp.t2_experiment(
                [label],
                time_range=np.asarray(self.run_params.time_range),
                pi_cpmg=exp.pi_pulse[label].shifted(np.pi / 2),
                n_shots=self.run_params.shots,
                shot_interval=self.run_params.interval,
                save_image=False,
            )

        return RunResult(raw_result=result)

    @cached_property
    @override
    def batch_runner(self) -> OneQubitBatchRunner:
        """Runs every batch, each qubit of a group on its own.

        Qubex's t2_experiment refocuses every target with one shared pi_cpmg
        waveform, while ``run`` uses each qubit's own pi pulse.
        """
        return OneQubitBatchRunner(self)
