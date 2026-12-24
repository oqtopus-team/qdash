"""Pure result, validation, and batching helpers for ``CheckAdaptiveChevron``.

Hardware calls stay on the task; these helpers only read and reshape the
adaptive chevron payloads, so they can be tested without an experiment.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

import plotly.graph_objects as go

from qdash_qubex.tasks._runtime.input_loading import (
    populate_input_parameters,
    qubit_role_data_sources,
)
from qdash_qubex.tasks._runtime.validation import (
    finite_value_error,
    first_validation_error,
)

if TYPE_CHECKING:
    from qdash.plugin_sdk import InputParameterSpec
    from qdash_qubex.backend import QubexBackend

# A fitted amplitude at or below this comes from a spurious matched-transform arc,
# not a Rabi oscillation; real qubits sit an order of magnitude higher.
MINIMUM_VALID_CONTROL_AMPLITUDE = 1e-3
# Per-target payload keys of an adaptive chevron result, merged qubit by qubit.
PER_TARGET_KEYS = (
    "results",
    "search_results",
    "resonant_frequencies",
    "target_amplitudes",
    "peak_background_rms_ratios",
)
# Qubex's default bounds for the search-to-final amplitude rescale.
QUBEX_TARGET_AMPLITUDE_SCALE_MIN = 0.1
QUBEX_TARGET_AMPLITUDE_SCALE_MAX = 10.0

Attempt = tuple[float, dict[str, Any], str | None]


@dataclass(frozen=True)
class ChevronInputs:
    """One qubit's resolved calibration inputs for a batch adaptive chevron."""

    control_frequency: float
    readout_frequency: float
    readout_amplitude: float
    control_amplitude: float


def resolve_chevron_inputs(
    declarations: Mapping[str, InputParameterSpec], stored_calibration: Mapping[str, Any]
) -> ChevronInputs:
    """Resolve and validate one qubit's declared inputs from its stored calibration."""
    resolved = {name: declaration.create_model() for name, declaration in declarations.items()}
    populate_input_parameters(
        resolved,
        declarations,
        qubit_role_data_sources(dict(stored_calibration)),
    )
    values: dict[str, float] = {}
    for name, declaration in declarations.items():
        value = resolved[name].value
        declaration.validate_effective_value(name, value)
        error = finite_value_error(value, name)
        if error is not None:
            raise ValueError(error)
        values[name] = float(cast("int | float | str", value))
    return ChevronInputs(
        control_frequency=values["control_frequency"],
        readout_frequency=values["readout_frequency"],
        readout_amplitude=values["readout_amplitude"],
        control_amplitude=values["coarse_control_amplitude"],
    )


def finite(value: Any) -> float | None:
    """``value`` as a float when it is a finite number, else None."""
    return None if finite_value_error(value, "value") is not None else float(value)


def target_value(result: Mapping[str, Any], key: str, label: str) -> Any:
    """``result[key][label]``, or None when the per-target mapping is missing."""
    values = result.get(key)
    if not isinstance(values, Mapping):
        return None
    return values.get(label)


def amplitude_error(value: Any, name: str) -> str | None:
    """Why ``value`` is not a usable control amplitude, or None when it is."""
    error = finite_value_error(value, name, minimum=0.0)
    if error is not None:
        return error
    if float(value) <= MINIMUM_VALID_CONTROL_AMPLITUDE:
        return (
            f"{name} must be above {MINIMUM_VALID_CONTROL_AMPLITUDE:g}: {value} "
            "(likely a spurious low-amplitude chevron arc)"
        )
    return None


def fitted_outputs(
    result: Mapping[str, Any], label: str, *, amplitude_bounds: tuple[float, float]
) -> tuple[float | None, float | None]:
    """``label``'s fitted qubit frequency and control amplitude clipped to ``amplitude_bounds``.

    Either value is None when it is not finite or, for the amplitude, not a usable one.
    """
    resonant_frequency = target_value(result, "resonant_frequencies", label)
    target_amplitude = target_value(result, "target_amplitudes", label)
    frequency_error = finite_value_error(
        resonant_frequency, f"CheckAdaptiveChevron qubit frequency for {label}"
    )
    target_amplitude_error = amplitude_error(
        target_amplitude, f"CheckAdaptiveChevron target control amplitude for {label}"
    )
    frequency = (
        float(cast("int | float | str", resonant_frequency)) if frequency_error is None else None
    )
    amplitude_min, amplitude_max = amplitude_bounds
    amplitude = (
        min(max(float(cast("int | float | str", target_amplitude)), amplitude_min), amplitude_max)
        if target_amplitude_error is None
        else None
    )
    return frequency, amplitude


def parse_retry_power_offsets(offsets: Any) -> list[float]:
    """Validated ``retry_power_offsets_db`` entries; None means no retries."""
    if offsets is None:
        return []
    values: list[float] = []
    for offset in offsets:
        # A negative offset would retry at a weaker drive, which cannot rescue a weak peak.
        error = finite_value_error(offset, "retry_power_offsets_db entry", minimum=0.0)
        if error is not None:
            raise ValueError(error)
        values.append(float(offset))
    return values


def validation_error(result: Mapping[str, Any], label: str, threshold: Any) -> str | None:
    """The first reason ``result`` cannot be accepted for ``label``, or None when it passes."""
    input_error = target_value(result, "input_errors", label)
    if input_error is not None:
        return str(input_error)
    resonant_frequency = target_value(result, "resonant_frequencies", label)
    target_amplitude = target_value(result, "target_amplitudes", label)
    peak_background_rms_ratio = target_value(result, "peak_background_rms_ratios", label)

    frequency_error = finite_value_error(
        resonant_frequency,
        f"CheckAdaptiveChevron qubit frequency for {label}",
        minimum=2.5,
    )
    threshold_error = finite_value_error(
        threshold,
        "minimum_peak_background_rms_ratio",
        minimum=0.0,
    )
    ratio_error = finite_value_error(
        peak_background_rms_ratio,
        f"CheckAdaptiveChevron peak/background RMS ratio for {label}",
        minimum=(float(cast("int | float | str", threshold)) if threshold_error is None else None),
    )
    target_amplitude_error = amplitude_error(
        target_amplitude, f"CheckAdaptiveChevron target control amplitude for {label}"
    )
    return first_validation_error(
        frequency_error,
        threshold_error,
        ratio_error,
        target_amplitude_error,
    )


def select_attempt(attempts: list[Attempt], label: str) -> Attempt:
    """The passing attempt, else the one with the strongest peak for diagnostics."""
    for attempt in attempts:
        if attempt[2] is None:
            return attempt

    def ratio(attempt: Attempt) -> float:
        value = finite(target_value(attempt[1], "peak_background_rms_ratios", label))
        return -math.inf if value is None else value

    if all(ratio(attempt) == -math.inf for attempt in attempts):
        return attempts[-1]
    return max(attempts, key=ratio)


def attempt_summary(
    amplitude: float, result: Mapping[str, Any], error: str | None, label: str
) -> dict[str, Any]:
    """The diagnostic record of one drive-power attempt."""
    return {
        "control_amplitude": amplitude,
        "resonant_frequency": finite(target_value(result, "resonant_frequencies", label)),
        "target_amplitude": finite(target_value(result, "target_amplitudes", label)),
        "peak_background_rms_ratio": finite(
            target_value(result, "peak_background_rms_ratios", label)
        ),
        "accepted": error is None,
        "reason": "accepted" if error is None else error,
    }


def attempt_log_message(
    phase: str, label: str, amplitude: float, result: Mapping[str, Any], error: str | None
) -> str:
    """The run-log line for one attempt; ``phase`` is ``run`` or ``batch_run``."""
    return (
        f"[{phase}] CheckAdaptiveChevron attempt for {label}: "
        f"control_amplitude={amplitude:.6g}, "
        "peak_background_rms_ratio="
        f"{target_value(result, 'peak_background_rms_ratios', label)}, "
        f"target_amplitude={target_value(result, 'target_amplitudes', label)}, "
        f"{'accepted' if error is None else f'rejected ({error})'}"
    )


def target_amplitude_scale_bounds(control_amplitude: float) -> tuple[float, float]:
    """Qubex's rescale bounds, capped so the rescaled amplitude stays within full scale.

    Qubex multiplies the search amplitude by the clipped scale without capping it at 1.0,
    so a saturated seed (e.g. 1.0 from CheckControlAmplitude) scaled up makes the final
    Rect pulse raise "magnitude of iq signal must not exceed 1".
    """
    if not control_amplitude > 0.0:
        raise ValueError(f"control_amplitude must be positive: {control_amplitude}")
    max_scale = min(QUBEX_TARGET_AMPLITUDE_SCALE_MAX, 1.0 / control_amplitude)
    # Keep the product at or below 1.0 even if rounding of 1.0 / a would overshoot it.
    if control_amplitude * max_scale > 1.0:
        max_scale = math.nextafter(max_scale, 0.0)
    return min(QUBEX_TARGET_AMPLITUDE_SCALE_MIN, max_scale), max_scale


def adaptive_result_data(adaptive_result: Any) -> dict[str, Any]:
    """The payload mapping of a Qubex adaptive chevron result."""
    data = getattr(adaptive_result, "data", adaptive_result)
    if not isinstance(data, Mapping):
        raise TypeError(
            "estimate_qubit_frequency_from_chevron_adaptive returned "
            f"unsupported data type: {type(data).__name__}"
        )
    return dict(data)


def _marked_figure(figure: Any, resonant_frequency: float) -> go.Figure:
    marked_fig = go.Figure(figure)
    marked_fig.add_vline(
        x=resonant_frequency,
        line_width=1,
        line_color="red",
        line_dash="dash",
        annotation_text=f"f = {resonant_frequency:.6f} GHz",
        annotation_position="top",
        annotation_font_color="red",
    )
    return marked_fig


def build_figures(
    result: Mapping[str, Any], label: str, resonant_frequency: float | None
) -> list[go.Figure]:
    """``label``'s figures, with the measurement repeated and marked at the fitted frequency."""
    figures_map = result.get("figures")
    if isinstance(figures_map, Mapping):
        preferred_keys = [
            f"{label}_measurement",
            f"{label}_transform",
            f"{label}_search_measurement",
            f"{label}_search_transform",
            f"{label}_rough_measurement",
            f"{label}_rough_transform",
        ]
        figures: list[go.Figure] = []
        # A batch result holds every qubit's figures; keep only this qubit's.
        ordered_keys = preferred_keys + [
            key
            for key in figures_map
            if isinstance(key, str) and key.startswith(f"{label}_") and key not in preferred_keys
        ]
        for key in ordered_keys:
            figure = figures_map.get(key)
            if figure is None:
                continue
            figures.append(figure)
            if key == f"{label}_measurement" and resonant_frequency is not None:
                figures.append(_marked_figure(figure, resonant_frequency))
        if figures:
            return figures

    fig_dict = result.get("fig")
    if isinstance(fig_dict, Mapping):
        base_fig = fig_dict.get(label)
        if base_fig is not None:
            if resonant_frequency is None:
                return [base_fig]
            return [base_fig, _marked_figure(base_fig, resonant_frequency)]

    return []


def measurement_units(
    backend: QubexBackend, qids: list[str], *, multiplex: bool
) -> tuple[list[list[str]], dict[str, int]]:
    """Qids measured by one call, and each multiplexed qid's local MUX slot.

    With ``multiplex`` a unit is the batch's qubits of one MUX; otherwise, and
    for a standalone qubit, it is one qubit.
    """
    if not multiplex:
        return [[qid] for qid in qids], {}
    mapping = backend.ensure_mux_mapping_compatible()
    units: dict[str, list[str]] = {}
    slots: dict[str, int] = {}
    for qid in qids:
        mux_id = mapping.find_mux(qid)
        if mux_id is None:
            units[f"qid:{qid}"] = [qid]
            continue
        units.setdefault(f"mux:{mux_id}", []).append(qid)
        slots[qid] = mapping.slot_of(qid)
    return list(units.values()), slots


def empty_attempt_result() -> dict[str, Any]:
    """An attempt payload with empty per-target maps, ready for ``merge_unit_result``."""
    merged: dict[str, Any] = {key: {} for key in (*PER_TARGET_KEYS, "figures")}
    merged["readout_groups"] = []
    return merged


def merge_unit_result(merged: dict[str, Any], result: Mapping[str, Any]) -> None:
    """Fold one measured unit's payload into ``merged`` (readout groups excluded)."""
    for key in PER_TARGET_KEYS:
        merged[key].update(result.get(key) or {})
    merged["figures"].update(result.get("figures") or {})
    merged["time_range"] = result.get("time_range")
    merged["detuning_range"] = result.get("detuning_range")


def label_payload(result: Mapping[str, Any], label: str) -> dict[str, Any]:
    """The part of a round's merged ``result`` that ``label``'s merged result reads.

    A batch round's result holds every measured qubit's traces and figures;
    keeping only ``label``'s part lets the round's result be released.
    """
    payload: dict[str, Any] = {
        key: {label: value}
        for key in PER_TARGET_KEYS
        if (value := target_value(result, key, label)) is not None
    }
    figures = result.get("figures") or {}
    payload["figures"] = {
        key: figure for key, figure in figures.items() if key.startswith(f"{label}_")
    }
    payload["time_range"] = result.get("time_range")
    payload["detuning_range"] = result.get("detuning_range")
    return payload


@dataclass
class AttemptLog:
    """One qubit's batch attempts: a summary of each and only the selected payload.

    ``record`` keeps the attempt :func:`select_attempt` would choose over every
    attempt so far, and drops the payload it supersedes, so a qubit holds at
    most one full payload across retry rounds.
    """

    label: str
    summaries: list[dict[str, Any]] = field(default_factory=list)
    selected: Attempt | None = None
    last_error: str | None = None

    def record(self, amplitude: float, result: Mapping[str, Any], error: str | None) -> None:
        """Add one attempt of this qubit, measured in the round result ``result``."""
        self.summaries.append(attempt_summary(amplitude, result, error, self.label))
        self.last_error = error
        if self._keeps_selected(result, error):
            return
        self.selected = (amplitude, label_payload(result, self.label), error)

    def _keeps_selected(self, result: Mapping[str, Any], error: str | None) -> bool:
        """Whether the selected attempt still wins over the new one, as in ``select_attempt``."""
        if self.selected is None:
            return False
        if self.selected[2] is None:
            return True
        if error is None:
            return False
        current = _peak_ratio(self.selected[1], self.label)
        new = _peak_ratio(result, self.label)
        # ``select_attempt`` takes the first strongest peak, or the last attempt
        # when no attempt has a peak.
        if new == -math.inf and current == -math.inf:
            return False
        return new <= current


def _peak_ratio(result: Mapping[str, Any], label: str) -> float:
    value = finite(target_value(result, "peak_background_rms_ratios", label))
    return -math.inf if value is None else value


def merged_result(
    attempts: Mapping[str, AttemptLog],
    inputs: Mapping[str, ChevronInputs],
    input_errors: Mapping[str, str],
) -> dict[str, Any]:
    """Each qubit's selected attempt, merged into the payload ``postprocess`` reads."""
    merged: dict[str, Any] = {key: {} for key in (*PER_TARGET_KEYS, "figures")}
    merged.update(
        {
            "control_amplitude_used": {},
            "attempts": {},
            "readout_amplitude_used": {},
            "input_errors": dict(input_errors),
        }
    )
    for label, log in attempts.items():
        if log.selected is None:
            continue
        amplitude, result, _ = log.selected
        for key in PER_TARGET_KEYS:
            value = target_value(result, key, label)
            if value is not None:
                merged[key][label] = value
        merged["figures"].update(result.get("figures") or {})
        if merged.get("time_range") is None:
            merged["time_range"] = result.get("time_range")
        if merged.get("detuning_range") is None:
            merged["detuning_range"] = result.get("detuning_range")
        merged["control_amplitude_used"][label] = amplitude
        merged["readout_amplitude_used"][label] = inputs[label].readout_amplitude
        merged["attempts"][label] = list(log.summaries)
    return merged
