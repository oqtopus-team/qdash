"""Refine the drive reference between two Y-axis Ramsey sweeps."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from functools import cached_property
from typing import TYPE_CHECKING, Any, ClassVar, cast

import numpy as np
import plotly.graph_objects as go
from qubex.analysis import FitStatus, fitting
from qubex.experiment.experiment_util import ExperimentUtil
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL, DEFAULT_SHOTS
from qxpulse import Blank, PulseSchedule
from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    TaskWarning,
    Unit,
    convert_unit,
    inputs,
    outputs,
    r2_quality_metrics,
    run_logger,
)
from qdash_qubex import params
from qdash_qubex.tasks._multiplexed.one_qubit import OneQubitBatchRunner
from qdash_qubex.tasks._runtime.figures import build_figures
from qdash_qubex.tasks._runtime.output_units import from_ghz, from_ns
from qdash_qubex.tasks._runtime.raw_data import scan_raw_data
from qdash_qubex.tasks._runtime.validation import finite_value_error, validate_shots_interval
from qdash_qubex.tasks.base import (
    QubexTask,
    readout_duration_run_parameter,
    required_rabi_normalization_inputs,
)

if TYPE_CHECKING:
    from numpy.typing import NDArray
    from qubex.experiment.models.experiment_result import SweepData

    from qdash.plugin_sdk import PreFitRawData
    from qdash_qubex.backend import QubexBackend
    from qdash_qubex.tasks._multiplexed.one_qubit import QubitGroupResults

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _RamseyEstimate:
    qubit_frequency_ghz: float
    ramsey_frequency_ghz: float
    t2_star_ns: float
    r2: float
    ramsey_frequency_error_ghz: float | None
    t2_star_error_ns: float | None


@dataclass
class _RamseySweep:
    stage: str
    drive_frequency_ghz: float
    data: SweepData
    normalized: NDArray[np.float64] | None = None
    fit_figure: go.Figure | None = None
    estimate: _RamseyEstimate | None = None
    error: str | None = None

    def figure(self, *, selected: bool) -> go.Figure:
        """Show measured points for this sweep, with a fit curve when available."""
        figure = go.Figure(self.fit_figure)
        if self.fit_figure is None:
            delay_us = self.data.sweep_range / 1000
            if self.normalized is not None:
                figure.add_scatter(x=delay_us, y=self.normalized, mode="markers", name="Data")
                figure.update_yaxes(title_text="Normalized signal")
            else:
                figure.add_scatter(x=delay_us, y=self.data.data.real, mode="markers", name="I")
                figure.add_scatter(x=delay_us, y=self.data.data.imag, mode="markers", name="Q")
                figure.update_yaxes(title_text="IQ signal (arb. units)")
        status = "rejected" if self.error is not None else "accepted"
        if selected:
            status = "selected"
        figure.update_layout(
            title=f"{self.stage.capitalize()} Ramsey · {status} · {self.drive_frequency_ghz:.6f} GHz",
            xaxis_title="Delay (μs)",
        )
        return figure


def _standard_error(value: Any) -> float | None:
    """Keep a finite, nonnegative uncertainty when the fit provides one."""
    if finite_value_error(value, "standard error", minimum=0) is not None:
        return None
    return float(value)


@dataclass
class _RamseyRun:
    sweeps: list[_RamseySweep] = field(default_factory=list)
    acquisition_error: str | None = None
    incomplete_sweep: _RamseySweep | None = None


def _extract_run_raw_data(acquired: _RamseyRun) -> list[PreFitRawData]:
    """Wrap every sweep of one qubit's run, an incomplete one without its delay axis."""
    sweeps = acquired.sweeps
    if acquired.incomplete_sweep is not None:
        sweeps = [*sweeps, acquired.incomplete_sweep]
    artifacts: list[PreFitRawData] = []
    for sweep in sweeps:
        source_type = f"qubex.adaptive_ramsey.{sweep.stage}"
        if sweep is acquired.incomplete_sweep:
            # Without capture indices, the remaining IQ values cannot be mapped to delays.
            axes = {}
            source_type += ".incomplete"
        else:
            axes = {"delay_ns": sweep.data.sweep_range}
        artifact = scan_raw_data(sweep.data.target, sweep.data.data, axes, source_type)
        if artifact is not None:
            artifacts.append(artifact)
    return artifacts


class CheckAdaptiveRamsey(QubexTask):
    """Estimate qubit frequency and T2* from two successive Ramsey sweeps."""

    name: str = "CheckAdaptiveRamsey"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Fits a short Y-axis Ramsey sweep, then uses its qubit frequency estimate as the "
            "reference for a longer sweep. A rejected long fit falls back to the short fit. "
            "Both measured sweeps are saved for inspection."
        ),
        when_to_use="Refine the control frequency and estimate T2* after calibrating a half-pi pulse.",
        prerequisites=(
            "A calibrated control frequency, readout amplitude, and half-pi pulse.",
            "Rabi parameters from CheckRabi with the current readout duration.",
            (
                "An initial control frequency whose error plus the detuning stays within the "
                "Nyquist limit of the delay sweep (0.5 / delay step, 5 MHz for the default "
                "initial sweep); a larger offset aliases to a wrong frequency."
            ),
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.control_frequency.required(fallback_parameter_names=("qubit_frequency",)),
        # The frequency is read off the fringe period. Pulse, readout point, and normalization
        # only set the fringe contrast, so calibrating them again leaves it good.
        params.hpi_amplitude.required(invalidates_outputs=False),
        params.hpi_duration.required(invalidates_outputs=False),
        params.readout_amplitude.required(invalidates_outputs=False),
        **required_rabi_normalization_inputs(invalidates_outputs=False),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "coarse_time_range": RunParameterSpec(
            unit=Unit.ns,
            value_type="np.arange",
            default=(0, 10_001, 100),
            description="Delay sweep for the initial Ramsey measurement",
        ),
        "fine_time_range": RunParameterSpec(
            unit=Unit.ns,
            value_type="np.arange",
            default=(0, 50_001, 500),
            description="Delay sweep for the refined Ramsey measurement",
        ),
        "coarse_detuning": RunParameterSpec(
            unit=Unit.GHz,
            value_type="float",
            default=0.001,
            description="Drive detuning from the initial control frequency",
        ),
        "fine_detuning": RunParameterSpec(
            unit=Unit.GHz,
            value_type="float",
            default=0.0002,
            description="Drive detuning from the initial Ramsey estimate",
        ),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=DEFAULT_SHOTS,
            description="Shots per delay in each Ramsey sweep",
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="float",
            default=DEFAULT_INTERVAL,
            description="Time between shots in either sweep",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.ramsey_frequency,
        params.qubit_frequency.publish("qubit_frequency", "control_frequency"),
        params.t2_star,
    )

    @cached_property
    @override
    def batch_runner(self) -> OneQubitBatchRunner:
        """Run the two-stage measurement for each qubit in the batch."""
        return OneQubitBatchRunner(self, reports_r2=False, extract_raw_data=self._batch_raw_data)

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        sampling_period = exp.measurement.sampling_period
        coarse_delays = self._delays("coarse_time_range", sampling_period)
        fine_delays = self._delays("fine_time_range", sampling_period)
        coarse_detuning = self._detuning("coarse_detuning", coarse_delays)
        fine_detuning = self._detuning("fine_detuning", fine_delays)
        shots, interval = validate_shots_interval(self.run_int("shots"), self.run_float("interval"))
        exp.validate_rabi_params([label])
        x90 = exp.get_hpi_pulse(label)
        y90 = x90.shifted(-np.pi / 2)
        acquired = _RamseyRun()

        def sequence(delay_ns: float) -> PulseSchedule:
            with PulseSchedule([label]) as schedule:
                schedule.add(label, x90)
                schedule.add(label, Blank(delay_ns))
                schedule.add(label, y90)
            return schedule

        def measure(
            stage: str, drive_ghz: float, delays: NDArray[np.float64]
        ) -> _RamseyEstimate | None:
            if not math.isfinite(drive_ghz) or drive_ghz <= 0:
                raise ValueError(
                    f"{stage.capitalize()} Ramsey drive frequency for {label} must be finite and "
                    f"positive: {drive_ghz} GHz"
                )
            run_logger(logger).info("%s Ramsey on %s at %.9f GHz", stage, label, drive_ghz)
            result = exp.sweep_parameter(
                sequence=sequence,
                sweep_range=delays,
                frequencies={label: drive_ghz},
                n_shots=shots,
                shot_interval=interval,
                plot=False,
            )
            data = result.data.get(label)
            if data is None or data.data.size == 0:
                acquired.acquisition_error = (
                    f"{stage.capitalize()} Ramsey returned no data for {label}"
                )
                return None
            sweep = _RamseySweep(stage, drive_ghz, data)
            # Qubex can return the full requested delay axis after dropping a capture.
            if data.data.shape != delays.shape or data.sweep_range.shape != delays.shape:
                acquired.acquisition_error = (
                    f"{stage.capitalize()} Ramsey on {label} requires one IQ value for each delay "
                    f"(requested {delays.size}, returned IQ shape {data.data.shape} "
                    f"and delay shape {data.sweep_range.shape})"
                )
                acquired.incomplete_sweep = sweep
                return None
            acquired.sweeps.append(sweep)
            self._fit(sweep)
            return sweep.estimate

        coarse_drive = self.inputs[params.control_frequency] + coarse_detuning
        readout_amplitude = self.inputs[params.readout_amplitude]
        with self.session_overrides(backend, readout_amplitude={label: readout_amplitude}):
            coarse_estimate = measure("coarse", coarse_drive, coarse_delays)
            if coarse_estimate is not None:
                fine_drive = coarse_estimate.qubit_frequency_ghz + fine_detuning
                measure("fine", fine_drive, fine_delays)
        return RunResult(raw_result=acquired)

    def _delays(self, parameter: str, sampling_period: float) -> NDArray[np.float64]:
        requested = np.asarray(self.run_sweep(parameter))
        delays = ExperimentUtil.discretize_time_range(requested, sampling_period=sampling_period)
        # The five-parameter fit needs distinct delays, and its FFT seed needs a positive step.
        if (
            delays.ndim != 1
            or len(delays) < 5
            or not np.isfinite(delays).all()
            or delays[0] < 0
            or not np.all(np.diff(delays) > 0)
        ):
            raise ValueError(f"{parameter} must give five or more increasing nonnegative delays")
        return delays

    def _detuning(self, parameter: str, delays: NDArray[np.float64]) -> float:
        """Read a detuning in GHz that ``delays`` in ns can sample without aliasing."""
        detuning = self.run_float(parameter)
        nyquist_ghz = 0.5 / float(np.max(np.diff(delays)))
        if abs(detuning) >= nyquist_ghz:
            raise ValueError(
                f"{parameter} {detuning:g} GHz must be smaller in magnitude than the Nyquist "
                f"limit {nyquist_ghz:g} GHz of its delay sweep"
            )
        return detuning

    def _fit(self, sweep: _RamseySweep) -> None:
        data = sweep.data
        try:
            normalized = data.normalized
            if not np.isfinite(normalized).all():
                sweep.error = "Ramsey data contains non-finite normalized values"
                return
            sweep.normalized = normalized
            fit = fitting.fit_ramsey(
                target=data.target,
                times=data.sweep_range,
                data=normalized,
                amplitude_est=1.0,
                offset_est=0.0,
                plot=False,
            )
        except (ValueError, RuntimeError, FloatingPointError) as error:
            sweep.error = f"Ramsey fit failed: {error}"
            return

        if fit.status is not FitStatus.SUCCESS:
            sweep.error = fit.message or "Ramsey fit failed"
            return

        for key in ("f", "phi", "tau", "r2"):
            error = finite_value_error(fit.get(key), f"Ramsey fit {key}")
            if error is not None:
                sweep.error = error
                return
        frequency, phase, t2_star, r2 = (float(fit[key]) for key in ("f", "phi", "tau", "r2"))
        sweep.fit_figure = fit.figure
        if self.r2_is_lower_than_threshold(r2):
            sweep.error = f"Ramsey fit R² {r2:.4f} did not exceed {self.r2_threshold:g}"
            return

        # The sign comes from the phase, so a negative fitted frequency would invert it.
        if frequency < 0:
            sweep.error = f"Ramsey fit returned a negative frequency: {frequency:g} GHz"
            return

        # Qubex uses the Y fringe phase to resolve the sign of the beat frequency.
        qubit_frequency = sweep.drive_frequency_ghz + (frequency if phase > 0 else -frequency)
        if not math.isfinite(qubit_frequency) or qubit_frequency <= 0 or t2_star <= 0:
            sweep.error = "Ramsey fit returned an invalid qubit frequency or T2*"
            return
        sweep.estimate = _RamseyEstimate(
            qubit_frequency_ghz=qubit_frequency,
            ramsey_frequency_ghz=frequency,
            t2_star_ns=t2_star,
            r2=r2,
            ramsey_frequency_error_ghz=_standard_error(fit.get("f_err")),
            t2_star_error_ns=_standard_error(fit.get("tau_err")),
        )

    @override
    def extract_raw_data(
        self, backend: QubexBackend, qid: str, run_result: RunResult
    ) -> list[PreFitRawData]:
        return _extract_run_raw_data(cast("_RamseyRun", run_result.raw_result))

    def _batch_raw_data(self, batch: QubitGroupResults, qids: list[str]) -> dict[str, list[Any]]:
        return {
            qid: _extract_run_raw_data(batch.results[qid]) if qid in batch.results else []
            for qid in qids
        }

    @override
    def postprocess(
        self, backend: QubexBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        acquired = cast("_RamseyRun", run_result.raw_result)
        sweeps = acquired.sweeps
        selected = None
        if acquired.acquisition_error is None:
            selected = next(
                (sweep for sweep in reversed(sweeps) if sweep.estimate is not None), None
            )
        figures: list[go.Figure] = []
        warnings: list[TaskWarning] = []
        for sweep in sweeps:
            stage_figures, stage_warnings = build_figures(
                lambda sweep=sweep: [sweep.figure(selected=sweep is selected)],
                task_name=self.name,
                qid=qid,
            )
            figures.extend(stage_figures)
            warnings.extend(stage_warnings)

        if selected is None or selected.estimate is None:
            validation_error = acquired.acquisition_error
            if validation_error is None:
                reason = sweeps[0].error if sweeps else "no sweep was measured"
                validation_error = f"Coarse Ramsey failed for Q{qid}: {reason}"
            return self.reject(validation_error, figures=figures, warnings=warnings)

        estimate = selected.estimate
        if selected is not sweeps[-1]:
            warnings.append(
                TaskWarning(
                    code="fine_ramsey_fallback",
                    message=f"Fine Ramsey failed for Q{qid}: {sweeps[-1].error}. Using coarse fit.",
                )
            )
        t2_star_error = (
            None
            if estimate.t2_star_error_ns is None
            else from_ns(estimate.t2_star_error_ns, Unit.us)
        )
        return self.accept(
            outputs={
                "qubit_frequency": estimate.qubit_frequency_ghz,
                "ramsey_frequency": (
                    convert_unit(estimate.ramsey_frequency_ghz, Unit.GHz, Unit.MHz),
                    from_ghz(estimate.ramsey_frequency_error_ghz, Unit.MHz),
                ),
                "t2_star": (from_ns(estimate.t2_star_ns, Unit.us), t2_star_error),
            },
            figures=figures,
            warnings=warnings,
            quality_metrics=r2_quality_metrics(estimate.r2),
        )
