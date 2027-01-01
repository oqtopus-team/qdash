import math
from collections.abc import Mapping
from copy import deepcopy
from functools import cached_property
from typing import Any, ClassVar

import numpy as np
from numpy.typing import NDArray
from qubex.contrib.experiment.readout_parameters_characterization import (
    _make_readout_rabi_heatmap_figure,
    _rabi_response_range,
)
from qubex.experiment.experiment_constants import CALIBRATION_SHOTS
from qubex.experiment.models.result import Result
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL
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
    r2_quality_metrics,
)
from qdash_qubex import params
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks._multiplexed.one_qubit import (
    OneQubitBatchRunner,
)
from qdash_qubex.tasks._runtime.fit_quality import optional_r2
from qdash_qubex.tasks._runtime.validation import (
    DEFAULT_RABI_R2_THRESHOLD,
    finite_value_error,
    first_validation_error,
)
from qdash_qubex.tasks.base import (
    QubexTask,
    readout_duration_run_parameter,
)


class _ReadoutSweepExperiment:
    """Forward the resolved duration through the Qubex contrib Rabi sweep."""

    def __init__(self, experiment: Any, readout_duration: float) -> None:
        self.ctx = experiment.ctx
        self._experiment = experiment
        self._readout_duration = readout_duration

    def rabi_experiment(self, **kwargs: Any) -> Any:
        return self._experiment.rabi_experiment(readout_duration=self._readout_duration, **kwargs)


def _selected_rabi_r2(result: Any, label: str) -> float | None:
    """Read the stored R² for the selected frequency/amplitude, without refitting."""
    data = result.data
    try:
        frequencies = np.asarray(data["frequency_range"], dtype=float)
        amplitudes = np.asarray(data["readout_amplitudes"], dtype=float)
        if frequencies.ndim != 1 or amplitudes.ndim != 1:
            return None
        frequency_indices = np.flatnonzero(frequencies == data["optimal_readout_frequency"])
        amplitude_indices = np.flatnonzero(amplitudes == data["optimal_readout_amplitude"])
        if frequency_indices.size != 1 or amplitude_indices.size != 1:
            return None

        # Qubex scans amplitudes in the outer loop and frequencies in the inner loop.
        rabi_results = data["rabi_results"]
        if len(rabi_results) != amplitudes.size * frequencies.size:
            return None
        index = int(amplitude_indices[0]) * frequencies.size + int(frequency_indices[0])
        rabi_params = rabi_results[index].rabi_params
        if rabi_params is None:
            return None
        r2 = optional_r2(rabi_params[label].r2)
        if r2 is None:
            return None
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return None
    return r2 if math.isfinite(r2) else None


class CheckCoarseReadoutParams(QubexTask):
    """Task to check the Optimal Readout Frequency"""

    name: str = "CheckCoarseReadoutParams"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs a short Rabi sweep at each point of a readout frequency and amplitude grid "
            "around the stored values and writes the readout_frequency and readout_amplitude "
            "with the largest Rabi response range. This is a Qubex contrast heuristic, not a "
            "single-shot fidelity optimization."
        ),
        when_to_use=(
            "Run it after bring-up and before CheckRabi when the spectroscopy readout point "
            "gives weak Rabi contrast; coarse_one starts with it. Use "
            "CheckOptimalReadoutFrequency and CheckOptimalReadoutAmplitude for fidelity-based "
            "tuning once pi pulses exist."
        ),
        prerequisites=(
            (
                "control_frequency (or qubit_frequency), control_amplitude, readout_frequency "
                "(or resonator_frequency), and readout_amplitude are stored."
            ),
        ),
    )
    r2_threshold: float = DEFAULT_RABI_R2_THRESHOLD
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        # Both only drive the Rabi probe: the readout point found stays good when they change.
        params.control_frequency.required(
            fallback_parameter_names=("qubit_frequency",), greater_than=0, invalidates_outputs=False
        ).with_description("Qubit drive frequency for the Rabi sweep"),
        params.control_amplitude.required(
            greater_than=0, less_than=1, invalidates_outputs=False
        ).with_description("Control pulse amplitude for the Rabi sweep"),
        params.readout_frequency.required(
            fallback_parameter_names=("resonator_frequency",), greater_than=0
        ).with_description("Center frequency of the readout sweep"),
        params.readout_amplitude.required(greater_than=0).with_description(
            "Reference amplitude of the readout sweep"
        ),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "detuning_range": RunParameterSpec(
            unit=Unit.GHz,
            value_type="np.linspace",
            default=(-0.015, 0.015, 13),
            description="Offsets from readout_frequency (start, stop, number of points)",
        ),
        "readout_amplitude_ratio_range": RunParameterSpec(
            unit=Unit.none,
            value_type="np.linspace",
            default=(0.8, 1.2, 5),
            description=(
                "Multipliers of readout_amplitude (start, stop, number of points). "
                "Sweep amplitudes are capped at 1 and duplicate points are removed."
            ),
        ),
        "time_range": RunParameterSpec(
            unit=Unit.ns,
            value_type="np.arange",
            default=(0, 101, 4),
            description="Rabi drive durations at each readout point (start, stop, step)",
        ),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=CALIBRATION_SHOTS // 2,
            description="Number of shots per Rabi drive duration at each readout point",
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=DEFAULT_INTERVAL,
            description="Time interval for Rabi oscillation",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.readout_frequency.with_description("Optimal Readout Frequency"),
        params.readout_amplitude.with_description("Optimal Readout Amplitude"),
    )

    def _readout_sweep(self) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
        frequency = self.inputs[params.readout_frequency]
        amplitude = self.inputs[params.readout_amplitude]
        if not math.isfinite(frequency) or frequency <= 0:
            raise ValueError("readout_frequency must be finite and positive")
        if not math.isfinite(amplitude) or not 0 < amplitude <= 1:
            raise ValueError("readout_amplitude must be finite and within (0, 1]")

        detunings = np.asarray(self.run_parameters["detuning_range"].get_value(), dtype=float)
        ratios = np.asarray(
            self.run_parameters["readout_amplitude_ratio_range"].get_value(), dtype=float
        )
        if detunings.ndim != 1 or detunings.size == 0 or not np.isfinite(detunings).all():
            raise ValueError("detuning_range must contain finite frequency offsets")
        if (
            ratios.ndim != 1
            or ratios.size == 0
            or not np.isfinite(ratios).all()
            or np.any(ratios <= 0)
        ):
            raise ValueError("readout_amplitude_ratio_range must contain finite positive ratios")
        frequencies = np.unique(frequency + detunings)
        if not np.isfinite(frequencies).all() or np.any(frequencies <= 0):
            raise ValueError("Readout sweep frequencies must be finite and positive")
        amplitudes = np.unique(np.minimum(amplitude * ratios, 1.0))
        return frequencies, amplitudes

    @override
    def get_progress_plan(self) -> ProgressPlan | None:
        """Count one Rabi sweep per effective readout frequency/amplitude pair.

        A batch resolves each qubit's readout point itself, so its shared inputs
        are unset and it declares no plan.
        """
        if any(
            self.input_parameters[name].value is None
            for name in ("readout_frequency", "readout_amplitude")
        ):
            return None
        frequencies, amplitudes = self._readout_sweep()
        n_sweeps = int(frequencies.size * amplitudes.size)
        return ProgressPlan(n_sweeps, n_sweeps)

    @override
    def postprocess(
        self, backend: QubexBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        """Process the results of the task."""
        result = run_result.raw_result
        readout_frequency = result.data["optimal_readout_frequency"]
        readout_amplitude = result.data["optimal_readout_amplitude"]
        figures = [result.figure]
        selected_r2 = self.fit_r2(backend, qid, result)
        quality_metrics = r2_quality_metrics(selected_r2)
        validation_error = first_validation_error(
            finite_value_error(selected_r2, "Selected readout point R²", maximum=1.0),
            finite_value_error(readout_frequency, "readout_frequency"),
            finite_value_error(readout_amplitude, "readout_amplitude"),
        )
        if validation_error is not None:
            return self.reject(validation_error, figures=figures, quality_metrics=quality_metrics)
        return self.accept(
            outputs={
                "readout_frequency": readout_frequency,
                "readout_amplitude": readout_amplitude,
            },
            figures=figures,
            quality_metrics=quality_metrics,
        )

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        """Run the task."""
        import qubex

        frequencies, amplitudes = self._readout_sweep()
        readout_duration = float(self.run_parameters["readout_duration"].get_value())
        if not math.isfinite(readout_duration) or readout_duration <= 0:
            raise ValueError("readout_duration must be finite and positive")
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)

        # The contrib helper reads drive settings from ctx and has no duration argument.
        # Keep temporary drive overrides scoped to this sweep; forward duration to Rabi.
        sweep_exp: Any = _ReadoutSweepExperiment(exp, readout_duration)
        with self._apply_parameter_overrides(backend, qid):
            result = qubex.contrib.characterize_coarse_readout_parameters(
                sweep_exp,
                target=label,
                frequency_range=frequencies,
                readout_amplitudes=amplitudes,
                time_range=np.asarray(self.run_sweep("time_range")),
                n_shots=self.run_int("shots"),
                shot_interval=self.run_int("interval"),
            )

        r2 = _selected_rabi_r2(result, label)
        if r2 is not None and r2 <= 1.0 and not self.r2_is_lower_than_threshold(r2):
            self.save_calibration(backend)
        return RunResult(raw_result=result)

    @cached_property
    @override
    def batch_runner(self) -> OneQubitBatchRunner:
        """Runs every batch, one Rabi run per readout grid point of a group."""
        return OneQubitBatchRunner(
            self,
            measure_group=self._measure_group,
            check_qubit=self._check_readout_sweep,
            missing_result=self._missing_result,
            save_after_batch=self._save_after_batch,
        )

    def _check_readout_sweep(self, backend: QubexBackend, qid: str) -> None:
        """Reject a qubit whose readout sweep is invalid before its group is measured."""
        self._readout_sweep()

    def _measure_group(self, backend: QubexBackend, qids: list[str]) -> dict[str, Any]:
        """Sweep every group qubit's readout grid together, one Rabi run per grid point.

        Each qubit keeps its own grid around its own readout point, as ``run``;
        grid point ``(i, j)`` drives every qubit that has it in one Rabi run, and
        each qubit's heatmap, optimum and figure are built as Qubex builds them
        for one target.
        """
        readout_duration = float(self.run_parameters["readout_duration"].get_value())
        if not math.isfinite(readout_duration) or readout_duration <= 0:
            raise ValueError("readout_duration must be finite and positive")
        exp = self.get_experiment(backend)
        labels = {qid: self.get_qubit_label(backend, qid) for qid in qids}
        sweeps: dict[str, tuple[NDArray[np.float64], NDArray[np.float64]]] = {}
        for qid in qids:
            with self.batch_runner.qubit_inputs(qid):
                sweeps[qid] = self._readout_sweep()
        heatmaps = {
            qid: np.full((amplitudes.size, frequencies.size), np.nan)
            for qid, (frequencies, amplitudes) in sweeps.items()
        }
        rabi_results: dict[str, list[Any]] = {qid: [] for qid in qids}
        n_amplitudes = max(amplitudes.size for _, amplitudes in sweeps.values())
        n_frequencies = max(frequencies.size for frequencies, _ in sweeps.values())
        with self.batch_runner.group_parameter_overrides(backend, qids):
            original_readout_amplitudes = deepcopy(exp.ctx.params.readout_amplitude)
            try:
                for amplitude_index in range(n_amplitudes):
                    for frequency_index in range(n_frequencies):
                        point = [
                            qid
                            for qid, (frequencies, amplitudes) in sweeps.items()
                            if amplitude_index < amplitudes.size
                            and frequency_index < frequencies.size
                        ]
                        if not point:
                            continue
                        rabi_result = self._rabi_at(
                            exp,
                            point,
                            labels,
                            sweeps,
                            (amplitude_index, frequency_index),
                            readout_duration,
                        )
                        for qid in point:
                            rabi_results[qid].append(rabi_result)
                            rabi_data = rabi_result.data.get(labels[qid])
                            heatmaps[qid][amplitude_index, frequency_index] = (
                                np.nan
                                if rabi_data is None
                                else _rabi_response_range(rabi_data.data)
                            )
            finally:
                exp.ctx.params.readout_amplitude = original_readout_amplitudes
        return {
            qid: _readout_result(exp, labels[qid], *sweeps[qid], heatmaps[qid], rabi_results[qid])
            for qid in qids
        }

    def _rabi_at(
        self,
        exp: Any,
        qids: list[str],
        labels: Mapping[str, str],
        sweeps: Mapping[str, tuple[NDArray[np.float64], NDArray[np.float64]]],
        index: tuple[int, int],
        readout_duration: float,
    ) -> Any:
        """One Rabi run of ``qids``, each at its own readout grid point ``index``."""
        amplitude_index, frequency_index = index
        frequencies: dict[str, float] = {}
        for qid in qids:
            label = labels[qid]
            exp.ctx.params.readout_amplitude[label] = float(sweeps[qid][1][amplitude_index])
            read_label = exp.ctx.resonators[exp.ctx.resolve_qubit_label(label)].label
            frequencies[read_label] = float(sweeps[qid][0][frequency_index])
        return exp.rabi_experiment(
            readout_duration=readout_duration,
            time_range=np.asarray(self.run_sweep("time_range")),
            amplitudes={labels[qid]: exp.ctx.params.control_amplitude[labels[qid]] for qid in qids},
            frequencies=frequencies,
            n_shots=self.run_int("shots"),
            shot_interval=self.run_int("interval"),
            plot=False,
            store_params=False,
        )

    def _missing_result(self, backend: QubexBackend, qid: str, result: Any) -> str | None:
        """Never missing: a grid point Qubex left out of a Rabi run stays NaN in the heatmap."""
        return None

    @override
    def fit_r2(self, backend: QubexBackend, qid: str, result: Any) -> float | None:
        """The Rabi fit R² at the selected readout point; ``None`` when it has no finite one."""
        return _selected_rabi_r2(result, self.get_qubit_label(backend, qid))

    def _save_after_batch(self, backend: QubexBackend, r2: Mapping[str, float | None]) -> None:
        """Save the note when a qubit's selected point passes, as ``run`` does for one."""
        if any(
            value is not None and value <= 1.0 and not self.r2_is_lower_than_threshold(value)
            for value in r2.values()
        ):
            self.save_calibration(backend)


def _readout_result(
    exp: Any,
    label: str,
    frequencies: NDArray[np.float64],
    amplitudes: NDArray[np.float64],
    heatmap: NDArray[np.float64],
    rabi_results: list[Any],
) -> Any:
    """One qubit's readout characterization, shaped as Qubex returns it for one target."""
    qubit_label = exp.ctx.resolve_qubit_label(label)
    resonator_frequency = float(exp.ctx.resonators[qubit_label].frequency)
    if np.any(np.isfinite(heatmap)):
        amplitude_index, frequency_index = np.unravel_index(
            int(np.nanargmax(heatmap)), heatmap.shape
        )
        optimal_amplitude = float(amplitudes[amplitude_index])
        optimal_frequency = float(frequencies[frequency_index])
        optimal_range = float(heatmap[amplitude_index, frequency_index])
    else:
        optimal_amplitude = optimal_frequency = optimal_range = float("nan")
    figure = _make_readout_rabi_heatmap_figure(
        target=qubit_label,
        frequency_range=frequencies,
        readout_amplitudes=amplitudes,
        heatmap_data=heatmap,
        optimal_readout_frequency=optimal_frequency,
        optimal_readout_amplitude=optimal_amplitude,
    )
    return Result(
        data={
            "target": qubit_label,
            "frequency_range": frequencies,
            "detuning_range": frequencies - resonator_frequency,
            "readout_amplitudes": amplitudes,
            "heatmap_data": heatmap,
            "optimal_readout_frequency": optimal_frequency,
            "optimal_readout_amplitude": optimal_amplitude,
            "optimal_response_range": optimal_range,
            "optimal_rabi_amplitude": optimal_range,
            "rabi_results": rabi_results,
        },
        figure=figure,
    )
