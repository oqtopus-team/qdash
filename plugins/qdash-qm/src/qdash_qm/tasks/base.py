"""Shared behavior of the calibration tasks that run on the ``qm`` backend.

Each task owns its experiment: its module defines the native QUA program builder, and the
task's :meth:`~QMTask.build_request` returns a :class:`~qdash_qm.backend.QuaProgramRequest`
carrying that builder, the QuAM qubit of the qid, and the sweep axes; the task's own
``run`` hands it to the backend. The backend runs every request the
same way (cluster lock, quantum machine, queue, timeouts, stream fetching) and returns a
:class:`~qdash_qm.backend.QuaProgramResult`. The builders import ``qm.qua`` only when called,
so importing a task module never needs the ``worker`` extra.

The averaged IQ data are handed to QDash as ``PreFitRawData`` in
:meth:`QMTask.extract_raw_data`, before :meth:`postprocess`, so they are saved even when the
analysis or the figure fails. A result QDash should not store is rejected with
``validation_error``: data that are not finite, a fit below ``r2_threshold``, or a fit that
ended at the edge of its search range. The figure is still saved for inspection, and the
fit's R² is reported as the ``r2`` quality metric of either result.
"""

from __future__ import annotations

import math
from abc import abstractmethod
from dataclasses import dataclass, field
from itertools import pairwise
from typing import TYPE_CHECKING, Any, Final

import numpy as np
from typing_extensions import override

from qdash.plugin_sdk import BaseBackend, BaseTask, PreFitRawData, RunResult, r2_quality_metrics
from qdash_qm.backend import QMBackend, QuaProgramRequest, QuaProgramResult

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from qdash_qm.analysis.fitting import FitResult
    from qdash_qm.backend import BatchProgramBuilder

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


def check_count(name: str, value: int) -> int:
    """Return ``value`` if it is a positive integer.

    Raises:
        ValueError: Otherwise.

    """
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer, got {value!r}")
    return value


def check_name(name: str, value: str) -> str:
    """Return ``value`` if it is a non-empty name, such as a QuAM operation.

    Raises:
        ValueError: Otherwise.

    """
    if not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def fit_quality(*fits: FitResult | None) -> dict[str, float]:
    """Return the ``r2`` quality metric of ``fits``: the lowest finite R² among them.

    A task with several fits reports the worst one, the one that decides whether its result
    is trusted. No metric is reported when no fit has a finite R².
    """
    r2 = [fit.r2 for fit in fits if fit is not None and math.isfinite(fit.r2)]
    return r2_quality_metrics(min(r2) if r2 else None)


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
    """Base class of the ``qm`` backend's tasks; not a task itself.

    A subclass implements :meth:`build_request`, which validates its run parameters and
    inputs and returns the request its own QUA builder serves, ``run``, which hands that
    request to :meth:`QMBackend.run_qua_program`, and ``postprocess``. :meth:`prepare_run`
    checks the request before the cluster is claimed. The SDK's default ``resolve_inputs`` resolves the declared
    inputs from the qubit's stored calibration; the QuAM state supplies the pulses and wiring,
    and an input only overrides what it names.

    A task that can measure several qubits in one program implements :meth:`batch_program`
    and returns a :class:`~qdash_qm.tasks.batch.QMBatchRunner` as its ``batch_runner``.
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

    @abstractmethod
    def build_request(self, qubit: str) -> QuaProgramRequest:
        """Return this task's QUA program request for QuAM qubit ``qubit``.

        It only validates and builds: it never opens a quantum machine, because
        ``prepare_run`` calls it to fail an invalid run before the cluster is claimed.

        Raises:
            ValueError: If the run parameters or inputs do not make a valid program.

        """

    def batch_program(self, requests: Sequence[QuaProgramRequest]) -> BatchProgramBuilder:
        """Return the builder of one program that serves ``requests`` simultaneously.

        Each request is the one :meth:`build_request` returned for its qubit, and all share
        the task's run parameters.

        Raises:
            NotImplementedError: The task measures one qubit per program.
            ValueError: If the requests cannot share one program.

        """
        raise NotImplementedError(f"{self.name} measures one qubit per QUA program")

    @override
    def prepare_run(self, backend: BaseBackend, qid: str) -> None:
        """Check the qubit, the inputs, and the run parameters before the cluster is claimed.

        Raises:
            QuamStateError: If ``qid`` has no QuAM qubit with ``xy`` and ``resonator``.
            TypeError: If a run parameter or input has the wrong type.
            ValueError: If the run parameters or inputs do not make a valid program.

        """
        self.build_request(self.qm_backend(backend).resolve_qubit(qid))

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
    def extract_raw_data(self, backend: BaseBackend, qid: str, run_result: RunResult) -> list[Any]:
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

    def rejection(self, qid: str, reason: str) -> str:
        """Return the ``validation_error`` that names this task and ``qid``."""
        return f"{self.name} rejected qid={qid}: {reason}"

    def check_fit(self, fit: FitResult, shape_parameter: str) -> str | None:
        """Return why ``fit`` must not be stored, or ``None`` when it may.

        See :meth:`~qdash.plugin_sdk.BaseTask.check_fit_quality`, applied to the fit's R²,
        its ``shape_parameter``, and whether it ended at the edge of its search range.
        """
        return self.check_fit_quality(
            r2=fit.r2,
            value=fit.params[shape_parameter],
            parameter_name=shape_parameter,
            at_bound=fit.at_bound,
        )
