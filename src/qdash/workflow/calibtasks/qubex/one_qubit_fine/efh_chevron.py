"""Shared measurement and validation helpers for EF and FH chevron tasks."""

from __future__ import annotations

import logging
import math
from contextlib import ExitStack, contextmanager
from typing import TYPE_CHECKING, Any, TypeVar, cast

import numpy as np
from numpy.linalg import LinAlgError

from qdash.analysis.transmon_harmonics import TransmonHarmonicsFit, fit_transmon_harmonics
from qdash.workflow.calibtasks.qubex._runtime.validation import finite_value_error
from qdash.workflow.logging_config import run_logger

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping, MutableMapping

    from numpy.typing import NDArray
    from qubex import Experiment
    from qubex.experiment.models.result import Result

    from qdash.workflow.backends.qubex import QubexBackend
    from qdash.workflow.calibtasks.qubex.base import QubexTask


logger = logging.getLogger(__name__)

Entry = TypeVar("Entry")

HARMONIC_FIT_LIMIT = "maximum_harmonic_fit_residual"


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


def validate_fixed_chevron_snapshot(task_name: str, parameters: Mapping[str, Any]) -> None:
    """Check that a replay uses settings recorded by a fixed run."""
    if not {"center_frequency", "drive_amplitude"} <= parameters.keys():
        raise ValueError(
            f"{task_name} needs a fixed-chevron snapshot with center_frequency and "
            "drive_amplitude. Start a new run to use the current task definition."
        )


@contextmanager
def fixed_chevron_inputs(
    task: QubexTask,
    backend: QubexBackend,
    qid: str,
    label: str,
    control_amplitude: float,
    *,
    ef_label: str | None = None,
) -> Generator[None, None, None]:
    """Apply the task's pulse inputs to the session and restore the previous values afterwards.

    Fixed chevrons do not publish calibration-note values, so the session must not keep the
    temporary preparation pulses or drive amplitudes once the measurement finishes.
    """
    exp = cast("Experiment", task.get_experiment(backend))
    readout_amplitude = task._get_calibration_value("readout_amplitude")
    with ExitStack() as stack:
        note = exp.calib_note
        stack.enter_context(_restore_entry(lambda: note.hpi_params, label))
        if ef_label is not None:
            stack.enter_context(_restore_entry(lambda: note.pi_params, ef_label))
        task._restore_qubit_pulse_context(backend, qid)
        stack.enter_context(_restore_entry(lambda: exp.params.control_amplitude, label))
        stack.enter_context(_restore_entry(lambda: exp.params.readout_amplitude, label))
        exp.params.control_amplitude[label] = control_amplitude
        exp.params.readout_amplitude[label] = readout_amplitude
        yield


def resolve_ef_seed_frequency(exp: Experiment, label: str, ge_frequency: float) -> float:
    """Return the configured EF frequency, or Qubex's default estimate from the GE frequency."""
    configured = exp.quantum_system.get_qubit(label).control_frequency_ef_value
    if configured is not None and math.isfinite(configured):
        return float(configured)
    # Match Qubex's missing-anharmonicity default (E_J / E_C = 50)
    # without allowing a persisted spectroscopy estimate to affect the seed.
    return ge_frequency * 18 / 19


def resolve_fh_seed_frequency(
    exp: Experiment, label: str, ge_frequency: float, ef_frequency: float
) -> float:
    """Return the configured FH frequency, or the equal-anharmonicity estimate."""
    configured = exp.quantum_system.get_qubit(label).control_frequency_fh_value
    if configured is not None and math.isfinite(configured):
        return float(configured)
    return 2 * ef_frequency - ge_frequency


def _sweep_points(task: QubexTask, name: str) -> NDArray[np.float64]:
    points = np.asarray(task.run_parameters[name].get_value(), dtype=np.float64)
    if (
        points.ndim != 1
        or points.size < 2
        or not np.isfinite(points).all()
        or not (np.diff(points) > 0).all()
    ):
        raise ValueError(f"{name} must contain at least two finite, increasing points")
    return points


def run_fixed_chevron_sweep(
    task: QubexTask,
    estimator: Callable[..., Result],
    exp: Experiment,
    label: str,
    frequency: float,
    amplitude: float,
) -> Result:
    """Validate the fixed sweep, record its effective drive, and run the estimator.

    ``frequency`` and ``amplitude`` are the defaults used when the task leaves
    ``center_frequency`` or ``drive_amplitude`` unset.
    """
    center_parameter = task.run_parameters["center_frequency"]
    amplitude_parameter = task.run_parameters["drive_amplitude"]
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

    detuning = _sweep_points(task, "detuning_range")
    duration = _sweep_points(task, "time_range")
    if center + detuning[0] <= 0:
        raise ValueError("The lowest drive frequency in the chevron sweep must be positive")
    if duration[0] < 0:
        raise ValueError("time_range must contain only non-negative durations")

    shots = task.run_parameters["shots"].get_value()
    interval = task.run_parameters["interval"].get_value()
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


def fixed_sweep_frequency_error(result: Result, label: str, frequency: float | None) -> str | None:
    """Reject a resonance that lies outside the frequencies a fixed sweep drove."""
    if frequency is None or not np.isfinite(frequency):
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


def order_chevron_figures(result: Result, label: str) -> list[Any]:
    """Keep the final chevron and its transform together at the front."""
    # Chevron estimators always attach named figures.
    by_key = cast("Mapping[str, Any]", result.figures)
    final_keys = (f"{label}_measurement", f"{label}_transform")
    figures = [by_key[key] for key in final_keys if key in by_key]
    figures.extend(figure for key, figure in by_key.items() if key not in final_keys)
    return figures


def measured_frequency(input_parameters: Mapping[str, Any], name: str) -> float | None:
    """Return a recorded resonance input when it is finite and positive."""
    measured = input_parameters.get(name)
    if measured is None or measured.value is None:
        return None
    frequency = float(measured.value)
    return frequency if math.isfinite(frequency) and frequency > 0 else None


def restore_fh_harmonic_fit_limit(task: QubexTask) -> None:
    """Restore the harmonic fit limit when replaying an older parameter snapshot."""
    if HARMONIC_FIT_LIMIT not in task.run_parameters:
        task.run_parameters[HARMONIC_FIT_LIMIT] = task.run_spec[HARMONIC_FIT_LIMIT].create_model()


def _harmonic_fit_frequency(task: QubexTask, measured_name: str, drive_name: str) -> float:
    measured = measured_frequency(task.input_parameters, measured_name)
    if measured is not None:
        return measured
    if task.input_parameters_from_snapshot:
        raise ValueError(f"the snapshot lacks a valid {measured_name} resonance")
    if drive_name in task.input_overrides:
        raise ValueError(f"{measured_name} is unavailable and {drive_name} was overridden")
    return task._get_calibration_value(drive_name)


def _accepted_harmonics_fit(
    task: QubexTask,
    qid: str,
    fh_frequency: float,
    task_logger: logging.Logger | logging.LoggerAdapter[logging.Logger],
) -> TransmonHarmonicsFit:
    """Fit the transmon harmonics, raising ValueError when the fit is not acceptable."""
    raw_limit = task.run_parameters[HARMONIC_FIT_LIMIT].get_value()
    limit_error = finite_value_error(raw_limit, HARMONIC_FIT_LIMIT, minimum=0)
    if limit_error is not None:
        raise ValueError(limit_error)
    limit = float(raw_limit)
    fit = fit_transmon_harmonics(
        ge_frequency=_harmonic_fit_frequency(task, "qubit_frequency", "control_frequency"),
        ef_frequency=_harmonic_fit_frequency(task, "ef_frequency", "control_frequency_ef"),
        fh_frequency=fh_frequency,
    )
    if fit.active_bounds:
        task_logger.warning(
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
    return fit


def fit_fh_harmonics(task: QubexTask, qid: str, fh_frequency: float) -> TransmonHarmonicsFit | None:
    """Fit EC, EJ1, and EJ2, or log why the energies are skipped and return None."""
    task_logger = run_logger(logger)
    try:
        return _accepted_harmonics_fit(task, qid, fh_frequency, task_logger)
    except (ValueError, LinAlgError, OverflowError) as exc:
        task_logger.warning("Skipping transmon harmonic energies for qid=%s: %s", qid, exc)
        return None
