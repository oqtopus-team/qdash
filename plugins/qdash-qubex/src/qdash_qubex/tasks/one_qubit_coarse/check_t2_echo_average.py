from typing import Any, ClassVar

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
    ProgressPlan,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
    inputs,
    outputs,
)
from qdash_qubex import params
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks._runtime.figures import build_figures
from qdash_qubex.tasks._runtime.fit_quality import mean_r2, reports_fit_r2
from qdash_qubex.tasks._runtime.output_units import from_ns
from qdash_qubex.tasks.base import (
    QubexTask,
    readout_duration_run_parameter,
    required_rabi_normalization_inputs,
)
from qdash_qubex.tasks.one_qubit_coarse._repeated_coherence import (
    make_fluctuation_figure,
    mean_and_std,
)


class CheckT2EchoAverage(QubexTask):
    """Task to measure T2 echo time multiple times and compute statistics.

    Runs T2 echo measurement n_runs times, computes mean and std,
    and generates a 4-panel fluctuation analysis figure.
    """

    name: str = "CheckT2EchoAverage"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Repeats the CheckT2Echo measurement n_runs times (10 by default) and writes the "
            "mean t2_echo_average and its standard deviation t2_echo_std, with a fluctuation "
            "figure."
        ),
        when_to_use=(
            "Run it when echo coherence must be compared over time, or before the "
            "coherence-limit tasks, which read t2_echo_average."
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

    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "time_range": RunParameterSpec(
            unit=Unit.ns,
            value_type="np.logspace",
            default=(np.log10(300), np.log10(100 * 1000), 51),
            description="Time range for T2 echo time",
        ),
        "shots": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=DEFAULT_SHOTS,
            description="Number of shots for T2 echo time",
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=DEFAULT_INTERVAL,
            description="Time interval for T2 echo time",
        ),
        "n_runs": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=10,
            description="Number of T2 echo measurement repetitions",
        ),
    }

    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.t2_echo_average,
        params.t2_echo_std,
    )

    def get_progress_plan(self) -> ProgressPlan:
        """Return one progress phase per repeated T2 echo measurement."""
        n_runs = int(self.run_parameters["n_runs"].get_value())
        return ProgressPlan(n_runs, n_runs)

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        labels = [label]

        n_runs = int(self.run_parameters["n_runs"].get_value())

        t2_values = []
        t2_err_values = []
        r2_values = []
        results = []

        with self.session_overrides(
            backend,
            readout_amplitude={label: self._get_calibration_value("readout_amplitude")},
        ):
            for _ in range(n_runs):
                result = exp.t2_experiment(
                    labels,
                    time_range=self.run_parameters["time_range"].get_value(),
                    pi_cpmg=exp.pi_pulse[label].shifted(np.pi / 2),
                    n_shots=self.run_parameters["shots"].get_value(),
                    shot_interval=self.run_parameters["interval"].get_value(),
                    save_image=False,
                )
                t2_values.append(from_ns(result.data[label].t2, Unit.us))
                t2_err_values.append(from_ns(result.data[label].t2_err, Unit.us))
                r2_values.append(result.data[label].r2)
                results.append(result)

        return RunResult(
            raw_result={
                "t2_values": t2_values,
                "t2_err_values": t2_err_values,
                "r2_values": r2_values,
                "results": results,
                "label": label,
            }
        )

    @override
    def fit_r2(self, backend: QubexBackend, qid: str, result: Any) -> float | None:
        """The mean R² of the repeated T2 echo fits."""
        return mean_r2(result["r2_values"])

    @override
    @reports_fit_r2
    def postprocess(
        self, backend: QubexBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        result = run_result.raw_result

        t2_values = np.array(result["t2_values"])
        t2_err_values = np.array(result["t2_err_values"])
        r2_values = np.array(result["r2_values"])
        results = result["results"]
        label = result["label"]

        t2_mean, t2_std = mean_and_std(t2_values)

        self.output_parameters["t2_echo_average"].value = t2_mean
        self.output_parameters["t2_echo_average"].error = t2_std
        self.output_parameters["t2_echo_std"].value = t2_std

        output_parameters = self.output_parameters

        # The fluctuation summary and the per-repetition fits are built apart so one
        # failing does not drop the other.
        fluctuation, fluctuation_warnings = build_figures(
            lambda: [
                make_fluctuation_figure(
                    t2_values,
                    t2_err_values,
                    r2_values,
                    qid,
                    quantity="T2 Echo",
                    r2_threshold=self.r2_threshold,
                )
            ],
            task_name=self.name,
            qid=qid,
        )
        fits, fit_warnings = build_figures(
            lambda: [r.data[label].fit()["fig"] for r in results], task_name=self.name, qid=qid
        )

        return PostProcessResult(
            output_parameters=output_parameters,
            figures=[*fluctuation, *fits],
            warnings=[*fluctuation_warnings, *fit_warnings],
        )
