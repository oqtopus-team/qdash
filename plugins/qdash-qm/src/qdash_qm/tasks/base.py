"""Shared behavior of the calibration tasks that run on the ``qm`` backend.

Each task owns its experiment: its module defines the native QUA program builder, and the
task's ``run`` hands the backend a :class:`~qdash_qm.backend.QuaProgramRequest` carrying that
builder, the QuAM qubit of the qid, and the sweep axes. The backend runs every request the
same way (cluster lock, quantum machine, queue, timeouts, stream fetching) and returns a
:class:`~qdash_qm.backend.QuaProgramResult`. The builders import ``qm.qua`` only when called,
so importing a task module never needs the ``backend`` extra.

The averaged IQ data are handed to QDash as ``PreFitRawData`` in
:meth:`QMTask.extract_raw_data`, before :meth:`postprocess`, so they are saved even when the
analysis or the figure fails. A result QDash should not store is rejected with
``validation_error``: data that are not finite, a fit below ``r2_threshold``, or a fit that
ended at the edge of its search range. The figure is still saved for inspection.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from itertools import pairwise
from typing import TYPE_CHECKING, Any, Final

import numpy as np
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    FigureArtifact,
    PostProcessResult,
    PreFitRawData,
    PreProcessResult,
    RunResult,
)
from qdash.plugin_sdk.input_resolution import resolve_database_inputs
from qdash_qm.backend import QMBackend, QuaProgramRequest, QuaProgramResult

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from qdash_qm.analysis.fitting import FitResult

# QUA durations are in clock cycles of 4 ns, and wait() needs at least 4 cycles.
CLOCK_CYCLE_NS: Final = 4
MIN_WAIT_NS: Final = 16
# The OPX accepts intermediate frequencies up to 500 MHz in magnitude.
MAX_INTERMEDIATE_FREQUENCY_HZ: Final = 500_000_000
# QUA amplitude_scale is a fixed-point value in [-2, 2 - 2^-16], and a scaled waveform must stay
# below the DAC's full scale of 1.0, or the controller clips it.
QUA_AMPLITUDE_STEP: Final = 2.0**-16
QUA_AMPLITUDE_SCALE_MIN: Final = -2.0
QUA_AMPLITUDE_SCALE_MAX: Final = 2.0 - QUA_AMPLITUDE_STEP
MAX_WAVEFORM_PEAK: Final = 1.0
_HZ_PER_GHZ: Final = 1e9


def check_count(name: str, value: int) -> int:
    """Return ``value`` if it is a positive integer.

    Raises:
        ValueError: Otherwise.

    """
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer, got {value!r}")
    return value


def check_wait_ns(name: str, value: int) -> int:
    """Return ``value`` if it is a valid QUA wait: a multiple of 4 ns of at least 16 ns.

    Raises:
        ValueError: Otherwise.

    """
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < MIN_WAIT_NS
        or value % CLOCK_CYCLE_NS
    ):
        raise ValueError(
            f"{name} must be a multiple of {CLOCK_CYCLE_NS} ns of at least {MIN_WAIT_NS} ns, "
            f"got {value!r}"
        )
    return value


def check_sweep(name: str, values: Sequence[int]) -> tuple[int, ...]:
    """Return ``values`` if they are at least two strictly increasing points.

    Raises:
        ValueError: Otherwise.

    """
    if len(values) < 2:
        raise ValueError(f"{name} needs at least two points")
    if any(b <= a for a, b in pairwise(values)):
        raise ValueError(f"{name} must be strictly increasing")
    return tuple(values)


def check_delay_sweep(name: str, values: Sequence[int]) -> tuple[int, ...]:
    """Return ``values`` if they are increasing QUA waits: multiples of 4 ns of at least 16 ns.

    Raises:
        ValueError: Otherwise.

    """
    delays = check_sweep(name, values)
    if delays[0] < MIN_WAIT_NS or any(d % CLOCK_CYCLE_NS for d in delays):
        raise ValueError(
            f"{name} must be multiples of {CLOCK_CYCLE_NS} ns of at least {MIN_WAIT_NS} ns"
        )
    return delays


def check_amplitude_scales(name: str, values: Sequence[float]) -> tuple[float, ...]:
    """Return ``values`` if QUA can represent each as an ``amplitude_scale``.

    Raises:
        ValueError: If a value is not finite or lies outside ``[-2, 2 - 2^-16]``.

    """
    scales = tuple(float(v) for v in values)
    if not all(math.isfinite(v) for v in scales):
        raise ValueError(f"{name} must be finite")
    if any(v < QUA_AMPLITUDE_SCALE_MIN or v > QUA_AMPLITUDE_SCALE_MAX for v in scales):
        raise ValueError(f"{name} must lie in the QUA amplitude_scale range [-2, 2 - 2^-16]")
    return scales


def pulse_amplitude(channel: Any, operation: str) -> float:
    """Return the ``amplitude`` of QuAM operation ``operation`` on ``channel``.

    Raises:
        ValueError: If the channel has no such operation or it has no finite amplitude.

    """
    operations = getattr(channel, "operations", None)
    if operations is None or operation not in operations:
        known = sorted(operations) if operations is not None else []
        raise ValueError(
            f"QuAM channel {getattr(channel, 'name', channel)!r} has no {operation!r} "
            f"operation; it defines {', '.join(known) or 'none'}"
        )
    amplitude = getattr(operations[operation], "amplitude", None)
    if (
        isinstance(amplitude, bool)
        or not isinstance(amplitude, (int, float))
        or not math.isfinite(amplitude)
    ):
        raise ValueError(
            f"QuAM operation {operation!r} on {getattr(channel, 'name', channel)!r} has no "
            "numeric amplitude to check the scaled waveform against the DAC range"
        )
    return float(amplitude)


def check_scaled_peak(channel: Any, operation: str, scales: Sequence[float]) -> float:
    """Return the pulse amplitude if every scaled peak stays below the DAC full scale.

    Raises:
        ValueError: If the operation has no amplitude or ``|amplitude * scale|`` reaches 1.0.

    """
    amplitude = pulse_amplitude(channel, operation)
    worst = max(abs(s) for s in scales) if scales else 1.0
    if abs(amplitude) * worst >= MAX_WAVEFORM_PEAK:
        raise ValueError(
            f"{operation!r} on {getattr(channel, 'name', channel)!r} would clip: amplitude "
            f"{amplitude:.4f} x scale {worst:.4f} = {abs(amplitude) * worst:.4f} reaches the "
            f"DAC full scale {MAX_WAVEFORM_PEAK}"
        )
    return amplitude


def retuned_intermediate_frequency(channel: Any, target_hz: float) -> int:
    """Return the intermediate frequency that plays ``channel`` at RF ``target_hz``.

    The local oscillator stays where QuAM put it, so only the intermediate frequency moves.

    Raises:
        ValueError: If the channel reports no RF frequency or the shift leaves the OPX range.

    """
    configured_rf = rf_frequency_hz(channel)
    return check_intermediate_frequency(
        str(channel.name),
        int(channel.intermediate_frequency) + round(target_hz - configured_rf),
    )


@dataclass(frozen=True)
class Retuning:
    """Intermediate-frequency updates that play a qubit's channels at stored frequencies.

    Attributes:
        updates: Each QuAM channel and the intermediate frequency it moves to.
        metadata: The RF and intermediate frequencies used, to keep with the data.

    """

    updates: tuple[tuple[Any, int], ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def apply(self) -> None:
        """Emit the ``update_frequency`` statements; call it inside the QUA program."""
        for channel, frequency in self.updates:
            channel.update_frequency(frequency)


def retune(
    qubit: Any,
    *,
    drive_frequency_hz: float | None = None,
    readout_frequency_hz: float | None = None,
) -> Retuning:
    """Return the updates that drive and read out ``qubit`` at the given RF frequencies.

    A frequency left ``None`` keeps the QuAM configuration of that channel.

    Raises:
        ValueError: If a channel reports no RF frequency or a shift leaves the OPX range.

    """
    updates: list[tuple[Any, int]] = []
    metadata: dict[str, Any] = {}
    for prefix, channel, target_hz in (
        ("xy", qubit.xy, drive_frequency_hz),
        ("resonator", qubit.resonator, readout_frequency_hz),
    ):
        if target_hz is None:
            continue
        frequency = retuned_intermediate_frequency(channel, target_hz)
        updates.append((channel, frequency))
        metadata[f"{prefix}_rf_frequency_hz"] = target_hz
        metadata[f"{prefix}_intermediate_frequency_hz"] = frequency
    return Retuning(updates=tuple(updates), metadata=metadata)


def check_intermediate_frequency(element: str, frequency_hz: int) -> int:
    """Return ``frequency_hz`` if the OPX can play it as an intermediate frequency.

    Raises:
        ValueError: If its magnitude exceeds 500 MHz.

    """
    if abs(frequency_hz) > MAX_INTERMEDIATE_FREQUENCY_HZ:
        raise ValueError(
            f"{element} would need an intermediate frequency of {frequency_hz / 1e6:.1f} MHz, "
            f"beyond ±{MAX_INTERMEDIATE_FREQUENCY_HZ / 1e6:.0f} MHz"
        )
    return frequency_hz


def rf_frequency_hz(channel: Any) -> float:
    """Return the RF frequency, in Hz, a QuAM channel is configured at.

    Raises:
        ValueError: If the channel reports no finite numeric ``RF_frequency``.

    """
    rf = getattr(channel, "RF_frequency", None)
    if isinstance(rf, bool) or not isinstance(rf, (int, float)) or not math.isfinite(rf):
        raise ValueError(
            f"QuAM channel {getattr(channel, 'name', channel)!r} has no numeric RF_frequency"
        )
    return float(rf)


class QMTask(BaseTask):
    """Base class of the ``qm`` backend's tasks; registers no task itself.

    A subclass implements :meth:`program_request`, which validates its run parameters and
    inputs and returns the request its own QUA builder serves, and ``run``, which hands that
    request to :meth:`QMBackend.run_qua_program`.
    """

    backend: str = "qm"
    name: str = ""

    @staticmethod
    def qm_backend(backend: BaseBackend) -> QMBackend:
        """Return ``backend`` as the QM backend these tasks need.

        Raises:
            TypeError: If the task runs on another backend.

        """
        if not isinstance(backend, QMBackend):
            raise TypeError(f"QM tasks need a QMBackend, got {type(backend).__name__}")
        return backend

    def program_request(self, qubit: str) -> QuaProgramRequest:
        """Return this task's QUA program request for QuAM qubit ``qubit``.

        Raises:
            ValueError: If the run parameters or inputs do not make a valid program.

        """
        raise NotImplementedError

    @override
    def run_int(self, key: str) -> int:
        """Return run parameter ``key`` as an integer.

        Raises:
            ValueError: If the value is not an integral number.

        """
        value = self.run_parameters[key].value
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
            raise ValueError(f"{self.name} run parameter {key!r} must be an integer: {value!r}")
        return int(value)

    @override
    def run_sweep(self, key: str) -> tuple[int, ...]:
        """Return the integer points of sweep run parameter ``key``.

        A ``[start, stop, step]`` triple (``np.arange``) is expanded with ``stop`` excluded;
        a ``list`` value is taken as explicit points.

        Raises:
            TypeError: If the value is not a list or tuple.
            ValueError: If the sweep is not integral or a triple has a zero step.

        """
        model = self.run_parameters[key]
        value = model.value
        if not isinstance(value, (list, tuple)):
            raise TypeError(f"{self.name} run parameter {key!r} must be a sweep: {value!r}")
        if model.value_type == "list":
            points = list(value)
        else:
            if len(value) != 3 or value[2] == 0:
                raise ValueError(
                    f"{self.name} run parameter {key!r} must be [start, stop, step]: {value!r}"
                )
            points = np.arange(value[0], value[1], value[2]).tolist()
        if any(isinstance(p, bool) or p != int(p) for p in points):
            raise ValueError(f"{self.name} run parameter {key!r} must hold integers")
        return tuple(int(p) for p in points)

    @override
    def run_float(self, key: str) -> float:
        """Return run parameter ``key`` as a finite float.

        Raises:
            ValueError: If the value is not a finite number.

        """
        value = self.run_parameters[key].value
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError(
                f"{self.name} run parameter {key!r} must be a finite number: {value!r}"
            )
        return float(value)

    @override
    def run_str(self, key: str) -> str:
        """Return run parameter ``key`` as a non-empty string, such as a QuAM operation name.

        Raises:
            ValueError: If the value is not a non-empty string.

        """
        value = self.run_parameters[key].value
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{self.name} run parameter {key!r} must be a non-empty string")
        return value

    def run_float_sweep(self, key: str) -> tuple[float, ...]:
        """Return the points of float sweep run parameter ``key``.

        A sweep constructor (``np.linspace``, ``np.arange``...) is expanded by the SDK; a
        ``list`` value is taken as explicit points.

        Raises:
            TypeError: If the value is not a sweep.
            ValueError: If a point is not a finite number.

        """
        model = self.run_parameters[key]
        if not isinstance(model.value, (list, tuple)):
            raise TypeError(f"{self.name} run parameter {key!r} must be a sweep: {model.value!r}")
        try:
            points = list(model.get_value())
        except (TypeError, ValueError) as e:
            raise ValueError(f"{self.name} run parameter {key!r} is not a sweep: {e}") from e
        if any(
            isinstance(p, bool) or not isinstance(p, (int, float)) or not math.isfinite(p)
            for p in points
        ):
            raise ValueError(f"{self.name} run parameter {key!r} must hold finite numbers")
        return tuple(float(p) for p in points)

    def input_hz(self, key: str) -> float | None:
        """Return frequency input ``key``, declared in GHz, in Hz, or ``None`` when not set.

        Raises:
            TypeError: If the value is not a number.
            ValueError: If the value is not finite.

        """
        value = self.input_value(key)
        return None if value is None else value * _HZ_PER_GHZ

    def input_value(self, key: str) -> float | None:
        """Return resolved input ``key`` in its declared unit, or ``None`` when it is not set.

        Raises:
            TypeError: If the value is not a number.
            ValueError: If the value is not finite.

        """
        value = self.input_parameters[key].value
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(f"{self.name} input {key!r} is not a number: {value!r}")
        if not math.isfinite(value):
            raise ValueError(f"{self.name} input {key!r} is not finite: {value!r}")
        return float(value)

    @override
    def preprocess(self, backend: BaseBackend, qid: str) -> PreProcessResult:
        """Resolve the declared inputs from the qubit's stored calibration.

        The QuAM state supplies the pulses and wiring; an input only overrides what it names.
        """
        declarations = type(self).input_spec
        if declarations and qid and not self.input_parameters_from_snapshot:
            stored = self.qm_backend(backend).calibration_data(qid)
            resolved = resolve_database_inputs(declarations, stored, self.input_parameters)
            # Keep what was stored before failing: QDash applies input overrides after a failed
            # preprocess, and they may supply only the missing inputs.
            self.input_parameters = resolved.inputs
            resolved.raise_for_missing()
        return PreProcessResult(
            input_parameters=self.input_parameters, run_parameters=self.run_parameters
        )

    @override
    def prepare_run(self, backend: BaseBackend, qid: str) -> None:
        """Check the qubit, the inputs, and the run parameters before the cluster is claimed.

        Raises:
            QuamStateError: If ``qid`` has no QuAM qubit with ``xy`` and ``resonator``.
            TypeError: If a run parameter or input has the wrong type.
            ValueError: If the run parameters or inputs do not make a valid program.

        """
        self.program_request(self.qm_backend(backend).resolve_qubit(qid))

    @staticmethod
    def program_result(run_result: RunResult) -> QuaProgramResult:
        """Return the program result a ``run`` stored.

        Raises:
            TypeError: If the run result holds something else.

        """
        result = run_result.raw_result
        if not isinstance(result, QuaProgramResult):
            raise TypeError(f"Expected a QuaProgramResult, got {type(result).__name__}")
        return result

    def raw_axes(self, result: QuaProgramResult) -> dict[str, np.ndarray]:
        """Return the sweep axes saved with the raw data; a task may add derived ones."""
        return {name: np.array(values) for name, values in result.request.axes.items()}

    @override
    def extract_raw_data(self, run_result: RunResult) -> list[Any]:
        """Return the averaged complex IQ and its sweep axes, saved before postprocessing."""
        result = self.program_result(run_result)
        return [
            PreFitRawData(
                target=result.request.qubit,
                data=result.iq(),
                axes=self.raw_axes(result),
                source_type=result.request.name,
            )
        ]

    @override
    def reject(
        self, qid: str, reason: str, figure: FigureArtifact | Sequence[FigureArtifact]
    ) -> PostProcessResult:
        """Return a result QDash saves the figures of but stores no output from."""
        return PostProcessResult(
            output_parameters={},
            figures=[figure] if isinstance(figure, FigureArtifact) else list(figure),
            validation_error=f"{self.name} rejected qid={qid}: {reason}",
        )

    def check_fit(self, fit: FitResult, shape_parameter: str) -> str | None:
        """Return why ``fit`` must not be stored, or ``None`` when it may.

        A fit is refused when its R² or ``shape_parameter`` is not finite, when R² is at or
        below ``r2_threshold``, or when it ended at the edge of its search range.
        """
        value = fit.params[shape_parameter]
        if not (math.isfinite(fit.r2) and math.isfinite(value)):
            return f"the fit returned non-finite values (R²={fit.r2}, {shape_parameter}={value})"
        if self.r2_is_lower_than_threshold(fit.r2):
            return f"R²={fit.r2:.3f} is at or below the threshold {self.r2_threshold}"
        if fit.at_bound:
            return f"the fitted {shape_parameter} lies at the edge of the sweep's search range"
        return None
