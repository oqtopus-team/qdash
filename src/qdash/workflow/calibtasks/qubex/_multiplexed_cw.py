"""Readout-band multiplexed CW qubit scans (temporary QDash-side shim).

Qubex's ``scan_qubit_frequencies``, ``qubit_spectroscopy`` and
``measure_qubit_resonance`` (``qubex/experiment/services/characterization_service.py``)
drive and read out one qubit per ``execute()``. The functions here scan the
qubits of one readout-band group (see ``group_qubits_by_readout_band``) at once:
each drive-frequency step plays every active qubit's Gaussian drive and
resonator readout in one ``PulseSchedule`` and runs a single
``exp.ctx.measurement.execute``. The pulses, constants, phase normalization,
figures and returned payloads are the same as Qubex's, so a group of one qubit
measures exactly what Qubex measures for that qubit.

The readout carriers of a group are centered once with
``centered_readout_group`` (sibling shim ``_multiplexed_sweep``). Each qubit's
drive sweep is planned with ``exp.ctx.system_manager.plan_frequency_sweep``
and its carrier segments are applied with ``modified_sweep_configuration``
only when the active segments change. Two qubits whose planned sweeps touch the
same ``(box, port)`` would overwrite each other's LO/CNCO, so such a group is
scanned one qubit at a time instead. The Qubex-compatible payloads and figures
are built by the sibling shim ``_multiplexed_cw_results``.

Temporary bridge: this module is intended to be upstreamed into Qubex as native
multi-target ``scan_qubit_frequencies`` / ``qubit_spectroscopy`` /
``measure_qubit_resonance`` APIs. It is cleanly detachable: its only call sites
are ``CheckQubitSpectroscopy`` and ``CheckControlAmplitude`` (through
``cw/control_amplitude_batch.py``) with ``multiplex_qubits=True``, so replacing it with the upstream API, or deleting
it together with ``_multiplexed_cw_results``, changes only these modules and
those two batch paths.
"""

from __future__ import annotations

import logging
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np
from qubex.experiment.experiment_constants import (
    CALIBRATION_SHOTS,
    DEFAULT_INTERVAL,
    DEFAULT_RABI_FREQUENCY,
)
from qxpulse import FlatTop, Gaussian, PulseSchedule

from qdash.workflow.calibtasks.qubex._multiplexed_cw_results import (
    normalized_phases,
    resonance_result,
    scan_result,
    spectroscopy_result,
)
from qdash.workflow.calibtasks.qubex._multiplexed_sweep import (
    DEFAULT_MAX_READOUT_SPAN_GHZ,
    DEFAULT_QUBIT_FREQUENCY_SCAN_GAUSSIAN_DURATION,
    DEFAULT_QUBIT_FREQUENCY_SCAN_GAUSSIAN_SIGMA,
    DEFAULT_QUBIT_FREQUENCY_SCAN_INTERVAL,
    DEFAULT_QUBIT_FREQUENCY_SCAN_READOUT_DURATION,
    DEFAULT_QUBIT_FREQUENCY_SCAN_READOUT_RAMPTIME,
    DEFAULT_QUBIT_FREQUENCY_SCAN_SHOTS,
    DEFAULT_QUBIT_FREQUENCY_SCAN_SUBRANGE_WIDTH_GHZ,
    centered_readout_group,
    group_qubits_by_readout_band,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Hashable, Mapping, Sequence
    from contextlib import AbstractContextManager

    from qubex.experiment.models.result import Result

    DriveContext = Callable[[Sequence[str]], AbstractContextManager[Any]]

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _ScanTarget:
    """One qubit's planned drive sweep and readout within a readout group."""

    label: str
    plan: tuple[Any, ...]
    frequencies: np.ndarray
    segment_index: tuple[int, ...]
    readout_frequency: float
    readout_amplitude: float

    @property
    def resonator(self) -> str:
        return f"R{self.label}"


@dataclass(frozen=True)
class _ScanSettings:
    """Acquisition settings shared by every step of a multiplexed scan."""

    simultaneous_drive: bool
    shots: int
    interval: float


def _validated_labels(targets: Sequence[str], **inputs: Mapping[str, Any]) -> list[str]:
    labels = list(targets)
    if not labels:
        raise ValueError("a multiplexed qubit scan needs at least one target")
    if len(set(labels)) != len(labels):
        raise ValueError(f"targets must be distinct, got {labels}")
    for name, values in inputs.items():
        missing = [label for label in labels if label not in values]
        if missing:
            raise ValueError(f"{name} has no value for {missing}")
    return labels


def _drive_frequencies(exp: Any, label: str, frequency_range: Any) -> np.ndarray:
    """The drive sweep of ``label``; ``None`` uses the control box default, as Qubex does."""
    if frequency_range is None:
        box = exp.ctx.experiment_system.get_control_box_for_qubit(label)
        start, stop, step = box.traits.default_control_frequency_range
        return np.arange(start, stop, step)
    return np.asarray(frequency_range, dtype=float).ravel()


def _plan_target(
    exp: Any,
    label: str,
    frequency_range: Any,
    *,
    subrange_width: float | None,
    readout_frequency: float,
    readout_amplitude: float,
) -> _ScanTarget:
    plan = tuple(
        exp.ctx.system_manager.plan_frequency_sweep(
            label,
            _drive_frequencies(exp, label, frequency_range),
            subrange_width=(
                DEFAULT_QUBIT_FREQUENCY_SCAN_SUBRANGE_WIDTH_GHZ
                if subrange_width is None
                else subrange_width
            ),
        )
    )
    segment_index = tuple(index for index, segment in enumerate(plan) for _ in segment.values)
    return _ScanTarget(
        label=label,
        plan=plan,
        frequencies=np.concatenate([np.asarray(segment.values, dtype=float) for segment in plan]),
        segment_index=segment_index,
        readout_frequency=float(readout_frequency),
        readout_amplitude=float(readout_amplitude),
    )


def _configured_ports(configuration: Any) -> set[Hashable]:
    """The ``(box, port)`` keys a planned sweep configuration sets, when it exposes them.

    QuEL-1 settings map each box name to ``{"ports": {port_number: ...}}``;
    QuEL-3 settings list instruments with a ``port_id``. Anything else reports
    no ports, so it never forces a sequential scan.
    """
    settings = getattr(configuration, "settings", None)
    ports: set[Hashable] = set()
    if isinstance(settings, dict):
        for box, box_settings in settings.items():
            box_ports = box_settings.get("ports") if isinstance(box_settings, dict) else None
            if isinstance(box_ports, dict):
                ports.update((box, port) for port in box_ports)
        return ports
    for instrument in getattr(settings, "instruments", None) or ():
        port_id = getattr(instrument, "port_id", None)
        if port_id is not None:
            ports.add(("", port_id))
    return ports


def _scan_units(targets: Sequence[_ScanTarget]) -> list[list[_ScanTarget]]:
    """Split a readout group into scans: together, or one by one when control ports overlap."""
    ports = [
        set().union(*(_configured_ports(segment.configuration) for segment in target.plan))
        for target in targets
    ]
    for index, first in enumerate(ports):
        for second in ports[index + 1 :]:
            if first & second:
                logger.warning(
                    "Qubits %s share a control port; scanning them one at a time",
                    [target.label for target in targets],
                )
                return [[target] for target in targets]
    return [list(targets)]


def _schedule(
    active: Sequence[_ScanTarget], amplitudes: Mapping[str, float], *, simultaneous_drive: bool
) -> PulseSchedule:
    with PulseSchedule(
        [*(target.label for target in active), *(target.resonator for target in active)]
    ) as schedule:
        for target in active:
            schedule.add(
                target.label,
                Gaussian(
                    duration=DEFAULT_QUBIT_FREQUENCY_SCAN_GAUSSIAN_DURATION,
                    amplitude=amplitudes[target.label],
                    sigma=DEFAULT_QUBIT_FREQUENCY_SCAN_GAUSSIAN_SIGMA,
                ),
            )
        if not simultaneous_drive:
            schedule.barrier()
        for target in active:
            schedule.add(
                target.resonator,
                FlatTop(
                    duration=DEFAULT_QUBIT_FREQUENCY_SCAN_READOUT_DURATION,
                    amplitude=target.readout_amplitude,
                    tau=DEFAULT_QUBIT_FREQUENCY_SCAN_READOUT_RAMPTIME,
                ),
            )
    return schedule


def _scan(
    exp: Any,
    unit: Sequence[_ScanTarget],
    amplitudes: Mapping[str, float],
    settings: _ScanSettings,
) -> dict[str, np.ndarray]:
    """Step every qubit of ``unit`` through its drive sweep at once; one execute per step.

    A qubit with a shorter sweep drops out after its last point. Carrier segments
    are reapplied only when the active qubits' segments change.
    """
    ctx = exp.ctx
    system_manager = ctx.system_manager
    signals: dict[str, list[complex]] = {target.label: [] for target in unit}
    steps = max(target.frequencies.size for target in unit)
    with ExitStack() as carriers:
        applied: tuple[tuple[str, int], ...] | None = None
        for step in range(steps):
            active = [target for target in unit if step < target.frequencies.size]
            segments = tuple((target.label, target.segment_index[step]) for target in active)
            if segments != applied:
                carriers.close()
                for target in active:
                    segment = target.plan[target.segment_index[step]]
                    carriers.enter_context(
                        system_manager.modified_sweep_configuration(segment.configuration)
                    )
                applied = segments
            schedule = _schedule(active, amplitudes, simultaneous_drive=settings.simultaneous_drive)
            frequencies = {target.label: float(target.frequencies[step]) for target in active}
            frequencies.update({target.resonator: target.readout_frequency for target in active})
            with ctx.modified_frequencies(frequencies):
                result = ctx.measurement.execute(
                    schedule=schedule,
                    shot_averaging=True,
                    readout_duration=exp.pulse.readout_duration,
                    readout_pre_margin=exp.pulse.readout_pre_margin,
                    readout_post_margin=exp.pulse.readout_post_margin,
                    n_shots=settings.shots,
                    shot_interval=settings.interval,
                )
            for target in active:
                signals[target.label].append(result.data[target.label][-1].kerneled)
    return {label: np.array(values) for label, values in signals.items()}


def _for_each_scan_unit(
    exp: Any,
    labels: Sequence[str],
    *,
    frequency_ranges: Mapping[str, Any],
    readout_frequencies: Mapping[str, float],
    readout_amplitudes: Mapping[str, float],
    subrange_width: float | None,
    mux_slots: Mapping[str, int] | None,
    max_readout_span_ghz: float,
    allow_adjacent: bool,
    drive_context: DriveContext | None,
    measure: Callable[[list[_ScanTarget]], None],
) -> list[list[str]]:
    """Call ``measure`` for each scan unit with its readout group's carriers centered.

    Returns the readout groups in measurement order.
    """
    groups = group_qubits_by_readout_band(
        {label: readout_frequencies[label] for label in labels},
        mux_slots=None if mux_slots is None else {label: mux_slots[label] for label in labels},
        max_span_ghz=max_readout_span_ghz,
        allow_adjacent=allow_adjacent,
    )
    for group in groups:
        group_readouts = [float(readout_frequencies[label]) for label in group]
        center = (min(group_readouts) + max(group_readouts)) / 2
        with centered_readout_group(exp, [f"R{label}" for label in group], center):
            targets = [
                _plan_target(
                    exp,
                    label,
                    frequency_ranges.get(label),
                    subrange_width=subrange_width,
                    readout_frequency=readout_frequencies[label],
                    readout_amplitude=readout_amplitudes[label],
                )
                for label in group
            ]
            for unit in _scan_units(targets):
                unit_labels = [target.label for target in unit]
                with drive_context(unit_labels) if drive_context else nullcontext():
                    measure(unit)
    return groups


def multiplexed_scan_qubit_frequencies(
    exp: Any,
    targets: Sequence[str],
    *,
    frequency_ranges: Mapping[str, Any],
    control_amplitudes: Mapping[str, float],
    readout_amplitudes: Mapping[str, float],
    readout_frequencies: Mapping[str, float],
    subrange_width: float | None = None,
    peak_height: float | None = None,
    peak_distance: int | None = None,
    simultaneous_drive: bool = True,
    shots: int = DEFAULT_QUBIT_FREQUENCY_SCAN_SHOTS,
    interval: float = DEFAULT_QUBIT_FREQUENCY_SCAN_INTERVAL,
    max_readout_span_ghz: float = DEFAULT_MAX_READOUT_SPAN_GHZ,
    allow_adjacent: bool = False,
    mux_slots: Mapping[str, int] | None = None,
    plot: bool = False,
    save_image: bool = False,
    drive_context: DriveContext | None = None,
) -> dict[str, Result]:
    """Qubex ``scan_qubit_frequencies`` for the qubits of one MUX, a readout group at a time.

    Shim: replaces a native multi-target ``scan_qubit_frequencies`` until one
    exists in Qubex.

    Args:
        exp: Qubex experiment.
        targets: Qubit labels of one MUX.
        frequency_ranges: Drive frequencies in GHz of each target; a ``None``
            value uses the control box's default band, as Qubex does.
        control_amplitudes: Drive amplitude of each target.
        readout_amplitudes: Readout amplitude of each target.
        readout_frequencies: Readout frequency in GHz of each target.
        subrange_width: Largest drive span in GHz per carrier segment; ``None``
            uses the Qubex frequency-scan default.
        peak_height: Smallest phase peak reported in ``peaks``; ``None`` uses
            three standard deviations of the phases, as Qubex does.
        peak_distance: Smallest index distance between peaks; ``None`` uses the
            Qubex default.
        simultaneous_drive: Whether control and readout pulses start together.
        shots: Shots per point.
        interval: Interval between shots in ns.
        max_readout_span_ghz: Widest readout band read out at once.
        allow_adjacent: Whether qubits outside the diagonal MUX partition may pair.
        mux_slots: Local MUX slot (0-3) of each target.
        plot: Whether to show each qubit's scan figure.
        save_image: Whether to save each qubit's scan figure.
        drive_context: Optional context entered around each set of qubits scanned
            together, given their labels (for example a backend port workaround).

    Returns:
        For each target, a ``Result`` with Qubex's ``peaks``,
        ``frequency_guess``, ``frequency_range``, ``subranges``,
        ``readout_amplitude``, ``signals``, ``amplitudes``, ``phases`` and ``fig``
        payload and the amplitude/phase scan figure with its peaks marked.

    Raises:
        ValueError: If ``targets`` is empty or repeats a label, or a target lacks
            an input.
    """
    labels = _validated_labels(
        targets,
        frequency_ranges=frequency_ranges,
        control_amplitudes=control_amplitudes,
        readout_amplitudes=readout_amplitudes,
        readout_frequencies=readout_frequencies,
    )
    settings = _ScanSettings(bool(simultaneous_drive), int(shots), float(interval))
    results: dict[str, Result] = {}

    def measure(unit: list[_ScanTarget]) -> None:
        signals = _scan(exp, unit, control_amplitudes, settings)
        for target in unit:
            results[target.label] = scan_result(
                target.label,
                target.frequencies,
                [np.asarray(segment.values) for segment in target.plan],
                signals[target.label],
                control_amplitude=float(control_amplitudes[target.label]),
                readout_amplitude=target.readout_amplitude,
                peak_height=peak_height,
                peak_distance=peak_distance,
                plot=plot,
                save_image=save_image,
            )

    _for_each_scan_unit(
        exp,
        labels,
        frequency_ranges=frequency_ranges,
        readout_frequencies=readout_frequencies,
        readout_amplitudes=readout_amplitudes,
        subrange_width=subrange_width,
        mux_slots=mux_slots,
        max_readout_span_ghz=max_readout_span_ghz,
        allow_adjacent=allow_adjacent,
        drive_context=drive_context,
        measure=measure,
    )
    return {label: results[label] for label in labels}


def multiplexed_multi_qubit_spectroscopy(
    exp: Any,
    targets: Sequence[str],
    *,
    power_range: Any,
    frequency_ranges: Mapping[str, Any],
    readout_amplitudes: Mapping[str, float],
    readout_frequencies: Mapping[str, float],
    subrange_width: float | None = None,
    simultaneous_drive: bool = True,
    shots: int = DEFAULT_QUBIT_FREQUENCY_SCAN_SHOTS,
    interval: float = DEFAULT_QUBIT_FREQUENCY_SCAN_INTERVAL,
    max_readout_span_ghz: float = DEFAULT_MAX_READOUT_SPAN_GHZ,
    allow_adjacent: bool = False,
    mux_slots: Mapping[str, int] | None = None,
    plot: bool = False,
    save_image: bool = False,
    drive_context: DriveContext | None = None,
) -> dict[str, Result]:
    """Qubex ``qubit_spectroscopy`` for the qubits of one MUX, a readout group at a time.

    The readout carriers of each group stay centered over the whole power
    sweep. At each power, the drive amplitude is ``sqrt(10 ** (power / 10))``
    for every qubit, as in Qubex.

    Shim: replaces a native multi-target ``qubit_spectroscopy`` until one exists
    in Qubex. Arguments are those of ``multiplexed_scan_qubit_frequencies``
    plus ``power_range`` (drive powers in dB).

    Returns:
        For each target, the ``Result`` of Qubex ``qubit_spectroscopy``: the
        ``frequency_range``, ``power_range``, ``data`` (normalized phases with
        shape ``(n_powers, n_freqs)``) and ``fig`` payload, and the heatmap figure.

    Raises:
        ValueError: If ``power_range`` is empty, ``targets`` is empty or repeats
            a label, or a target lacks an input.
    """
    labels = _validated_labels(
        targets,
        frequency_ranges=frequency_ranges,
        readout_amplitudes=readout_amplitudes,
        readout_frequencies=readout_frequencies,
    )
    powers = np.array(power_range)
    if powers.size == 0:
        raise ValueError("power_range must not be empty.")
    settings = _ScanSettings(bool(simultaneous_drive), int(shots), float(interval))
    rows: dict[str, list[np.ndarray]] = {label: [] for label in labels}
    sweeps: dict[str, _ScanTarget] = {}

    def measure(unit: list[_ScanTarget]) -> None:
        sweeps.update({target.label: target for target in unit})
        for power in powers:
            amplitude = float(np.sqrt(10.0 ** (float(power) / 10.0)))
            signals = _scan(exp, unit, {target.label: amplitude for target in unit}, settings)
            for target in unit:
                rows[target.label].append(normalized_phases(signals[target.label]))

    _for_each_scan_unit(
        exp,
        labels,
        frequency_ranges=frequency_ranges,
        readout_frequencies=readout_frequencies,
        readout_amplitudes=readout_amplitudes,
        subrange_width=subrange_width,
        mux_slots=mux_slots,
        max_readout_span_ghz=max_readout_span_ghz,
        allow_adjacent=allow_adjacent,
        drive_context=drive_context,
        measure=measure,
    )
    return {
        label: spectroscopy_result(
            label,
            sweeps[label].frequencies,
            powers,
            rows[label],
            readout_amplitude=sweeps[label].readout_amplitude,
            plot=plot,
            save_image=save_image,
        )
        for label in labels
    }


def multiplexed_measure_qubit_resonance(
    exp: Any,
    targets: Sequence[str],
    *,
    frequency_ranges: Mapping[str, Any],
    control_amplitudes: Mapping[str, float],
    readout_amplitudes: Mapping[str, float],
    readout_frequencies: Mapping[str, float],
    target_rabi_rate: float = DEFAULT_RABI_FREQUENCY,
    simultaneous_drive: bool = True,
    shots: int = CALIBRATION_SHOTS,
    interval: float = DEFAULT_INTERVAL,
    max_readout_span_ghz: float = DEFAULT_MAX_READOUT_SPAN_GHZ,
    allow_adjacent: bool = False,
    mux_slots: Mapping[str, int] | None = None,
    plot: bool = False,
    save_image: bool = False,
    drive_context: DriveContext | None = None,
) -> dict[str, Result]:
    """Qubex ``measure_qubit_resonance`` for the qubits of one MUX, a readout group at a time.

    Scans every target with ``multiplexed_scan_qubit_frequencies``, then fits each
    qubit's unwrapped phase to a square-root Lorentzian and rescales its drive
    amplitude to ``target_rabi_rate``, exactly as Qubex does.

    Shim: replaces a native multi-target ``measure_qubit_resonance`` until one
    exists in Qubex. Arguments are those of ``multiplexed_scan_qubit_frequencies``
    plus ``target_rabi_rate`` in GHz.

    Returns:
        For each target, the ``Result`` of Qubex ``measure_qubit_resonance``:
        ``frequency_range``, unwrapped ``phases``, ``rabi_rate``,
        ``estimated_amplitude``, ``fig`` and the fit result's keys.
    """
    scans = multiplexed_scan_qubit_frequencies(
        exp,
        targets,
        frequency_ranges=frequency_ranges,
        control_amplitudes=control_amplitudes,
        readout_amplitudes=readout_amplitudes,
        readout_frequencies=readout_frequencies,
        simultaneous_drive=simultaneous_drive,
        shots=shots,
        interval=interval,
        max_readout_span_ghz=max_readout_span_ghz,
        allow_adjacent=allow_adjacent,
        mux_slots=mux_slots,
        drive_context=drive_context,
    )
    return {
        label: resonance_result(
            label,
            np.asarray(scan.data["frequency_range"], dtype=float),
            np.unwrap(np.asarray(scan.data["phases"], dtype=float)),
            control_amplitude=float(control_amplitudes[label]),
            readout_amplitude=float(readout_amplitudes[label]),
            target_rabi_rate=float(target_rabi_rate),
            plot=plot,
            save_image=save_image,
        )
        for label, scan in scans.items()
    }
