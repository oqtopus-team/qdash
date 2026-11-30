"""Paired interleaved randomized benchmarking tasks."""

from __future__ import annotations

import math
from contextlib import nullcontext
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, cast

from qubex.contrib.experiment import paired_interleaved_randomized_benchmarking
from qubex.core import DataModel

from qdash.workflow.calibtasks.base import PostProcessResult, RunResult
from qdash.workflow.calibtasks.qubex.base import QubexTask

if TYPE_CHECKING:
    import plotly.graph_objects as go
    from qubex import Experiment
    from qxpulse import PulseSchedule, Waveform

    from qdash.workflow.engine.backend.qubex import QubexBackend


class PairedIRBData(DataModel):
    """NetCDF artifact with paired trials, acquisition metadata, fits and diagnostics."""

    target: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class _PairedIRBRunResult:
    data: PairedIRBData
    figure: go.Figure


class PairedIRBTask(QubexTask):
    """Run paired IRB and persist the analysis for a single target."""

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
        clifford_range = self.run_parameters["n_cliffords_range"]
        n_trials = self.run_parameters["n_trials"].get_value()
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
            n_cliffords_range=clifford_range.get_value()
            if clifford_range.value is not None
            else None,
            n_trials=n_trials,
            n_shots=self.run_parameters["shots"].get_value(),
            shot_interval=self.run_parameters["interval"].get_value(),
            plot=False,
            save_image=False,
        )
        self.save_calibration(backend)
        payload = cast("dict[str, Any]", result[label])
        reference_r2 = payload["reference"]["fit"]["r_squared"]
        interleaved_r2 = payload["interleaved"]["fit"]["r_squared"]
        r2 = None
        if (
            reference_r2 is not None
            and interleaved_r2 is not None
            and math.isfinite(reference_r2)
            and math.isfinite(interleaved_r2)
        ):
            r2 = min(reference_r2, interleaved_r2)

        return RunResult(
            raw_result=_PairedIRBRunResult(
                data=PairedIRBData(target=label, payload=payload),
                figure=result.get_figure(label),
            ),
            r2={qid: r2},
        )

    def _run_single_qubit(
        self, backend: QubexBackend, qid: str, *, gate: Literal["X90", "X180"]
    ) -> RunResult:
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        system = exp.experiment_system
        requested_frequencies = {
            system.resolve_ge_label(label): self._get_calibration_value("control_frequency"),
            system.resolve_read_label(label): self._get_calibration_value("readout_frequency"),
        }
        frequency_overrides = {
            target: frequency
            for target, frequency in requested_frequencies.items()
            if not math.isclose(
                frequency, system.get_target(target).frequency, rel_tol=0.0, abs_tol=1e-9
            )
        }
        readout_amplitude = self._get_readout_amplitude_value()
        readout_amplitudes = exp.params.readout_amplitude
        original_readout_amplitude = readout_amplitudes.get(label)
        frequencies = (
            exp.modified_frequencies(frequency_overrides) if frequency_overrides else nullcontext()
        )
        with frequencies:
            readout_amplitudes[label] = readout_amplitude
            try:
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
            finally:
                if original_readout_amplitude is None:
                    readout_amplitudes.pop(label, None)
                else:
                    readout_amplitudes[label] = original_readout_amplitude

    def extract_raw_data(self, run_result: RunResult) -> list[Any]:
        raw: _PairedIRBRunResult = run_result.raw_result
        return [raw.data]

    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        raw: _PairedIRBRunResult = run_result.raw_result
        result = raw.data.payload
        fidelity = result["gate_fidelity"]
        error = result["gate_fidelity_err"]
        validation_error = None
        if not 0.0 <= fidelity <= 1.0:
            validation_error = f"{self.name} fidelity is outside [0, 1]: {fidelity}"
        elif run_result.r2 is None or run_result.r2.get(qid) is None:
            validation_error = f"{self.name} requires finite R² for both decay fits"
        elif error is None:
            method = result["uncertainty_method"]
            validation_error = f"{self.name} bootstrap uncertainty is unavailable ({method})"
        elif not math.isfinite(error) or error < 0.0:
            validation_error = f"{self.name} bootstrap uncertainty is invalid: {error}"

        if validation_error is not None:
            return PostProcessResult(
                output_parameters={}, figures=[raw.figure], validation_error=validation_error
            )

        (parameter,) = self.output_parameters.values()
        parameter.value = fidelity
        parameter.error = error
        return PostProcessResult(
            output_parameters=self.attach_execution_id(execution_id), figures=[raw.figure]
        )
