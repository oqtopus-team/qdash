"""Paired interleaved randomized benchmarking tasks."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, cast

from qubex.contrib.experiment import paired_interleaved_randomized_benchmarking
from qubex.core import DataModel
from qubex.experiment.experiment_constants import CALIBRATION_SHOTS
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL
from typing_extensions import override

from qdash.plugin_sdk import (
    PostProcessResult,
    RunResult,
    TaskRunParams,
    Unit,
    r2_quality_metrics,
    run_param,
)
from qdash_qubex import params
from qdash_qubex.tasks._runtime.fit_quality import weakest_r2
from qdash_qubex.tasks.base import QubexTask, readout_duration_param

if TYPE_CHECKING:
    import plotly.graph_objects as go
    from qubex import Experiment
    from qxpulse import PulseSchedule, Waveform

    from qdash_qubex.backend import QubexBackend


class PairedIRBData(DataModel):
    """NetCDF artifact with paired trials, acquisition metadata, fits and diagnostics."""

    target: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class _PairedIRBRunResult:
    data: PairedIRBData
    figure: go.Figure


def _paired_irb_raw(run_result: RunResult) -> _PairedIRBRunResult:
    raw = run_result.raw_result
    if not isinstance(raw, _PairedIRBRunResult):
        raise TypeError(f"Expected a paired IRB run result, got {type(raw).__name__}")
    return raw


class PairedIRBRunParams(TaskRunParams):
    """The run parameters of every paired interleaved RB task."""

    readout_duration: float = readout_duration_param()
    n_cliffords_range: list[int] | None = run_param(
        None,
        description="Increasing list of Clifford lengths. Uses the Qubex fixed grid when unset.",
    )
    interval: int = run_param(DEFAULT_INTERVAL, unit=Unit.ns, description="Time interval")
    n_trials: int = run_param(
        30,
        unit=Unit.au,
        description="Number of paired trials per Clifford length (at least four)",
    )
    shots: int = run_param(CALIBRATION_SHOTS, unit=Unit.au, description="Number of shots")


class PairedIRBTask(QubexTask):
    """Run paired IRB and persist the analysis for a single target."""

    run_params = PairedIRBRunParams.bind()

    def _run_paired_irb(
        self,
        backend: QubexBackend,
        exp: Experiment,
        qid: str,
        label: str,
        *,
        interleaved_clifford: str,
        interleaved_waveform: Waveform | PulseSchedule,
        x90: dict[str, Waveform],
        zx90: PulseSchedule | None = None,
    ) -> RunResult:
        run_params = self.run_params
        n_trials = run_params.n_trials
        if n_trials < 4:
            raise ValueError(
                "Paired IRB requires at least four trials per Clifford length for bootstrap uncertainty"
            )
        result = paired_interleaved_randomized_benchmarking(
            exp,
            targets=label,
            interleaved_clifford=interleaved_clifford,
            interleaved_waveform=interleaved_waveform,
            x90=x90,
            zx90=zx90,
            auto_range=False,
            n_cliffords_range=run_params.n_cliffords_range,
            n_trials=n_trials,
            n_shots=run_params.shots,
            shot_interval=run_params.interval,
            plot=False,
            save_image=False,
        )
        self.save_calibration(backend)
        payload = cast("dict[str, Any]", result[label])
        return RunResult(
            raw_result=_PairedIRBRunResult(
                data=PairedIRBData(target=label, payload=payload),
                figure=result.get_figure(label),
            )
        )

    def _run_single_qubit(
        self, backend: QubexBackend, qid: str, *, gate: Literal["X90", "X180"]
    ) -> RunResult:
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        with self.session_overrides(
            backend, readout_amplitude={label: self.inputs[params.readout_amplitude]}
        ):
            hpi = exp.drag_hpi_pulse[label]
            return self._run_paired_irb(
                backend,
                exp,
                qid,
                label,
                interleaved_clifford=gate,
                interleaved_waveform=hpi if gate == "X90" else exp.drag_pi_pulse[label],
                x90={label: hpi},
            )

    @override
    def extract_raw_data(self, backend: QubexBackend, qid: str, run_result: RunResult) -> list[Any]:
        return [_paired_irb_raw(run_result).data]

    @override
    def fit_r2(self, backend: QubexBackend, qid: str, result: Any) -> float | None:
        """The weaker R² of the reference and interleaved decay fits, or ``None``.

        ``None`` when either fit has no R² and NaN when either is not a finite number,
        a bool included.
        """
        payload = result.data.payload
        return weakest_r2(
            (payload["reference"]["fit"]["r_squared"], payload["interleaved"]["fit"]["r_squared"])
        )

    @override
    def postprocess(
        self, backend: QubexBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        raw = _paired_irb_raw(run_result)
        result = raw.data.payload
        r2 = self.fit_r2(backend, qid, raw)
        quality_metrics = r2_quality_metrics(r2)
        fidelity = result["gate_fidelity"]
        error = result["gate_fidelity_err"]
        validation_error = None
        if not 0.0 <= fidelity <= 1.0:
            validation_error = f"{self.name} fidelity is outside [0, 1]: {fidelity}"
        elif r2 is None or not math.isfinite(r2):
            validation_error = f"{self.name} requires finite R² for both decay fits"
        elif error is None:
            method = result["uncertainty_method"]
            validation_error = f"{self.name} bootstrap uncertainty is unavailable ({method})"
        elif not math.isfinite(error) or error < 0.0:
            validation_error = f"{self.name} bootstrap uncertainty is invalid: {error}"

        if validation_error is not None:
            return self.reject(
                validation_error, figures=[raw.figure], quality_metrics=quality_metrics
            )

        (output_name,) = self.output_spec
        return self.accept(
            outputs={output_name: (fidelity, error)},
            figures=[raw.figure],
            quality_metrics=quality_metrics,
        )
