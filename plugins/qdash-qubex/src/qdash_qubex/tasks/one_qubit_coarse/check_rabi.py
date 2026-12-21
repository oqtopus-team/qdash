import logging
import math
from collections.abc import Callable, Mapping
from functools import cached_property
from typing import Any, ClassVar

import numpy as np
import plotly.graph_objects as go
from qubex.analysis import IQPlotter
from qubex.experiment.experiment_constants import CALIBRATION_SHOTS
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL
from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterModel,
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
    inputs,
    outputs,
    run_logger,
)
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks import params
from qdash_qubex.tasks._multiplexed.one_qubit import (
    OneQubitBatchRunner,
    has_label,
    per_qubit_postprocess,
)
from qdash_qubex.tasks._runtime.figures import build_figures
from qdash_qubex.tasks._runtime.validation import DEFAULT_RABI_R2_THRESHOLD
from qdash_qubex.tasks.base import (
    QubexTask,
    readout_duration_run_parameter,
)

DEFAULT_READOUT_AMPLITUDE = 0.2
DEFAULT_CONTROL_AMPLITUDE = 0.0125
CONTROL_AMPLITUDE_MIN = 1e-4
CONTROL_AMPLITUDE_MAX = 1.0

logger = logging.getLogger(__name__)


def _r2_value(read: Callable[[], Any], source: str, label: str) -> float | None:
    """Return the R² ``read`` produces as a finite float, or None.

    run() reads R² before the raw data is saved, so a missing, non-numeric, non-finite,
    or raising value only leaves this candidate empty instead of losing the measurement.
    """
    try:
        value = read()
        if value is None or isinstance(value, (bool, np.bool_)):
            return None
        r2 = float(value)
    except Exception:
        logger.warning("CheckRabi %s R² for %s is unavailable", source, label, exc_info=True)
        return None
    return r2 if math.isfinite(r2) else None


def _label_entry(container: Any, label: str) -> Any:
    entries = container or {}
    return entries.get(label) if hasattr(entries, "get") else None


def _fit_r2(data: Any) -> Any:
    fit = getattr(data, "fit", None)
    if not callable(fit):
        return None
    fit_result = fit()
    return fit_result.get("r2") if isinstance(fit_result, dict) else None


def _extract_rabi_r2_candidates(result: Any, label: str) -> dict[str, float | None]:
    """Extract Rabi R² candidates from data/fit and rabi_params; never raise."""
    data = _r2_source(lambda: _label_entry(getattr(result, "data", None), label))
    rabi_param = _r2_source(lambda: _label_entry(getattr(result, "rabi_params", None), label))
    return {
        "data_r2": _r2_value(lambda: getattr(data, "r2", None), "data", label),
        "fit_r2": _r2_value(lambda: _fit_r2(data), "fit", label),
        "rabi_params_r2": _r2_value(lambda: getattr(rabi_param, "r2", None), "rabi_params", label),
    }


def _r2_source(read: Callable[[], Any]) -> Any:
    try:
        return read()
    except Exception:
        logger.warning("CheckRabi result has no readable R² source", exc_info=True)
        return None


def _extract_rabi_r2(result: Any, label: str) -> float | None:
    """Extract the Rabi fit R² used in the saved fit figure."""
    candidates = _extract_rabi_r2_candidates(result, label)
    return (
        candidates["data_r2"]
        if candidates["data_r2"] is not None
        else candidates["fit_r2"]
        if candidates["fit_r2"] is not None
        else candidates["rabi_params_r2"]
    )


def _finite_rabi_validation_error(value: Any, field_name: str, label: str) -> str | None:
    if value is None:
        return f"CheckRabi produced no {field_name} for {label}"
    numeric_value = float(value)
    if not math.isfinite(numeric_value):
        return f"CheckRabi produced non-finite {field_name} for {label}: {value}"
    return None


def _rabi_validation_error(result: Any, label: str) -> str | None:
    rabi_params = getattr(result, "rabi_params", None) or {}
    rabi_param = rabi_params.get(label) if hasattr(rabi_params, "get") else None
    if rabi_param is None:
        return f"CheckRabi produced no rabi_params for {label}"

    frequency = getattr(rabi_param, "frequency", None)
    error = _finite_rabi_validation_error(frequency, "frequency", label)
    if error is not None:
        return error
    if frequency is None:
        raise RuntimeError("frequency is not set")
    if float(frequency) <= 0:
        return f"CheckRabi produced non-positive frequency for {label}: {frequency}"

    for field_name in ("amplitude", "phase", "offset", "angle", "noise", "distance"):
        error = _finite_rabi_validation_error(
            getattr(rabi_param, field_name, None), field_name, label
        )
        if error is not None:
            return error

    r2 = getattr(rabi_param, "r2", None)
    error = _finite_rabi_validation_error(r2, "r2", label)
    if error is not None:
        return error
    if r2 is None:
        raise RuntimeError("r2 is not set")
    if float(r2) < DEFAULT_RABI_R2_THRESHOLD:
        return f"CheckRabi produced rabi_r2 below {DEFAULT_RABI_R2_THRESHOLD} for {label}: {r2}"
    return None


class CheckRabi(QubexTask):
    """Task to check the Rabi oscillation."""

    name: str = "CheckRabi"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Measures a Rabi oscillation at a fixed control amplitude and fits it to record the"
            " Rabi parameters, the maximum Rabi frequency per unit amplitude, and the control "
            "amplitude estimated for a 12.5 MHz Rabi frequency."
        ),
        when_to_use=(
            "Run it once control and readout frequencies are known, and again whenever readout "
            "conditions change. Pulse calibrations and measurements that normalize IQ data, "
            "such as CreateHPIPulse, CheckT1, and CheckRamsey, require the Rabi parameters it "
            "stores."
        ),
        prerequisites=(
            (
                "control_frequency (or qubit_frequency) and readout_frequency (or "
                "resonator_frequency) are stored for the qubit."
            ),
            (
                "control_amplitude and readout_amplitude use stored values when present and "
                "task defaults otherwise."
            ),
        ),
    )
    r2_threshold: float = DEFAULT_RABI_R2_THRESHOLD
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.control_frequency.required(fallback_parameter_names=("qubit_frequency",)),
        params.control_amplitude.or_default(
            DEFAULT_CONTROL_AMPLITUDE,
            greater_than=CONTROL_AMPLITUDE_MIN,
            less_than=CONTROL_AMPLITUDE_MAX,
        ),
        params.readout_frequency.required(fallback_parameter_names=("resonator_frequency",)),
        params.readout_amplitude.or_default(DEFAULT_READOUT_AMPLITUDE).with_description(
            "Readout amplitude"
        ),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "time_range": RunParameterSpec(
            unit=Unit.ns,
            value_type="range",
            default=(0, 401, 8),
            description="Time range for Rabi oscillation",
        ),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=CALIBRATION_SHOTS,
            description="Number of shots for Rabi oscillation",
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=DEFAULT_INTERVAL,
            description="Time interval for Rabi oscillation",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.rabi_amplitude,
        params.rabi_frequency,
        params.rabi_phase,
        params.rabi_offset,
        params.rabi_angle,
        params.rabi_noise,
        params.rabi_distance,
        params.rabi_reference_phase,
        params.rabi_r2,
        params.control_amplitude,
        params.maximum_rabi_frequency,
    )

    @override
    @per_qubit_postprocess
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        """Process the results of the task."""
        label = self.get_qubit_label(backend, qid)
        result = run_result.raw_result
        validation_error = _rabi_validation_error(result, label)
        if validation_error is None:
            # Stored here, not in run(), so the raw data is saved before this can fail.
            exp = self.get_experiment(backend)
            # Only this qubit's fit: a batch result also holds its group's other qubits.
            exp.ctx.store_rabi_params({label: result.rabi_params[label]})
            self.save_calibration(backend)
        self.output_parameters["rabi_amplitude"].value = result.rabi_params[label].amplitude
        self.output_parameters["rabi_amplitude"].error = result.data[label].fit()["amplitude_err"]
        self.output_parameters["rabi_frequency"].value = (
            result.rabi_params[label].frequency * 1000
        )  # convert to MHz
        self.output_parameters["rabi_frequency"].error = (
            result.data[label].fit()["frequency_err"] * 1000
        )
        self.output_parameters["rabi_phase"].value = result.rabi_params[label].phase
        self.output_parameters["rabi_phase"].error = result.data[label].fit()["phase_err"]
        self.output_parameters["rabi_offset"].value = result.rabi_params[label].offset
        self.output_parameters["rabi_offset"].error = result.data[label].fit()["offset_err"]
        self.output_parameters["rabi_angle"].value = result.rabi_params[label].angle
        self.output_parameters["rabi_noise"].value = result.rabi_params[label].noise
        self.output_parameters["rabi_distance"].value = result.rabi_params[label].distance
        self.output_parameters["rabi_reference_phase"].value = result.rabi_params[
            label
        ].reference_phase
        self.output_parameters["rabi_r2"].value = result.rabi_params[label].r2
        control_amplitude_param = self.input_parameters["control_amplitude"]
        if control_amplitude_param is None:
            raise RuntimeError("control_amplitude_param is not set")
        default_amp = control_amplitude_param.value
        rabi_frequency = self.output_parameters["rabi_frequency"].value
        if default_amp is None or rabi_frequency is None:
            raise ValueError("Rabi parameters were not resolved during preprocessing")
        task_logger = run_logger(logger)
        task_logger.info("rabi frequency (MHz): %s", self.output_parameters["rabi_frequency"].value)
        task_logger.info("default amplitude (a.u.): %s", control_amplitude_param.value)
        maximum_rabi_frequency = rabi_frequency / default_amp
        ratio = maximum_rabi_frequency / 1000
        self.output_parameters["control_amplitude"].value = min(0.0125 / ratio, 0.99)
        self.output_parameters["maximum_rabi_frequency"].value = maximum_rabi_frequency
        output_parameters = self.attach_execution_id(execution_id)

        def make_figures() -> list[go.Figure]:
            exp = self.get_experiment(backend)
            iq_plotter = IQPlotter(state_centers=exp.state_centers)
            iq_plotter.update({label: result.data[label].data})
            return [result.data[label].fit().figure, go.Figure(iq_plotter._widget.to_dict())]

        figures, warnings = build_figures(make_figures, task_name=self.name, qid=qid)
        return PostProcessResult(
            output_parameters=output_parameters,
            figures=figures,
            validation_error=validation_error,
            warnings=warnings,
        )

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        """Run the task."""
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)

        control_amplitude_param = self.input_parameters["control_amplitude"]
        control_frequency_param = self.input_parameters["control_frequency"]
        readout_amplitude_param = self.input_parameters["readout_amplitude"]
        if control_amplitude_param is None:
            raise RuntimeError("control_amplitude_param is not set")
        if control_frequency_param is None:
            raise RuntimeError("control_frequency_param is not set")
        if readout_amplitude_param is None:
            raise RuntimeError("readout_amplitude_param is not set")

        # Get readout_amplitude from input_parameters (loaded from DB)
        readout_amp = readout_amplitude_param.value
        exp.params.readout_amplitude[label] = readout_amp

        run_logger(logger).info(
            f"[run] CheckRabi params for {label}: "
            f"control_amplitude={control_amplitude_param.value}, "
            f"control_frequency={control_frequency_param.value}, "
            f"readout_amplitude={readout_amp}"
        )

        result = exp.obtain_rabi_params(
            amplitudes={label: control_amplitude_param.value},
            frequencies={label: control_frequency_param.value},
            time_range=self.run_parameters["time_range"].get_value(),
            n_shots=self.run_parameters["shots"].get_value(),
            shot_interval=self.run_parameters["interval"].get_value(),
            targets=label,
            store_params=False,
        )

        r2_candidates = _extract_rabi_r2_candidates(result, label)
        r2 = _extract_rabi_r2(result, label)
        logger.warning(
            "CheckRabi R² candidates for qid=%s label=%s threshold=%.4f "
            "selected=%s data_r2=%s fit_r2=%s rabi_params_r2=%s",
            qid,
            label,
            self.r2_threshold,
            r2,
            r2_candidates["data_r2"],
            r2_candidates["fit_r2"],
            r2_candidates["rabi_params_r2"],
        )
        return RunResult(raw_result=result, r2={qid: r2})

    @cached_property
    def batch_runner(self) -> OneQubitBatchRunner:
        """Runs ``batch_run``, one Rabi call per group."""
        return OneQubitBatchRunner(
            self,
            measure_group=self._measure_group,
            group_r2=self._group_r2,
            missing_result=self._missing_result,
            save_after_batch=self._save_after_batch,
        )

    def _measure_group(self, backend: QubexBackend, qids: list[str]) -> dict[str, Any]:
        """Measure every group qubit's Rabi oscillation in one call, as ``run`` does for one."""
        runner = self.batch_runner
        labels = runner.apply_input_amplitudes(backend, qids, ("readout_amplitude",))
        amplitudes = {
            label: runner.input_value(qid, "control_amplitude")
            for qid, label in zip(qids, labels, strict=True)
        }
        frequencies = {
            label: runner.input_value(qid, "control_frequency")
            for qid, label in zip(qids, labels, strict=True)
        }
        run_logger(logger).info(
            f"[batch_run] CheckRabi params: control_amplitude={amplitudes}, "
            f"control_frequency={frequencies}"
        )
        result = self.get_experiment(backend).obtain_rabi_params(
            amplitudes=amplitudes,
            frequencies=frequencies,
            time_range=self.run_parameters["time_range"].get_value(),
            n_shots=self.run_parameters["shots"].get_value(),
            shot_interval=self.run_parameters["interval"].get_value(),
            targets=labels,
            store_params=False,
            # Qubex measures several targets one at a time unless asked otherwise.
            simultaneous=True,
        )
        return dict.fromkeys(qids, result)

    def _missing_result(self, backend: QubexBackend, qid: str, result: Any) -> str | None:
        """A qubit fails when Qubex left it out of the fits or of the Rabi parameters."""
        label = self.get_qubit_label(backend, qid)
        rabi_params = getattr(result, "rabi_params", None)
        if has_label(result, label) and isinstance(rabi_params, Mapping) and label in rabi_params:
            return None
        return f"Qubex returned no Rabi fit for {label}"

    def _group_r2(self, backend: QubexBackend, qid: str, result: Any) -> float | None:
        return _extract_rabi_r2(result, self.get_qubit_label(backend, qid))

    def _save_after_batch(self, backend: QubexBackend, r2: Mapping[str, float | None]) -> None:
        """Save nothing: as after ``run``, postprocess stores each accepted qubit's fit."""

    @override
    def prepare_batch_inputs(self, backend: QubexBackend, qid: str) -> None:
        self.batch_runner.prepare_inputs(backend, qid)

    def batch_input_parameters(self, qid: str) -> dict[str, InputParameterModel] | None:
        return self.batch_runner.prepared_inputs(qid)

    @override
    def resolve_run_parameters(self, backend: QubexBackend, qid: str) -> None:
        super().resolve_run_parameters(backend, qid)
        self.batch_runner.record_run_parameters(qid)

    @override
    def batch_run(self, backend: QubexBackend, qids: list[str]) -> RunResult:
        return self.batch_runner.run(backend, qids)

    @override
    def extract_batch_raw_data(
        self, backend: QubexBackend, run_result: RunResult, qids: list[str]
    ) -> dict[str, list[Any]]:
        raw = self.batch_runner.raw_data(run_result, qids)
        return super().extract_batch_raw_data(backend, run_result, qids) if raw is None else raw
