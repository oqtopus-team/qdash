"""Resonator spectroscopy sweep with a residual electrical-delay offset removed per power.

Qubex ``resonator_spectroscopy`` measures the electrical delay once, scans the
readout frequencies at each power, and plots ``np.abs(phases_diff)``. When the
measured delay is slightly off, every ``phases_diff`` point carries the same
offset (``2 pi * delay error * frequency step``). The absolute value then folds
a resonance that dips through zero into an inverted dip or a double peak, which
misplaces the resonator. QDash runs the same sweep from Qubex's
``measure_electrical_delay`` and ``scan_resonator_frequencies`` and subtracts
each power row's median from the signed ``phases_diff`` before taking the
absolute value; a resonance covers a small part of the band, so the median is
the offset. The payload and figure match ``resonator_spectroscopy``'s.

``centered_multi_mux_resonator_spectroscopy`` runs the same sweep for the MUXes
of several targets at once: each frequency point is one measurement that reads
out every target's resonator, so on QuEL-3 the instruments of all swept readout
ports run in parallel. It mirrors Qubex ``scan_resonator_frequencies`` with
``plan_frequency_sweep``, ``modified_sweep_configuration``,
``modified_frequencies`` and ``measurement.measure`` (temporary QDash-side shim
until Qubex offers a native multi-MUX resonator sweep).
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import ExitStack
from typing import TYPE_CHECKING, Any

import numpy as np
import plotly.graph_objs as go

from qdash_qubex.tasks._runtime.quel3_workarounds import (
    guard_quel3_execution,
    managed_modified_frequencies,
    managed_sweep_configuration,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

# Mirrors of the Qubex resonator spectroscopy constants
# (qubex/experiment/services/characterization_service.py). Keep them in step
# with Qubex until the multi-MUX sweep is upstreamed.
DEFAULT_RESONATOR_SCAN_SUBRANGE_WIDTH_GHZ = 0.3
DEFAULT_RESONATOR_SCAN_READOUT_DURATION = 8192
DEFAULT_RESONATOR_SCAN_READOUT_RAMPTIME = 128
DEFAULT_RESONATOR_SCAN_READOUT_RAMP_TYPE = "Bump"


def centered_abs_phase_shift(phases_diff: Any) -> np.ndarray:
    """Return ``|phases_diff - median(phases_diff)|`` in rad, ignoring non-finite points.

    A row without finite points is returned as its absolute value.
    """
    signed = np.asarray(phases_diff, dtype=float)
    finite = signed[np.isfinite(signed)]
    offset = float(np.median(finite)) if finite.size else 0.0
    return np.abs(signed - offset)


def supports_centered_sweep(exp: Any) -> bool:
    """Whether ``exp``'s class provides the Qubex sweep primitives the centered sweep uses.

    The class is inspected rather than the instance so a ``MagicMock`` experiment,
    which answers every attribute, keeps the plain ``resonator_spectroscopy`` call.
    """
    cls = type(exp)
    return callable(getattr(cls, "scan_resonator_frequencies", None)) and callable(
        getattr(cls, "measure_electrical_delay", None)
    )


def supports_multi_mux_sweep(exp: Any) -> bool:
    """Whether ``exp`` provides the Qubex primitives the multi-MUX sweep uses.

    Besides the centered-sweep primitives, the sweep plans and applies readout
    carriers through ``exp.ctx.system_manager`` and measures through
    ``exp.ctx.measurement``. The class is inspected first, so a ``MagicMock``
    experiment keeps the single-target path.
    """
    if not supports_centered_sweep(exp):
        return False
    ctx = getattr(exp, "ctx", None)
    system_manager = getattr(ctx, "system_manager", None)
    measurement = getattr(ctx, "measurement", None)
    return (
        callable(getattr(system_manager, "plan_frequency_sweep", None))
        and callable(getattr(system_manager, "modified_sweep_configuration", None))
        and callable(getattr(ctx, "modified_frequencies", None))
        and callable(getattr(measurement, "measure", None))
    )


# The whole acquisition, electrical delay included, is guarded: a QuEL-3 trigger of
# unknown outcome anywhere leaves the hardware state unknown.
@guard_quel3_execution("a resonator sweep")
def centered_resonator_spectroscopy(
    exp: Any,
    target: str,
    *,
    frequency_range: Any,
    power_range: Any,
    n_shots: int | None,
    shot_interval: float | None,
    subrange_width: float | None = None,
) -> dict[str, Any]:
    """Run Qubex's resonator spectroscopy with each power row's phase offset removed.

    Args:
        exp: Qubex ``Experiment``.
        target: Qubit label whose MUX is swept.
        frequency_range: Readout frequencies in GHz; ``None`` uses the readout
            box's default band, as Qubex does.
        power_range: Readout powers in dB; amplitude is ``sqrt(10 ** (power / 10))``.
        n_shots: Shots per point; ``None`` uses the Qubex default.
        shot_interval: Interval between shots in ns; ``None`` uses the Qubex default.
        subrange_width: Largest readout span in GHz per segment; ``None`` uses the
            Qubex default.

    Returns:
        ``frequency_range``, ``power_range``, ``data`` (centered absolute phase
        shift in rad, shape ``(n_powers, n_freqs)``) and the heatmap ``fig``.
    """
    if frequency_range is None:
        box = exp.ctx.experiment_system.get_readout_box_for_qubit(target)
        frequency_range = np.arange(*box.traits.default_readout_frequency_range)
    frequencies = np.asarray(frequency_range, dtype=float)
    powers = np.asarray(power_range, dtype=float)
    electrical_delay = exp.measure_electrical_delay(
        target, n_shots=n_shots, shot_interval=shot_interval, plot=False, confirm=False
    )
    rows: list[np.ndarray] = []
    for power in _power_progress(powers):
        phases_diff = exp.scan_resonator_frequencies(
            target,
            frequency_range=frequencies,
            electrical_delay=electrical_delay,
            subrange_width=subrange_width,
            readout_amplitude=float(np.sqrt(10 ** (power / 10))),
            n_shots=n_shots,
            shot_interval=shot_interval,
            plot=False,
            save_image=False,
        )["phases_diff"]
        row = centered_abs_phase_shift(phases_diff)
        # phases_diff has one point fewer than the sweep; repeat the last, as Qubex does.
        rows.append(np.append(row, row[-1]))
    data = np.array(rows)
    return {
        "frequency_range": frequencies,
        "power_range": powers,
        "data": data,
        "fig": _heatmap(frequencies, powers, data, _mux_label(exp, target)),
    }


# The whole acquisition, electrical delay included, is guarded: a QuEL-3 trigger of
# unknown outcome anywhere leaves the hardware state unknown.
@guard_quel3_execution("a multi-MUX resonator sweep")
def centered_multi_mux_resonator_spectroscopy(
    exp: Any,
    targets: Sequence[str],
    *,
    frequency_range: Any,
    power_range: Any,
    n_shots: int | None,
    shot_interval: float | None,
    subrange_width: float | None = None,
) -> dict[str, dict[str, Any]]:
    """Sweep the MUXes of ``targets`` together, one measurement per frequency point.

    Each target's electrical delay is measured first, one target at a time. Then,
    at every power, Qubex plans each target's readout sweep, and every frequency
    point applies all targets' sweep configurations and frequencies and runs one
    ``measurement.measure`` call that builds one schedule reading out every
    target. Each target's phases are corrected and centered as in
    :func:`centered_resonator_spectroscopy`.

    When the targets' sweep plans do not line up point by point (different
    sweep lengths or segment layouts, as on mixed readout bands), each target is
    swept alone with :func:`centered_resonator_spectroscopy` instead.

    Callers isolate every swept readout port first on QuEL-3
    (``quel3_sweep_ports_workaround``); the targets must be on distinct readout
    ports, as the representatives of distinct MUXes are.

    Args:
        exp: Qubex ``Experiment``.
        targets: Qubit labels, one per MUX; labels must be distinct.
        frequency_range: Readout frequencies in GHz, or a mapping from target
            label to that target's frequencies; ``None`` (for all targets or for
            one) uses the target's readout box default band, as Qubex does.
        power_range: Readout powers in dB; amplitude is ``sqrt(10 ** (power / 10))``.
        n_shots: Shots per point; ``None`` uses the Qubex default.
        shot_interval: Interval between shots in ns; ``None`` uses the Qubex default.
        subrange_width: Largest readout span in GHz per segment; ``None`` uses the
            Qubex default.

    Returns:
        For each target label, the payload of :func:`centered_resonator_spectroscopy`.

    Raises:
        ValueError: If ``targets`` is empty or repeats a label.
    """
    labels = list(targets)
    if not labels:
        raise ValueError("centered_multi_mux_resonator_spectroscopy needs at least one target")
    if len(set(labels)) != len(labels):
        raise ValueError(f"targets must be distinct, got {labels}")

    def range_of(target: str) -> Any:
        if isinstance(frequency_range, Mapping):
            return frequency_range.get(target)
        return frequency_range

    def single(target: str) -> dict[str, Any]:
        return centered_resonator_spectroscopy(
            exp,
            target,
            frequency_range=range_of(target),
            power_range=power_range,
            n_shots=n_shots,
            shot_interval=shot_interval,
            subrange_width=subrange_width,
        )

    if len(labels) == 1:
        return {labels[0]: single(labels[0])}

    ctx = exp.ctx
    width = subrange_width or DEFAULT_RESONATOR_SCAN_SUBRANGE_WIDTH_GHZ
    frequencies = {label: _target_frequencies(exp, label, range_of(label)) for label in labels}
    read_labels = {label: ctx.resolve_read_label(label) for label in labels}
    qubit_labels = {label: ctx.resolve_qubit_label(label) for label in labels}
    plans = {
        label: ctx.system_manager.plan_frequency_sweep(
            read_labels[label], frequencies[label], subrange_width=width, overlap=True
        )
        for label in labels
    }
    if not _plans_align(plans):
        return {label: single(label) for label in labels}

    powers = np.asarray(power_range, dtype=float)
    delays = {
        label: exp.measure_electrical_delay(
            label, n_shots=n_shots, shot_interval=shot_interval, plot=False, confirm=False
        )
        for label in labels
    }

    def acquire(
        frequency_of: dict[str, float], amplitude: float, *, sweep_point: bool
    ) -> dict[str, complex]:
        # Sweep points use the long spectroscopy readout; segment references keep the
        # default readout, as Qubex does.
        options: dict[str, Any] = (
            {
                "readout_duration": DEFAULT_RESONATOR_SCAN_READOUT_DURATION,
                "readout_ramp_time": DEFAULT_RESONATOR_SCAN_READOUT_RAMPTIME,
                "readout_ramp_type": DEFAULT_RESONATOR_SCAN_READOUT_RAMP_TYPE,
            }
            if sweep_point
            else {"readout_duration": ctx.readout_duration}
        )
        with (
            guard_quel3_execution("a resonator sweep"),
            managed_modified_frequencies(
                ctx,
                {read_labels[label]: float(frequency_of[label]) for label in labels},
                context="a resonator sweep",
            ),
        ):
            result = ctx.measurement.measure(
                {qubit_labels[label]: np.zeros(0) for label in labels},
                shot_averaging=True,
                readout_pre_margin=ctx.readout_pre_margin,
                readout_post_margin=ctx.readout_post_margin,
                readout_amplitudes={qubit_labels[label]: amplitude for label in labels},
                n_shots=n_shots,
                shot_interval=shot_interval,
                **options,
            )
        return {
            label: complex(np.asarray(result.data[qubit_labels[label]].kerneled).item())
            for label in labels
        }

    rows: dict[str, list[np.ndarray]] = {label: [] for label in labels}
    first = plans[labels[0]]
    for power in _power_progress(powers):
        amplitude = float(np.sqrt(10 ** (power / 10)))
        signals = {label: np.empty(len(frequencies[label]), dtype=complex) for label in labels}
        phase_offsets = dict.fromkeys(labels, 0.0)
        for index, segment in enumerate(first):
            segments = {label: plans[label][index] for label in labels}
            with ExitStack() as stack:
                for label in labels:
                    stack.enter_context(
                        managed_sweep_configuration(
                            ctx.system_manager,
                            segments[label].configuration,
                            context="a resonator sweep",
                        )
                    )
                if segment.reference_value is not None:
                    references = {label: segments[label].reference_value for label in labels}
                    raw = acquire(references, amplitude, sweep_point=False)
                    for label in labels:
                        tau = delays[label]
                        corrected = raw[label] * np.exp(
                            1j * (2 * np.pi * references[label] * tau - phase_offsets[label])
                        )
                        phase_offsets[label] += np.angle(corrected) - np.angle(
                            signals[label][segments[label].indices[0] - 1]
                        )
                for position, point in enumerate(segment.indices):
                    values = {label: segments[label].values[position] for label in labels}
                    raw = acquire(values, amplitude, sweep_point=True)
                    for label in labels:
                        signals[label][point] = raw[label] * np.exp(
                            1j * (2 * np.pi * values[label] * delays[label] - phase_offsets[label])
                        )
        for label in labels:
            row = centered_abs_phase_shift(_phases_diff(signals[label]))
            # phases_diff has one point fewer than the sweep; repeat the last, as Qubex does.
            rows[label].append(np.append(row, row[-1]))

    results: dict[str, dict[str, Any]] = {}
    for label in labels:
        data = np.array(rows[label])
        results[label] = {
            "frequency_range": frequencies[label],
            "power_range": powers,
            "data": data,
            "fig": _heatmap(frequencies[label], powers, data, _mux_label(exp, label)),
        }
    return results


def _target_frequencies(exp: Any, target: str, frequency_range: Any) -> np.ndarray:
    """``frequency_range`` as an array, or ``target``'s readout box default band."""
    if frequency_range is None:
        box = exp.ctx.experiment_system.get_readout_box_for_qubit(target)
        frequency_range = np.arange(*box.traits.default_readout_frequency_range)
    frequencies = np.asarray(frequency_range, dtype=float)
    if frequencies.ndim != 1 or frequencies.size < 2:
        raise ValueError("Resonator scans require at least two frequencies.")
    return frequencies


def _plans_align(plans: dict[str, Any]) -> bool:
    """Whether every target's sweep plan has the same segments, point for point."""
    layouts = {
        tuple(
            (tuple(int(i) for i in segment.indices), segment.reference_value is None)
            for segment in plan
        )
        for plan in plans.values()
    }
    return len(layouts) == 1


def _phases_diff(signals: np.ndarray) -> np.ndarray:
    """Signed phase step between sweep points, as Qubex ``scan_resonator_frequencies`` returns."""
    phases = np.angle(signals)
    phases -= phases[0] - np.pi
    phases %= 2 * np.pi
    phases -= np.pi
    return np.diff(np.unwrap(phases))


def _power_progress(powers: np.ndarray) -> Any:
    """Iterate ``powers`` through the tqdm that forwards Qubex progress to QDash."""
    from qdash_qubex.backend.progress import ReportingTqdm

    return ReportingTqdm(powers)


def _mux_label(exp: Any, target: str) -> str:
    return str(exp.ctx.experiment_system.get_mux_by_qubit(target).label)


def _heatmap(frequencies: np.ndarray, powers: np.ndarray, data: np.ndarray, mux: str) -> go.Figure:
    """The heatmap Qubex ``resonator_spectroscopy`` draws, with the same axes and title."""
    figure = go.Figure(
        go.Heatmap(
            x=frequencies,
            y=powers,
            z=data,
            colorscale="Viridis",
            colorbar={"title": {"text": "Abs. phase shift (rad)", "side": "right"}},
        )
    )
    figure.update_layout(
        title=f"Resonator spectroscopy : {mux}",
        xaxis_title="Frequency (GHz)",
        yaxis_title="Power (dB)",
        width=600,
        height=300,
    )
    return figure
