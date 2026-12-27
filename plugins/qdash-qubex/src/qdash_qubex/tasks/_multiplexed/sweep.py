"""Multiplexed readout sweeps built on low-level Qubex APIs (temporary QDash-side shim).

Qubex has no public API that drives one qubit while reading out several
resonators in one shot, or that centers a readout band on a group of
resonators. This module bridges that gap with lower-level Qubex APIs:

- ``exp.ctx.system_manager.plan_frequency_sweep`` and
  ``exp.ctx.system_manager.modified_sweep_configuration`` to place the readout
  and control carriers (LO/CNCO/FNCO) and restore them on exit,
- ``exp.ctx.modified_frequencies`` to set the logical target frequencies,
- ``exp.ctx.measurement.execute`` with a hand-built ``qxpulse.PulseSchedule``.

The measurement mirrors ``CharacterizationService.scan_qubit_frequencies`` and
``qubit_spectroscopy`` in Qubex (``qubex/experiment/services/characterization_service.py``),
with the readout side widened from one resonator to a readout-band group.

The sibling shim module ``chevron`` builds
``multiplexed_adaptive_chevron`` on the grouping and centering helpers here: it
measures the adaptive chevron of ``qubex.contrib.experiment.chevron_matched_transform``
for the qubits of one readout-band group at once. The sibling shim module
``cw`` (with ``cw_results``) builds
``multiplexed_scan_qubit_frequencies``, ``multiplexed_multi_qubit_spectroscopy``
and ``multiplexed_measure_qubit_resonance`` on the same helpers: it scans the
qubits of one readout-band group at once.

Temporary bridge: these helpers are intended to be upstreamed into Qubex as
native multi-readout / multi-qubit sweep APIs (for the chevron, a multi-target
``estimate_qubit_frequency_from_chevron_adaptive``; for the CW scans,
multi-target ``scan_qubit_frequencies``, ``qubit_spectroscopy`` and
``measure_qubit_resonance``). Callers import them only from these modules, so
detaching the shim, or replacing it with the upstream API, is a change to these
modules and their call sites (``CheckResonatorQubitMapping`` with
``multiplex_readout=True``, ``CheckAdaptiveChevron``, ``CheckQubitSpectroscopy``
and ``CheckControlAmplitude`` with ``multiplex_qubits=True``, and the
``bringupv2`` template).

The grouping helpers are chip independent: they look only at frequencies,
readout amplitudes and, for qubits, MUX slots, never at a chip's resonator
frequency order.
"""

from __future__ import annotations

import math
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar

import numpy as np
from qxpulse import FlatTop, Gaussian, PulseSchedule

from qdash_qubex.tasks._runtime.quel3_workarounds import (
    guard_quel3_execution,
    managed_modified_frequencies,
    managed_sweep_configuration,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Mapping, Sequence

T = TypeVar("T")

DEFAULT_MAX_READOUT_SPAN_GHZ = 0.375
"""Widest readout group one centered carrier can serve, in GHz.

QuEL-1 keeps every tone within ``AWG_SAFE_MAX_HZ`` = 200 MHz of the mixed
carrier, and the carrier is quantized to ``NCO_STEP_HZ`` = 23.4375 MHz, so a
centered group may land up to ``NCO_STEP_HZ / 2`` (about 11.7 MHz) off center.
``2 * (200 - 11.7)`` MHz is about 376.6 MHz, rounded down to 0.375 GHz.
This is the safe default for any backend.
"""

QUEL3_MAX_READOUT_SPAN_GHZ = 0.95
"""Widest readout group on QuEL-3, in GHz: its 1.0 GHz readout bandwidth less 50 MHz margin.

With the QuEL-1 limit, a QuEL-3 MUX whose resonators span about 410 MHz splits
into two readout groups and doubles the multiplexed measurement time.
"""

DEFAULT_MAX_READOUT_AMPLITUDE_SUM = 0.99
"""Largest summed readout amplitude (a.u.) of the tones played together on one port.

Simultaneous tones on a MUX's readout port add up, and in the worst case all of
them peak in phase, so the instantaneous ``|IQ|`` reaches the sum of their
amplitudes. The DAC full scale is 1.0, and QuEL-3 rejects a waveform above it
with ``INVALID_ARGUMENT``. Capping the sum at 0.99 keeps the worst case below
full scale with a small margin.
"""


def default_max_readout_span_ghz(exp: Any) -> float:
    """Return the default readout group span in GHz for ``exp``'s backend.

    QuEL-3 (``system_manager.backend_kind == "quel3"``) gets
    ``QUEL3_MAX_READOUT_SPAN_GHZ``; every other backend, or an experiment that
    does not report its backend, gets ``DEFAULT_MAX_READOUT_SPAN_GHZ``.
    """
    backend_kind = getattr(getattr(exp, "system_manager", None), "backend_kind", None)
    return QUEL3_MAX_READOUT_SPAN_GHZ if backend_kind == "quel3" else DEFAULT_MAX_READOUT_SPAN_GHZ


def max_readout_span_ghz(span: Any, exp: Any) -> float:
    """Return the explicit ``max_readout_span_ghz`` run value, or the backend default if blank."""
    return default_max_readout_span_ghz(exp) if span is None else float(span)


def record_default_max_readout_span(
    run_parameters: Mapping[str, Any], *, multiplexed: bool, get_exp: Callable[[], Any]
) -> None:
    """Record the backend's default span on a blank ``max_readout_span_ghz`` when multiplexing.

    The recorded value keeps the effective span in the execution history; a replay
    then measures with the same span even when it runs on another backend.
    ``get_exp`` is called only when a value is recorded.
    """
    parameter = run_parameters.get("max_readout_span_ghz")
    if parameter is None or parameter.value is not None or not multiplexed:
        return
    parameter.value = default_max_readout_span_ghz(get_exp())


# Mirrors of the Qubex scan_qubit_frequencies constants
# (qubex/experiment/services/characterization_service.py). Keep them in step
# with Qubex until this shim is upstreamed.
DEFAULT_QUBIT_FREQUENCY_SCAN_SUBRANGE_WIDTH_GHZ = 0.3
DEFAULT_QUBIT_FREQUENCY_SCAN_INTERVAL = 1024.0
DEFAULT_QUBIT_FREQUENCY_SCAN_GAUSSIAN_DURATION = 1024
DEFAULT_QUBIT_FREQUENCY_SCAN_GAUSSIAN_SIGMA = 128
DEFAULT_QUBIT_FREQUENCY_SCAN_READOUT_DURATION = 1024
DEFAULT_QUBIT_FREQUENCY_SCAN_READOUT_RAMPTIME = 128
DEFAULT_QUBIT_FREQUENCY_SCAN_SHOTS = 1024
"""Qubex ``DEFAULT_SHOTS`` (``qubex.experiment.experiment_constants``)."""

MUX_SLOT_COUNT = 4


@dataclass(frozen=True)
class MultiplexedReadout:
    """One resonator read out in a multiplexed qubit spectroscopy.

    Attributes:
        resonator_label: Readout target that carries the tone, such as ``"RQ01"``.
            Every readout in one measurement needs a distinct label, because the
            label selects the capture channel.
        readout_qubit_label: Qubit label under which Qubex reports the capture
            of ``resonator_label``, such as ``"Q01"``.
        frequency: Readout frequency in GHz.
        readout_amplitude: Readout amplitude in a.u.
    """

    resonator_label: str
    readout_qubit_label: str
    frequency: float
    readout_amplitude: float


def _validated_span(max_span_ghz: float) -> float:
    span = float(max_span_ghz)
    if not math.isfinite(span) or span <= 0.0:
        raise ValueError(f"max_span_ghz must be finite and positive, got {max_span_ghz}")
    return span


def _validated_frequency(value: float, name: str) -> float:
    frequency = float(value)
    if not math.isfinite(frequency):
        raise ValueError(f"{name} must be finite, got {value}")
    return frequency


def _validated_amplitude_cap(max_amplitude_sum: float | None) -> float | None:
    if max_amplitude_sum is None:
        return None
    cap = float(max_amplitude_sum)
    if not math.isfinite(cap) or cap <= 0.0:
        raise ValueError(f"max_amplitude_sum must be finite and positive, got {max_amplitude_sum}")
    return cap


def _validated_amplitude(value: float, name: str) -> float:
    amplitude = float(value)
    if not math.isfinite(amplitude) or amplitude < 0.0:
        raise ValueError(f"{name} must be finite and non-negative, got {value}")
    return amplitude


def group_resonators_by_readout_band(
    items: Iterable[T],
    *,
    frequency_of: Callable[[T], float],
    max_span_ghz: float = DEFAULT_MAX_READOUT_SPAN_GHZ,
    max_group_size: int | None = None,
    amplitude_of: Callable[[T], float] | None = None,
    max_amplitude_sum: float | None = DEFAULT_MAX_READOUT_AMPLITUDE_SUM,
) -> list[list[T]]:
    """Pack items into groups whose readout frequencies span at most ``max_span_ghz``.

    Items are sorted by frequency (stable for ties) and packed greedily from
    the lowest frequency, which gives the minimum number of groups for a span
    limit and an optional size cap. Only the frequencies matter, so the result
    does not depend on the chip's resonator order: a 4-resonator MUX spanning
    526 MHz splits into two groups, one spanning 326 MHz stays a single group.

    With ``amplitude_of``, a group is also closed before its summed readout
    amplitude would exceed ``max_amplitude_sum``. Groups stay contiguous in
    frequency, and amplitudes are never scaled down. An item whose own amplitude
    exceeds the cap is read out alone.

    Args:
        items: Objects to group, such as resonator candidates.
        frequency_of: Returns an item's readout frequency in GHz.
        max_span_ghz: Largest ``max(f) - min(f)`` allowed within a group.
        max_group_size: Largest number of items per group, such as the number of
            distinct capture channels; ``None`` leaves the size unlimited.
        amplitude_of: Returns an item's readout amplitude in a.u.; ``None``
            groups without an amplitude cap.
        max_amplitude_sum: Largest summed readout amplitude of a group of two or
            more items; ``None`` disables the cap.

    Returns:
        Groups in ascending frequency, each sorted by frequency.

    Raises:
        ValueError: If ``max_span_ghz`` is not finite and positive,
            ``max_group_size`` is below 1, a frequency is not finite,
            ``max_amplitude_sum`` is not finite and positive, or an amplitude is
            not finite and non-negative.
    """
    span = _validated_span(max_span_ghz)
    amplitude_cap = _validated_amplitude_cap(max_amplitude_sum)
    if max_group_size is not None and max_group_size < 1:
        raise ValueError(f"max_group_size must be at least 1, got {max_group_size}")
    keyed = [
        (
            _validated_frequency(frequency_of(item), "readout frequency"),
            0.0
            if amplitude_of is None
            else _validated_amplitude(amplitude_of(item), "readout amplitude"),
            item,
        )
        for item in items
    ]
    keyed.sort(key=lambda entry: entry[0])

    groups: list[list[T]] = []
    group_start = math.nan
    group_amplitude = 0.0
    for frequency, amplitude, item in keyed:
        if (
            not groups
            or (max_group_size is not None and len(groups[-1]) >= max_group_size)
            or frequency - group_start > span
            or (amplitude_cap is not None and group_amplitude + amplitude > amplitude_cap)
        ):
            groups.append([item])
            group_start = frequency
            group_amplitude = amplitude
        else:
            groups[-1].append(item)
            group_amplitude += amplitude
    return groups


def group_qubits_by_readout_band(
    readout_frequencies: Mapping[str, float],
    *,
    mux_slots: Mapping[str, int] | None = None,
    max_span_ghz: float = DEFAULT_MAX_READOUT_SPAN_GHZ,
    allow_adjacent: bool = False,
    readout_amplitudes: Mapping[str, float] | None = None,
    max_amplitude_sum: float | None = DEFAULT_MAX_READOUT_AMPLITUDE_SUM,
) -> list[list[str]]:
    """Group the qubits of one MUX into pairs that can be read out together.

    Foundation for multiplexing two-qubit-at-a-time tasks (such as
    CheckAdaptiveChevron, CheckControlAmplitude or CheckQubitSpectroscopy).
    The non-adjacent diagonal partition ``{0, 3} | {1, 2}`` of the MUX slots is
    tried first, because diagonal qubits of a 2x2 MUX are not coupled. A
    diagonal pair whose readout frequencies span more than ``max_span_ghz``, or
    whose summed ``readout_amplitudes`` exceed ``max_amplitude_sum``, is split
    into single qubits; amplitudes are never scaled down. With ``allow_adjacent=True``, frequency-sorted
    pairs regardless of slot are also tried when the diagonal partition does not
    fit, and used when they need fewer groups.

    Args:
        readout_frequencies: Readout frequency in GHz of each qubit label.
        mux_slots: Local MUX slot (0-3) of each qubit label. ``None`` assigns
            slots in the order of ``readout_frequencies``.
        max_span_ghz: Largest readout frequency span within a group.
        allow_adjacent: Whether qubits outside the diagonal partition may pair.
        readout_amplitudes: Readout amplitude in a.u. of each qubit label;
            ``None`` pairs without an amplitude cap.
        max_amplitude_sum: Largest summed readout amplitude of a pair; ``None``
            disables the cap. A single qubit is allowed at any amplitude.

    Returns:
        Groups of one or two qubit labels covering every qubit once.

    Raises:
        ValueError: If ``max_span_ghz``, ``max_amplitude_sum``, a frequency or an
            amplitude is invalid, a label has no amplitude in
            ``readout_amplitudes``, or the slots are missing, duplicated or
            outside 0-3.
    """
    span = _validated_span(max_span_ghz)
    amplitude_cap = _validated_amplitude_cap(max_amplitude_sum)
    frequencies = {
        label: _validated_frequency(value, f"readout frequency of {label}")
        for label, value in readout_frequencies.items()
    }
    amplitudes: dict[str, float] | None = None
    if readout_amplitudes is not None:
        missing = sorted(set(frequencies) - set(readout_amplitudes))
        if missing:
            raise ValueError(f"readout_amplitudes has no amplitude for {missing}")
        amplitudes = {
            label: _validated_amplitude(readout_amplitudes[label], f"readout amplitude of {label}")
            for label in frequencies
        }
    if mux_slots is None:
        slots = {label: index for index, label in enumerate(frequencies)}
    else:
        missing = sorted(set(frequencies) - set(mux_slots))
        if missing:
            raise ValueError(f"mux_slots has no slot for {missing}")
        slots = {label: int(mux_slots[label]) for label in frequencies}
    if any(not 0 <= slot < MUX_SLOT_COUNT for slot in slots.values()):
        raise ValueError(f"MUX slots must be in 0-{MUX_SLOT_COUNT - 1}, got {slots}")
    if len(set(slots.values())) != len(slots):
        raise ValueError(f"MUX slots must be distinct, got {slots}")

    def pair_fits(first: str, second: str) -> bool:
        if abs(frequencies[first] - frequencies[second]) > span:
            return False
        if amplitudes is None or amplitude_cap is None:
            return True
        return amplitudes[first] + amplitudes[second] <= amplitude_cap

    by_slot = {slot: label for label, slot in slots.items()}
    diagonal: list[list[str]] = []
    diagonal_fits = True
    for first, second in ((0, MUX_SLOT_COUNT - 1), (1, MUX_SLOT_COUNT - 2)):
        pair = [by_slot[slot] for slot in (first, second) if slot in by_slot]
        if len(pair) == 2 and not pair_fits(*pair):
            diagonal_fits = False
            diagonal.extend([[label] for label in pair])
        elif pair:
            diagonal.append(pair)
    if diagonal_fits or not allow_adjacent:
        return diagonal

    ordered = sorted(frequencies, key=lambda label: (frequencies[label], slots[label]))
    adjacent: list[list[str]] = []
    index = 0
    while index < len(ordered):
        pair = ordered[index : index + 2]
        if len(pair) == 2 and pair_fits(*pair):
            adjacent.append(pair)
            index += 2
        else:
            adjacent.append([ordered[index]])
            index += 1
    return adjacent if len(adjacent) < len(diagonal) else diagonal


def validated_mux_units(
    labels: Sequence[str], mux_units: Sequence[Sequence[str]]
) -> list[list[str]]:
    """``mux_units`` without empty MUXes, checked to cover ``labels`` exactly once."""
    flat = [label for unit in mux_units for label in unit]
    if len(set(flat)) != len(flat):
        raise ValueError(f"mux_units must not repeat a label, got {[list(u) for u in mux_units]}")
    missing = sorted(set(labels) - set(flat))
    extra = sorted(set(flat) - set(labels))
    if missing or extra:
        raise ValueError(
            f"mux_units must cover the targets exactly: missing {missing}, extra {extra}"
        )
    return [list(unit) for unit in mux_units if unit]


@contextmanager
def centered_readout_group(
    exp: Any,
    resonator_labels: Sequence[str],
    center_freq_ghz: float,
) -> Generator[None, None, None]:
    """Center the readout carriers of a resonator group and restore them on exit.

    For each resonator label, Qubex plans a one-point sweep at
    ``center_freq_ghz`` and applies it. That centers the shared ``READ_OUT``
    port (LO/CNCO, channel FNCO) and every participating ``READ_IN`` runit's
    FNCO on the group, so every tone within ``DEFAULT_MAX_READOUT_SPAN_GHZ`` of
    the group stays inside the AWG range. The settings are restored in reverse
    order on normal and exceptional exit.

    Shim: uses ``exp.ctx.system_manager.plan_frequency_sweep`` and
    ``modified_sweep_configuration`` until Qubex offers native group centering.

    Raises:
        ValueError: If ``center_freq_ghz`` is not finite or no label is given.
        RuntimeError: If Qubex cannot realize the center frequency in one segment.
    """
    center = _validated_frequency(center_freq_ghz, "center_freq_ghz")
    if not resonator_labels:
        raise ValueError("centered_readout_group needs at least one resonator label")
    system_manager = exp.ctx.system_manager
    with ExitStack() as stack:
        for resonator_label in resonator_labels:
            plan = system_manager.plan_frequency_sweep(resonator_label, [center])
            if len(plan) != 1:
                raise RuntimeError(
                    f"Qubex planned {len(plan)} sweep segments to center {resonator_label} "
                    f"at {center:.6f} GHz, expected 1"
                )
            stack.enter_context(
                managed_sweep_configuration(
                    system_manager,
                    plan[0].configuration,
                    context=f"centering {resonator_label}",
                )
            )
        yield


def _normalized_phases(signals: np.ndarray) -> np.ndarray:
    """Phase of IQ signals around their median, as Qubex ``scan_qubit_frequencies`` returns."""
    phases = np.angle(signals)
    phases -= np.median(phases) - np.pi
    phases %= 2 * np.pi
    phases -= np.pi
    return np.asarray(phases, dtype=float)


def multiplexed_qubit_spectroscopy(
    exp: Any,
    qubit_label: str,
    readouts: Sequence[MultiplexedReadout],
    *,
    power_range: Any,
    frequency_range: Any = None,
    n_shots: int | None = None,
    shot_interval: float | None = None,
    simultaneous_drive: bool = True,
    subrange_width: float | None = None,
) -> dict[str, dict[str, Any]]:
    """Drive one qubit while reading out every resonator of a readout-band group at once.

    Equivalent to calling Qubex ``qubit_spectroscopy(qubit_label, ...)`` once per
    readout, but each ``(power, drive frequency)`` point runs a single
    ``execute()`` that captures every resonator in ``readouts``. The readout
    carriers are centered at ``(min + max) / 2`` of the readout frequencies for
    the whole call, so the group must span at most ``DEFAULT_MAX_READOUT_SPAN_GHZ``
    (see ``group_resonators_by_readout_band``).

    Shim: mirrors ``CharacterizationService.scan_qubit_frequencies`` with
    ``PulseSchedule``, ``plan_frequency_sweep``, ``modified_sweep_configuration``,
    ``exp.ctx.modified_frequencies`` and ``exp.ctx.measurement.execute``, until a
    native multi-readout sweep is upstreamed into Qubex.

    Args:
        exp: Qubex experiment.
        qubit_label: Driven qubit.
        readouts: Resonators read out together; resonator labels must be distinct.
        power_range: Drive powers in dB; amplitude is ``sqrt(10 ** (power / 10))``.
        frequency_range: Drive frequencies in GHz; ``None`` uses the control box's
            default band, as Qubex does.
        n_shots: Shots per point; ``None`` uses the Qubex default.
        shot_interval: Interval between shots in ns; ``None`` uses the Qubex
            frequency-scan default.
        simultaneous_drive: Whether control and readout pulses start together.
            ``False`` starts readout after the control pulse ends.
        subrange_width: Largest drive span in GHz per carrier segment; ``None``
            uses the Qubex frequency-scan default.

    Returns:
        For each resonator label, the payload of Qubex ``qubit_spectroscopy``:
        ``frequency_range``, ``power_range`` and ``data``, the normalized phases
        with shape ``(n_powers, n_freqs)``.

    Raises:
        ValueError: If ``readouts`` or ``power_range`` is empty, or resonator labels
            repeat.
    """
    if not readouts:
        raise ValueError("multiplexed_qubit_spectroscopy needs at least one readout")
    resonator_labels = [readout.resonator_label for readout in readouts]
    if len(set(resonator_labels)) != len(resonator_labels):
        raise ValueError(f"readouts must use distinct resonator labels, got {resonator_labels}")
    powers = np.asarray(power_range, dtype=float).ravel()
    if powers.size == 0:
        raise ValueError("power_range must not be empty")

    ctx = exp.ctx
    if frequency_range is None:
        box = ctx.experiment_system.get_control_box_for_qubit(qubit_label)
        start, stop, step = box.traits.default_control_frequency_range
        drive_frequencies = np.arange(start, stop, step)
    else:
        drive_frequencies = np.asarray(frequency_range, dtype=float).ravel()
    plan = ctx.system_manager.plan_frequency_sweep(
        qubit_label,
        drive_frequencies,
        subrange_width=subrange_width or DEFAULT_QUBIT_FREQUENCY_SCAN_SUBRANGE_WIDTH_GHZ,
    )
    shots = DEFAULT_QUBIT_FREQUENCY_SCAN_SHOTS if n_shots is None else n_shots
    interval = DEFAULT_QUBIT_FREQUENCY_SCAN_INTERVAL if shot_interval is None else shot_interval
    readout_frequencies = [readout.frequency for readout in readouts]
    center = (min(readout_frequencies) + max(readout_frequencies)) / 2
    logical_readout_frequencies = {
        readout.resonator_label: readout.frequency for readout in readouts
    }

    # signals[resonator][power] collects one IQ point per drive frequency.
    signals: dict[str, list[list[complex]]] = {label: [] for label in resonator_labels}
    with centered_readout_group(exp, resonator_labels, center):
        for power in powers:
            control_amplitude = float(np.sqrt(10 ** (power / 10)))
            for rows in signals.values():
                rows.append([])
            for segment in plan:
                with managed_sweep_configuration(
                    ctx.system_manager, segment.configuration, context=f"scanning {qubit_label}"
                ):
                    for control_frequency in segment.values:
                        with PulseSchedule([qubit_label, *resonator_labels]) as schedule:
                            schedule.add(
                                qubit_label,
                                Gaussian(
                                    duration=DEFAULT_QUBIT_FREQUENCY_SCAN_GAUSSIAN_DURATION,
                                    amplitude=control_amplitude,
                                    sigma=DEFAULT_QUBIT_FREQUENCY_SCAN_GAUSSIAN_SIGMA,
                                ),
                            )
                            if not simultaneous_drive:
                                schedule.barrier()
                            for readout in readouts:
                                schedule.add(
                                    readout.resonator_label,
                                    FlatTop(
                                        duration=DEFAULT_QUBIT_FREQUENCY_SCAN_READOUT_DURATION,
                                        amplitude=readout.readout_amplitude,
                                        tau=DEFAULT_QUBIT_FREQUENCY_SCAN_READOUT_RAMPTIME,
                                    ),
                                )
                        with (
                            guard_quel3_execution(f"scanning {qubit_label}"),
                            managed_modified_frequencies(
                                ctx,
                                {
                                    qubit_label: float(control_frequency),
                                    **logical_readout_frequencies,
                                },
                                context=f"scanning {qubit_label}",
                            ),
                        ):
                            result = ctx.measurement.execute(
                                schedule=schedule,
                                shot_averaging=True,
                                readout_duration=ctx.readout_duration,
                                readout_pre_margin=ctx.readout_pre_margin,
                                readout_post_margin=ctx.readout_post_margin,
                                n_shots=shots,
                                shot_interval=interval,
                            )
                        for readout in readouts:
                            capture = result.data[readout.readout_qubit_label][-1]
                            signals[readout.resonator_label][-1].append(capture.kerneled)

    swept = np.concatenate([np.asarray(segment.values, dtype=float) for segment in plan])
    return {
        label: {
            "frequency_range": swept,
            "power_range": powers,
            "data": np.vstack([_normalized_phases(np.asarray(row)) for row in rows]),
        }
        for label, rows in signals.items()
    }
