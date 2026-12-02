"""Shared measurement and validation for EF and FH chevrons."""

from __future__ import annotations

import logging
import math
from abc import abstractmethod
from contextlib import ExitStack, contextmanager
from typing import TYPE_CHECKING, Any, ClassVar, TypeVar, cast

import numpy as np
from numpy.linalg import LinAlgError
from prefect import get_run_logger
from prefect.exceptions import MissingContextError
from typing_extensions import override

from qdash.analysis.transmon_harmonics import TransmonHarmonicsFit, fit_transmon_harmonics
from qdash.common.units import Unit
from qdash.workflow.calibtasks.base import PostProcessResult, RunResult
from qdash.workflow.calibtasks.qubex.base import QubexTask
from qdash.workflow.calibtasks.qubex.output_units import from_ghz
from qdash.workflow.calibtasks.qubex.validation import (
    finite_value_error,
    first_validation_error,
    require_ef_configuration,
    require_fh_configuration,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping, MutableMapping

    from numpy.typing import NDArray
    from qubex import Experiment
    from qubex.experiment.models.result import Result

    from qdash.workflow.engine.backend.base import BaseBackend
    from qdash.workflow.engine.backend.qubex import QubexBackend


logger = logging.getLogger(__name__)

Entry = TypeVar("Entry")


@contextmanager
def _restore_entry(
    get_entries: Callable[[], MutableMapping[str, Entry]], label: str
) -> Generator[None, None, None]:
    # Remove pulse entries before rewriting them so Qubex's timestamp merge
    # accepts restored inputs even when their timestamps match.
    previous = get_entries().pop(label, None)
    try:
        yield
    finally:
        entries = get_entries()
        if previous is None:
            entries.pop(label, None)
        else:
            entries[label] = previous


class HigherTransitionChevronTask(QubexTask):
    """Run the transition-specific estimator and validate fixed-sweep bounds."""

    fixed_sweep: ClassVar[bool] = False

    @override
    def validate_run_snapshot(self, parameters: Mapping[str, Any]) -> None:
        """Check that a replay uses settings recorded by a fixed run."""
        if self.fixed_sweep and not {"center_frequency", "drive_amplitude"} <= parameters.keys():
            raise ValueError(
                f"{self.name} needs a fixed-chevron snapshot with center_frequency and "
                "drive_amplitude. Start a new run to use the current task definition."
            )

    @override
    def prepare_run(self, backend: BaseBackend, qid: str) -> None:
        if not self.fixed_sweep:
            super().prepare_run(cast("QubexBackend", backend), qid)

    @contextmanager
    def _chevron_inputs(
        self,
        backend: QubexBackend,
        qid: str,
        label: str,
        control_amplitude: float,
        *,
        ef_label: str | None = None,
    ) -> Generator[None, None, None]:
        exp = cast("Experiment", self.get_experiment(backend))
        readout_amplitude = self._get_calibration_value("readout_amplitude")
        with ExitStack() as stack:
            if self.fixed_sweep:
                note = exp.calib_note
                stack.enter_context(_restore_entry(lambda: note.hpi_params, label))
                if ef_label is not None:
                    stack.enter_context(_restore_entry(lambda: note.pi_params, ef_label))
                self._restore_qubit_pulse_context(backend, qid)
                stack.enter_context(_restore_entry(lambda: exp.params.control_amplitude, label))
                stack.enter_context(_restore_entry(lambda: exp.params.readout_amplitude, label))
            exp.params.control_amplitude[label] = control_amplitude
            exp.params.readout_amplitude[label] = readout_amplitude
            yield

    @abstractmethod
    def _estimate_chevron(
        self, exp: Experiment, label: str, frequency: float, amplitude: float
    ) -> Result:
        """Estimate the resonance from the specified drive frequency and amplitude."""

    def _run_fixed_sweep(
        self,
        estimator: Callable[..., Result],
        exp: Experiment,
        label: str,
        frequency: float,
        amplitude: float,
    ) -> Result:
        center_parameter = self.run_parameters["center_frequency"]
        amplitude_parameter = self.run_parameters["drive_amplitude"]
        center = frequency if center_parameter.value is None else center_parameter.get_value()
        drive = amplitude if amplitude_parameter.value is None else amplitude_parameter.get_value()

        for name, value, maximum in (
            ("center_frequency", center, None),
            ("drive_amplitude", drive, 1.0),
        ):
            error = finite_value_error(value, name, maximum=maximum)
            if error is not None:
                raise ValueError(error)
            if value <= 0:
                raise ValueError(f"{name} must be positive: {value}")

        detuning = self._sweep_points("detuning_range")
        duration = self._sweep_points("time_range")
        if center + detuning[0] <= 0:
            raise ValueError("The lowest drive frequency in the chevron sweep must be positive")
        if duration[0] < 0:
            raise ValueError("time_range must contain only non-negative durations")

        shots = self.run_parameters["shots"].get_value()
        interval = self.run_parameters["interval"].get_value()
        if shots <= 0:
            raise ValueError("shots must be positive")
        if not math.isfinite(interval) or interval <= 0:
            raise ValueError("interval must be finite and positive")

        center_parameter.value = center
        amplitude_parameter.value = drive
        return estimator(
            exp=exp,
            targets=[label],
            frequencies={label: center},
            amplitudes={label: drive},
            detuning_range=detuning,
            time_range=duration,
            n_shots=shots,
            shot_interval=interval,
            plot=False,
            save_image=False,
        )

    def _sweep_points(self, name: str) -> NDArray[np.float64]:
        points = np.asarray(self.run_parameters[name].get_value(), dtype=np.float64)
        if (
            points.ndim != 1
            or points.size < 2
            or not np.isfinite(points).all()
            or not (np.diff(points) > 0).all()
        ):
            raise ValueError(f"{name} must contain at least two finite, increasing points")
        return points

    def _sweep_frequency_error(
        self, result: Result, label: str, frequency: float | None
    ) -> str | None:
        if not self.fixed_sweep or frequency is None or not np.isfinite(frequency):
            return None

        # Qubex also tests trial resonances beyond the frequencies it drove.
        target_results = cast("Mapping[str, Mapping[str, float]]", result.data["results"])
        center = target_results[label]["frequency_used"]
        detuning = cast("NDArray[np.float64]", result.data["detuning_range"])
        lower = center + float(detuning.min())
        upper = center + float(detuning.max())
        if lower <= frequency <= upper:
            return None
        return (
            f"{label} resonance {frequency:.9g} GHz is outside the measured sweep "
            f"[{lower:.9g}, {upper:.9g}] GHz"
        )


class EFChevronTask(HigherTransitionChevronTask):
    """Prepare the EF transition and process its chevron result."""

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        exp = self.get_experiment(backend)
        label = exp.ctx.resolve_ef_label(self.get_qubit_label(backend, qid))
        result = run_result.raw_result
        frequency = result.data["resonant_frequencies"].get(label)
        ge_frequency = self._get_calibration_value("control_frequency")
        anharmonicity = None if frequency is None else frequency - ge_frequency
        threshold = self.run_parameters["minimum_peak_background_rms_ratio"].get_value()
        threshold_error = finite_value_error(
            threshold, "minimum_peak_background_rms_ratio", minimum=0
        )
        self.output_parameters["ef_frequency"].value = frequency
        # Qubex frequencies are in GHz; QDash stores the anharmonicity in MHz.
        self.output_parameters["qubit_anharmonicity"].value = from_ghz(anharmonicity, Unit.MHz)
        # Keep the final chevron and its transform together at the front.
        final_keys = (f"{label}_measurement", f"{label}_transform")
        figures = [result.figures[key] for key in final_keys if key in result.figures]
        figures.extend(figure for key, figure in result.figures.items() if key not in final_keys)
        return PostProcessResult(
            output_parameters=self.attach_execution_id(execution_id),
            figures=figures,
            validation_error=first_validation_error(
                finite_value_error(frequency, "ef_frequency", minimum=0),
                finite_value_error(anharmonicity, "qubit_anharmonicity", maximum=0),
                self._sweep_frequency_error(result, label, frequency),
                threshold_error,
                finite_value_error(
                    result.data["peak_background_rms_ratios"].get(label),
                    "EF chevron peak/background RMS ratio",
                    minimum=threshold if threshold_error is None else None,
                ),
            ),
        )

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        require_ef_configuration(exp, label)
        control_amplitude = self._get_calibration_value("control_amplitude")
        ge_frequency = self._get_calibration_value("control_frequency")
        configured_ef_frequency = exp.quantum_system.get_qubit(label).control_frequency_ef_value
        if configured_ef_frequency is not None and math.isfinite(configured_ef_frequency):
            ef_frequency = float(configured_ef_frequency)
        else:
            # Match Qubex's missing-anharmonicity default (E_J / E_C = 50)
            # without allowing a persisted spectroscopy estimate to affect the seed.
            ef_frequency = ge_frequency * 18 / 19
        with (
            self._chevron_inputs(backend, qid, label, control_amplitude),
            exp.modified_frequencies(
                {
                    exp.ctx.resolve_ge_label(label): ge_frequency,
                    exp.ctx.resolve_read_label(label): self._get_calibration_value(
                        "readout_frequency"
                    ),
                }
            ),
        ):
            result = self._estimate_chevron(
                exp, label, ef_frequency, control_amplitude / math.sqrt(2)
            )
        return RunResult(raw_result=result)

    @override
    def batch_run(self, backend: QubexBackend, qids: list[str]) -> RunResult:
        raise NotImplementedError(f"{self.name} does not support batch execution")


class FHChevronTask(HigherTransitionChevronTask):
    """Prepare the FH transition and process its chevron result."""

    @override
    def resolve_run_parameters(self, backend: BaseBackend, qid: str) -> None:
        """Restore the harmonic fit limit when replaying an older parameter snapshot."""
        super().resolve_run_parameters(cast("QubexBackend", backend), qid)
        name = "maximum_harmonic_fit_residual"
        if name not in self.run_parameters:
            self.run_parameters[name] = self.run_spec[name].create_model()

    def _measured_frequency(self, name: str) -> float | None:
        measured = self.input_parameters.get(name)
        if measured is None or measured.value is None:
            return None
        frequency = float(measured.value)
        return frequency if math.isfinite(frequency) and frequency > 0 else None

    def _harmonic_fit_frequency(self, measured_name: str, drive_name: str) -> float:
        measured = self._measured_frequency(measured_name)
        if measured is not None:
            return measured
        if self.input_parameters_from_snapshot:
            raise ValueError(f"the snapshot lacks a valid {measured_name} resonance")
        if drive_name in self.input_overrides:
            raise ValueError(f"{measured_name} is unavailable and {drive_name} was overridden")
        return self._get_calibration_value(drive_name)

    def _fit_harmonics(self, qid: str, fh_frequency: float) -> TransmonHarmonicsFit | None:
        try:
            run_logger = get_run_logger()
        except MissingContextError:
            run_logger = logger
        try:
            limit_name = "maximum_harmonic_fit_residual"
            raw_limit = self.run_parameters[limit_name].get_value()
            limit_error = finite_value_error(raw_limit, limit_name, minimum=0)
            if limit_error is not None:
                raise ValueError(limit_error)
            limit = float(raw_limit)
            fit = fit_transmon_harmonics(
                ge_frequency=self._harmonic_fit_frequency("qubit_frequency", "control_frequency"),
                ef_frequency=self._harmonic_fit_frequency("ef_frequency", "control_frequency_ef"),
                fh_frequency=fh_frequency,
            )
            if fit.active_bounds:
                run_logger.warning(
                    "Harmonic fit for qid=%s reached parameter bounds for %s",
                    qid,
                    ", ".join(fit.active_bounds),
                )
            if not fit.success:
                raise ValueError(fit.message)
            if fit.max_abs_residual > limit:
                raise ValueError(
                    f"maximum transition residual {fit.max_abs_residual:.6g} GHz "
                    f"exceeds the {limit:.6g} GHz limit"
                )
        except (ValueError, LinAlgError, OverflowError) as exc:
            run_logger.warning("Skipping transmon harmonic energies for qid=%s: %s", qid, exc)
            return None
        return fit

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        exp = self.get_experiment(backend)
        label = exp.ctx.resolve_fh_label(self.get_qubit_label(backend, qid))
        result = run_result.raw_result
        frequency = result.data["resonant_frequencies"].get(label)
        ef_frequency = self._measured_frequency("ef_frequency")
        if ef_frequency is None:
            ef_frequency = self._get_calibration_value("control_frequency_ef")
        threshold = self.run_parameters["minimum_peak_background_rms_ratio"].get_value()
        threshold_error = finite_value_error(
            threshold, "minimum_peak_background_rms_ratio", minimum=0
        )
        frequency_error = finite_value_error(
            frequency, "fh_frequency", minimum=0, maximum=ef_frequency
        )
        if frequency_error is None and float(frequency) == 0:
            frequency_error = "fh_frequency must be positive"
        validation_error = first_validation_error(
            frequency_error,
            self._sweep_frequency_error(result, label, frequency),
            threshold_error,
            finite_value_error(
                result.data["peak_background_rms_ratios"].get(label),
                "FH chevron peak/background RMS ratio",
                minimum=threshold if threshold_error is None else None,
            ),
        )
        self.output_parameters["fh_frequency"].value = frequency
        declared_outputs = self.attach_execution_id(execution_id)
        output_parameters = {"fh_frequency": declared_outputs["fh_frequency"]}
        if validation_error is None:
            fit = self._fit_harmonics(qid, float(frequency))
            if fit is not None:
                for name, energy in (
                    ("charging_energy", fit.ec),
                    ("josephson_energy_first_harmonic", fit.ej1),
                    ("josephson_energy_second_harmonic", fit.ej2),
                ):
                    output_parameters[name] = declared_outputs[name].model_copy(
                        update={"value": energy}
                    )

        final_keys = (f"{label}_measurement", f"{label}_transform")
        figures = [result.figures[key] for key in final_keys if key in result.figures]
        figures.extend(figure for key, figure in result.figures.items() if key not in final_keys)
        return PostProcessResult(
            output_parameters=output_parameters,
            figures=figures,
            validation_error=validation_error,
        )

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        require_fh_configuration(exp, label)
        control_amplitude = self._get_calibration_value("control_amplitude")
        ge_frequency = self._get_calibration_value("control_frequency")
        ef_frequency = self._get_calibration_value("control_frequency_ef")
        configured_fh_frequency = exp.quantum_system.get_qubit(label).control_frequency_fh_value
        if configured_fh_frequency is not None and math.isfinite(configured_fh_frequency):
            fh_frequency = float(configured_fh_frequency)
        else:
            fh_frequency = 2 * ef_frequency - ge_frequency
        ef_label = exp.ctx.resolve_ef_label(label)
        with (
            self._chevron_inputs(backend, qid, label, control_amplitude, ef_label=ef_label),
            exp.modified_frequencies(
                {
                    exp.ctx.resolve_ge_label(label): ge_frequency,
                    ef_label: ef_frequency,
                    exp.ctx.resolve_read_label(label): self._get_calibration_value(
                        "readout_frequency"
                    ),
                }
            ),
        ):
            result = self._estimate_chevron(
                exp, label, fh_frequency, control_amplitude / math.sqrt(3)
            )
        return RunResult(raw_result=result)

    @override
    def batch_run(self, backend: QubexBackend, qids: list[str]) -> RunResult:
        raise NotImplementedError(f"{self.name} does not support batch execution")
