"""Quantum-efficiency measurement task."""

from __future__ import annotations

import logging
import math
from typing import TYPE_CHECKING, Any, ClassVar

import numpy as np
import numpy.typing as npt
from qubex.core import DataModel
from qubex.experiment.experiment_constants import DEFAULT_INTERVAL, DEFAULT_SHOTS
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
)
from qdash_qubex import params
from qdash_qubex.tasks._runtime.validation import (
    finite_value_error,
    require_mapping,
    validate_shots_interval,
)
from qdash_qubex.tasks.base import (
    QubexTask,
    readout_duration_param,
    required_rabi_normalization_inputs,
)

if TYPE_CHECKING:
    from qdash_qubex.backend import QubexBackend

logger = logging.getLogger(__name__)


_RESULT_NAME = "Quantum-efficiency"


class QuantumEfficiencyData(DataModel):
    """NetCDF artifact containing the compact numerical measurement result."""

    target: str
    readout_amplitudes: npt.NDArray[Any]
    quantum_efficiency: float
    quantum_efficiency_error: float
    pointwise_quantum_efficiency: npt.NDArray[Any]
    projection_method: str
    projection_weights: npt.NDArray[Any] | None
    projection_reference_amplitude: float | None
    snr_values: npt.NDArray[Any]
    snr_standard_errors: npt.NDArray[Any]
    snr_uncertainty_methods: tuple[str, ...]
    snr_signal: npt.NDArray[Any]
    snr_noise: npt.NDArray[Any]
    snr_slope: float
    snr_slope_error: float
    snr_fit_amplitudes: npt.NDArray[Any]
    snr_fit_values: npt.NDArray[Any]
    rho01: npt.NDArray[Any]
    rho01_standard_errors: npt.NDArray[Any]
    beta_m_raw: npt.NDArray[Any]
    dephasing_prefactor: float
    dephasing_prefactor_error: float
    sigma_m: float
    sigma_m_error: float
    dephasing_fit_amplitudes: npt.NDArray[Any]
    dephasing_fit_values: npt.NDArray[Any]
    early_stop_enabled: bool
    early_stopped: bool


class CheckQuantumEfficiency(QubexTask):
    """Measure the readout-chain quantum efficiency of one qubit."""

    name: str = "CheckQuantumEfficiency"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Sweeps readout amplitude and measures both the readout signal-to-noise ratio and "
            "the measurement-induced dephasing of a Ramsey superposition, then writes the "
            "quantum_efficiency from the fitted scalings."
        ),
        when_to_use="Run it during characterization to assess the readout amplifier chain.",
        prerequisites=(
            (
                "Rabi parameters from a CheckRabi run under the current readout_duration, with "
                "rabi_r2 at or above the R² threshold; they normalize the IQ data."
            ),
            "hpi_amplitude and hpi_duration stored by CreateHPIPulse.",
            (
                "control_frequency (or qubit_frequency), readout_frequency (or "
                "resonator_frequency), and readout_amplitude are stored for the qubit."
            ),
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.control_frequency.required(
            fallback_parameter_names=("qubit_frequency",), greater_than=0
        ),
        params.readout_frequency.required(
            fallback_parameter_names=("resonator_frequency",), greater_than=0
        ).with_description("Calibrated readout frequency"),
        params.readout_amplitude.required(greater_than=0, less_than_or_equal=1).with_description(
            "Calibrated readout amplitude"
        ),
        params.hpi_amplitude.required(greater_than=0).with_description(
            "Calibrated half-pi pulse amplitude"
        ),
        params.hpi_duration.required(greater_than=0).with_description(
            "Calibrated half-pi pulse duration"
        ),
        **required_rabi_normalization_inputs(),
    )

    class RunParams(TaskRunParams):
        readout_duration: float = readout_duration_param()
        amplitude_range: list[float] | None = run_param(
            None,
            unit=Unit.au,
            description=(
                "Readout-amplitude sweep. Uses Qubex's target-specific geometric default "
                "when unset."
            ),
        )
        interval: float = run_param(
            DEFAULT_INTERVAL, unit=Unit.ns, description="Interval between shots"
        )
        shots: int = run_param(
            DEFAULT_SHOTS,
            unit=Unit.au,
            description="Shots per Ramsey phase and readout-state measurement",
        )

    run_params = RunParams.bind()
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.quantum_efficiency,
    )

    def _amplitude_range(self) -> np.ndarray | None:
        amplitude_range = self.run_params.amplitude_range
        if amplitude_range is None:
            return None
        amplitudes = np.asarray(amplitude_range, dtype=float)
        if amplitudes.ndim != 1 or amplitudes.size < 2:
            raise ValueError("amplitude_range must be a 1D array with at least two values")
        if not np.isfinite(amplitudes).all() or np.any(amplitudes < 0):
            raise ValueError("amplitude_range must contain finite nonnegative values")
        if np.any(np.diff(amplitudes) <= 0):
            raise ValueError("amplitude_range must be strictly increasing")
        return amplitudes

    def _run_kwargs(self) -> dict[str, Any]:
        # Raw, so validate_shots_interval reports a non-finite interval.
        shots, interval = validate_shots_interval(
            self.run_params.shots, self._run_value("interval")
        )
        readout_duration = self.run_params.readout_duration
        if not math.isfinite(readout_duration) or readout_duration <= 0:
            raise ValueError("readout_duration must be finite and positive")
        return {
            "amplitude_range": self._amplitude_range(),
            "n_shots": shots,
            "shot_interval": interval,
            "readout_duration": readout_duration,
            "plot": False,
            "save_image": False,
        }

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        """Run Qubex quantum-efficiency measurement with calibrated context."""
        from qubex.contrib import quantum_efficiency_measurement

        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        resonator_label = self.get_resonator_label(backend, qid)
        with self.session_overrides(
            backend,
            readout_amplitude={label: self.inputs[params.readout_amplitude]},
            frequencies={
                label: self.inputs[params.control_frequency],
                resonator_label: self.inputs[params.readout_frequency],
            },
        ):
            result = quantum_efficiency_measurement(
                exp,
                targets=label,
                **self._run_kwargs(),
            )
        return RunResult(raw_result=result)

    @override
    def extract_raw_data(self, backend: QubexBackend, qid: str, run_result: RunResult) -> list[Any]:
        """Build a compact NetCDF artifact from stable numerical result fields."""
        data = require_mapping(run_result.raw_result.data, "data", owner=_RESULT_NAME)
        snr = require_mapping(data["snr"], "snr", owner=_RESULT_NAME)
        dephasing = require_mapping(
            data["measurement_induced_dephasing"],
            "measurement_induced_dephasing",
            owner=_RESULT_NAME,
        )
        snr_fit = require_mapping(data["snr_fit"], "snr_fit", owner=_RESULT_NAME)
        dephasing_fit = require_mapping(
            data["measurement_induced_dephasing_fit"],
            "measurement_induced_dephasing_fit",
            owner=_RESULT_NAME,
        )
        projection_weights = data.get("projection_weights")
        artifact = QuantumEfficiencyData(
            target=str(data["target"]),
            readout_amplitudes=np.asarray(data["readout_amplitudes"]),
            quantum_efficiency=float(data["quantum_efficiency"]),
            quantum_efficiency_error=float(data["quantum_efficiency_error"]),
            pointwise_quantum_efficiency=np.asarray(data["pointwise_quantum_efficiency"]),
            projection_method=str(data["projection_method"]),
            projection_weights=(
                None if projection_weights is None else np.asarray(projection_weights)
            ),
            projection_reference_amplitude=(
                None
                if data.get("projection_reference_amplitude") is None
                else float(data["projection_reference_amplitude"])
            ),
            snr_values=np.asarray(snr["values"]),
            snr_standard_errors=np.asarray(snr["standard_error"]),
            snr_uncertainty_methods=tuple(str(item) for item in snr["uncertainty_method"]),
            snr_signal=np.asarray(snr["signal"]),
            snr_noise=np.asarray(snr["noise"]),
            snr_slope=float(snr_fit["a"]),
            snr_slope_error=float(snr_fit["a_err"]),
            snr_fit_amplitudes=np.asarray(snr_fit["fit_amplitudes"]),
            snr_fit_values=np.asarray(snr_fit["y_fit"]),
            rho01=np.asarray(dephasing["rho01"]),
            rho01_standard_errors=np.asarray(dephasing["rho01_standard_error"]),
            beta_m_raw=np.asarray(dephasing["beta_m_raw"]),
            dephasing_prefactor=float(dephasing_fit["b"]),
            dephasing_prefactor_error=float(dephasing_fit["b_err"]),
            sigma_m=float(dephasing_fit["sigma_m"]),
            sigma_m_error=float(dephasing_fit["sigma_m_err"]),
            dephasing_fit_amplitudes=np.asarray(dephasing_fit["fit_amplitudes"]),
            dephasing_fit_values=np.asarray(dephasing_fit["rho01_fit"]),
            early_stop_enabled=bool(data.get("early_stop_enabled", False)),
            early_stopped=bool(data.get("early_stopped", False)),
        )
        return [artifact]

    @override
    def postprocess(
        self, backend: QubexBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        """Publish the efficiency, retain values above one, and expose only overview."""
        del backend, qid
        result = run_result.raw_result
        efficiency = float(result.data["quantum_efficiency"])
        if math.isfinite(efficiency) and efficiency > 1:
            logger.warning(
                "Measured quantum efficiency exceeds the physical bound: %s",
                efficiency,
            )
        figures_by_name = result.figures or {}
        overview = figures_by_name.get("overview")
        if overview is None:
            overview = result.figure
        figures = [] if overview is None else [overview]
        validation_error = finite_value_error(efficiency, "quantum efficiency", minimum=0.0)
        if validation_error is not None:
            return self.reject(validation_error, figures=figures)
        return self.accept(outputs={"quantum_efficiency": efficiency}, figures=figures)
