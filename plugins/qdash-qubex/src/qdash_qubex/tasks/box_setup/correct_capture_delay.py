"""Correct the capture delay of a readout MUX on QuEL-1 or QuEL-3.

Ported from https://github.com/orangekame3/capture-delay-tools. The task sweeps
the capture delay with a fixed readout tone, picks the delay that centers the
readout pulse in the capture window with at least 32 ns before and after it,
verifies the candidate, and then remeasures the final value.

- QuEL-1 sweeps ``capture_delay`` (128 ns) with ``capture_delay_word`` fixed at 0,
  then sweeps the word (8 ns, 32 ns steps) at the chosen coarse delay.
- QuEL-3 sweeps the capture delay in ns once (0.8 ns sampling grid) and
  publishes it as ``capture_delay_ns``.
  Both backends select calibrated delays on a 32 ns grid.

When ring-down broadens the pulse beyond the capture window, the delay centers
the observed rise plus the nominal readout duration instead, and the ring-down
tail may be clipped at the window end.

All captures use one representative qubit with readout amplitude 1.0.
"""

from __future__ import annotations

import copy
import logging
import math
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, ClassVar, cast

import numpy as np
import plotly.graph_objects as go
from plotly.subplots import make_subplots
from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
    outputs,
    set_figure_role,
)
from qdash_qubex import params
from qdash_qubex.analysis.capture_delay import (
    MARGIN_NS,
    QUEL1_RESOLUTION_NS,
    QUEL3_RESOLUTION_NS,
    WORD_STEP,
    EdgeResult,
    FinalReport,
    SelectionReport,
    Waveform,
    analyze_waveforms,
    finalize_delay,
    min_margin_ns,
    select_delay,
    split_total_delay,
    total_delay_ns,
)
from qdash_qubex.tasks._runtime.raw_data import scan_raw_data
from qdash_qubex.tasks.base import QubexTask, readout_duration_run_parameter

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from collections.abc import Callable

    from qdash.plugin_sdk import PreFitRawData
    from qdash_qubex.backend import QubexBackend

# Place the default tone just above the resonator spectroscopy range so that
# resonators do not distort the captured pulse: 11.0 GHz (high band), 7.0 GHz (low band).
READOUT_FREQUENCY_OFFSET_GHZ = 0.25
# Match capture-delay-tools: calibrate both backends in 32 ns steps, even
# though QuEL-3 accepts sweep values on its finer 0.8 ns sampling grid.
RESOLUTION_NS = {"quel1": QUEL1_RESOLUTION_NS, "quel3": QUEL1_RESOLUTION_NS}

# A delay setting to capture with: total delay in ns and its label in figures.
Setting = tuple[float, str]


def _quel1_setting(delay: int, word: int) -> Setting:
    return total_delay_ns(delay, word), f"{delay}/{word}"


def _quel3_setting(total_ns: float) -> Setting:
    return total_ns, f"{total_ns:g}"


@dataclass
class CaptureDelayRun:
    """Measurements and decisions from one MUX calibration."""

    backend: str
    mux: int
    target: str
    center_ns: float = math.nan
    coarse: list[EdgeResult] = field(default_factory=list)
    coarse_selection: SelectionReport | None = None
    fine: list[EdgeResult] = field(default_factory=list)
    fine_selection: SelectionReport | None = None
    verification: list[EdgeResult] = field(default_factory=list)
    final: FinalReport | None = None
    final_check: list[EdgeResult] = field(default_factory=list)
    error: str | None = None
    # Every capture by stage, kept as measured even when its analysis fails.
    captures: dict[str, list[Waveform]] = field(default_factory=dict)


def _capture_raw_data(result: CaptureDelayRun) -> list[PreFitRawData]:
    """Return the averaged IQ captures of each sweep stage as raw-data artifacts.

    Stages are ``coarse``, ``fine``, ``verification``, and ``final_check``, plus
    ``fallback_verification`` and ``fallback_check`` for the fallback delays tried.
    Captures of one stage share a sample count, so they are stacked into one
    ``(n_settings, n_samples)`` array with the total delay of each row; a stage whose
    captures differ in length is stored one capture per artifact.
    """
    artifacts: list[PreFitRawData | None] = []
    for stage, waveforms in result.captures.items():
        if not waveforms:
            continue
        source_type = f"qdash_qubex.CorrectCaptureDelay.{stage}"
        if len({waveform.iq.size for waveform in waveforms}) == 1:
            artifacts.append(
                scan_raw_data(
                    result.target,
                    np.stack([waveform.iq for waveform in waveforms]),
                    {"total_delay_ns": [waveform.total_delay_ns for waveform in waveforms]},
                    source_type,
                )
            )
            continue
        artifacts.extend(
            scan_raw_data(result.target, waveform.iq, {"time_ns": waveform.time_ns}, source_type)
            for waveform in waveforms
        )
    return [artifact for artifact in artifacts if artifact is not None]


def _edges_captured(edges: list[EdgeResult]) -> bool:
    """Return whether every capture found both pulse edges."""
    return bool(edges) and all(
        edge.success and edge.rise_ns is not None and edge.fall_ns is not None for edge in edges
    )


def _edges_have_margins(edges: list[EdgeResult]) -> bool:
    """Return whether every capture found both edges at least MARGIN_NS inside the window."""
    return _edges_captured(edges) and all(
        edge.rise_ns is not None
        and edge.fall_ns is not None
        and edge.rise_ns - edge.time_start_ns >= MARGIN_NS
        and edge.time_stop_ns - edge.fall_ns >= MARGIN_NS
        for edge in edges
    )


def _nominal_pulse_has_margins(edges: list[EdgeResult], margin: float) -> bool:
    """Return whether every capture found the rise with the nominal pulse ``margin`` inside.

    The falling edge is not required: ring-down may carry it past the window end.
    """
    return bool(edges) and all(
        edge.success
        and edge.rise_ns is not None
        and math.isfinite(edge.waveform.pulse_duration_ns)
        and edge.waveform.pulse_duration_ns > 0
        and edge.rise_ns - edge.time_start_ns >= margin
        and edge.time_stop_ns - (edge.rise_ns + edge.waveform.pulse_duration_ns) >= margin
        for edge in edges
    )


class CorrectCaptureDelay(QubexTask):
    """Center the readout pulse in the capture window of each MUX.

    This is a MUX-level task: it runs once for the representative qubit and
    writes the same capture delay to every qubit in the MUX: ``capture_delay``
    and ``capture_delay_word`` on QuEL-1, ``capture_delay_ns`` on QuEL-3. Both
    backends write the delay back to the Qubex ``capture_delay.yaml`` params file.
    The delay is a setting of the MUX, so the task captures only the
    representative qubit's readout at a fixed tone frequency. The capture units
    of a MUX read the same ADC samples, so capturing more qubits adds no information.
    """

    name: str = "CorrectCaptureDelay"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "MUX-level task that sweeps the readout capture delay with a fixed readout tone and"
            " picks a delay that centers the readout pulse in the capture window. For every qubit "
            "of the MUX it writes capture_delay (128 ns units) and capture_delay_word (8 ns "
            "units) on QuEL-1, or capture_delay_ns (ns) on QuEL-3. It updates the Qubex "
            "capture_delay.yaml params file, plus capture_delay_word.yaml on QuEL-1."
        ),
        when_to_use=(
            "Run it first during box setup, before resonator spectroscopy, on QuEL-1 or QuEL-3 "
            "hardware; it does not need calibrated readout parameters. Later sessions reload "
            "the corrected delays."
        ),
        prerequisites=(
            (
                "None from calibration storage. The default tone sits 0.25 GHz above the "
                "readout box's default resonator spectroscopy range, away from the resonators."
            ),
        ),
    )
    is_mux_level: ClassVar[bool] = True
    input_spec: ClassVar[dict[str, InputParameterSpec]] = {}
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_frequency": RunParameterSpec(
            unit=Unit.GHz,
            value_type="float",
            default=None,
            description=(
                "Fixed readout tone frequency used for every capture. Choose a frequency "
                "inside the readout band but away from the resonators; resonator "
                "calibration is not required. Leave blank to use 0.25 GHz above the "
                "connected readout box's default resonator spectroscopy range: "
                "11.0 GHz for the high band and 7.0 GHz for the low band."
            ),
        ),
        "delay_range": RunParameterSpec(
            unit="ndelay",
            value_type="range",
            default=(0, 19, 1),
            description=(
                "QuEL-1: coarse capture_delay sweep as [start, stop, step] in 128 ns "
                "units. The stop value is exclusive."
            ),
        ),
        "capture_delay_word_range": RunParameterSpec(
            unit="word",
            value_type="range",
            default=(0, 16, WORD_STEP),
            description=(
                "QuEL-1: capture_delay_word sweep at the chosen coarse delay as "
                "[start, stop, step] in 8 ns words. Every value must be a multiple of "
                "4 words (32 ns)."
            ),
        ),
        "capture_delay_ns_range": RunParameterSpec(
            unit=Unit.ns,
            value_type="np.arange",
            default=(0, 2432, 128),
            description=(
                "QuEL-3: capture_delay sweep as [start, stop, step] in ns. Every value "
                "must be a multiple of 0.8 ns. The stop value is exclusive."
            ),
        ),
        "readout_duration": readout_duration_run_parameter(),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=1024,
            description="Number of averaged shots per capture",
        ),
        "snr_threshold": RunParameterSpec(
            unit=Unit.au,
            value_type="float",
            default=5.0,
            description="Minimum signal-to-noise ratio of a detected pulse edge",
        ),
        "smoothing": RunParameterSpec(
            unit=Unit.samples,
            value_type="int",
            default=5,
            description="Moving-average window used to locate the pulse plateau",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.capture_delay,
        params.capture_delay_word,
        params.capture_delay_ns,
    )

    def _mux(self, exp: Any, label: str) -> int:
        """Return the MUX of ``label``, requiring ``label`` to be active."""
        system = exp.system_manager.experiment_system
        mux = int(system.get_mux_by_qubit(label).index)
        if label not in exp.qubit_labels:
            # Qubex activates a qubit only when its readout and control frequencies
            # resolve; without them the MUX has no readout target to capture with.
            raise ValueError(
                f"MUX{mux}: {label} is not active in the Qubex session. Set "
                "readout_frequency and control_frequency for the "
                "MUX qubits in the params files before correcting the capture delay."
            )
        return mux

    @override
    def resolve_run_parameters(self, backend: QubexBackend, qid: str) -> None:
        """Record the effective readout tone frequency before the run."""
        super().resolve_run_parameters(backend, qid)
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        self._mux(exp, label)
        parameter = self.run_parameters["readout_frequency"]
        if parameter.value is not None:
            return
        box = exp.ctx.experiment_system.get_readout_box_for_qubit(label)
        _, stop, _ = box.traits.default_readout_frequency_range
        parameter.value = round(float(stop) + READOUT_FREQUENCY_OFFSET_GHZ, 6)

    def _sweep_values(self, name: str) -> list[float]:
        values = [float(value) for value in self.run_parameters[name].get_value()]
        if not values or any(value < 0 for value in values):
            raise ValueError(f"{name} must contain at least one nonnegative value")
        return list(dict.fromkeys(values))

    def _coarse_settings(self, backend_kind: str) -> list[Setting]:
        if backend_kind == "quel1":
            words = self._sweep_values("capture_delay_word_range")
            if any(word % WORD_STEP for word in words):
                raise ValueError(
                    f"capture_delay_word_range values must be multiples of {WORD_STEP} "
                    "words (32 ns)"
                )
            return [_quel1_setting(int(delay), 0) for delay in self._sweep_values("delay_range")]
        totals = [round(value, 6) for value in self._sweep_values("capture_delay_ns_range")]
        if any(
            not math.isclose(
                value / QUEL3_RESOLUTION_NS, round(value / QUEL3_RESOLUTION_NS), abs_tol=1e-6
            )
            for value in totals
        ):
            raise ValueError(
                f"capture_delay_ns_range values must be multiples of {QUEL3_RESOLUTION_NS} ns"
            )
        return [_quel3_setting(value) for value in totals]

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        """Sweep, verify, and remeasure the capture delay of the qubit's MUX."""
        exp = self.get_experiment(backend)
        backend_kind = exp.system_manager.backend_kind
        if backend_kind not in RESOLUTION_NS:
            raise ValueError(f"{self.name} supports QuEL-1 and QuEL-3 capture delays only")
        resolution = RESOLUTION_NS[backend_kind]
        target = self.get_qubit_label(backend, qid)
        mux = self._mux(exp, target)

        coarse_settings = self._coarse_settings(backend_kind)
        frequency = float(self.run_parameters["readout_frequency"].get_value())
        if not math.isfinite(frequency) or frequency <= 0:
            raise ValueError("readout_frequency must be finite and positive")
        snr_threshold = self.run_float("snr_threshold")
        smoothing = self.run_int("smoothing")

        result = CaptureDelayRun(backend=backend_kind, mux=mux, target=target)
        measurement_errors: list[Exception] = []

        def measure_and_analyze(stage: str, settings: list[Setting]) -> list[EdgeResult]:
            try:
                waveforms = self._measure(exp, backend_kind, mux, target, frequency, settings)
            except Exception as error:
                measurement_errors.append(error)
                raise
            result.captures.setdefault(stage, []).extend(waveforms)
            return analyze_waveforms(waveforms, snr_threshold=snr_threshold, smoothing=smoothing)

        def setting(total_ns: float) -> Setting:
            if backend_kind == "quel1":
                return _quel1_setting(*split_total_delay(total_ns))
            return _quel3_setting(total_ns)

        try:
            self._calibrate(result, coarse_settings, measure_and_analyze, setting, resolution)
        except Exception as error:
            if not result.captures or any(error is failed for failed in measurement_errors):
                raise
            # The analysis that picks the next capture failed; the captures already
            # measured are returned so the executor saves them, and postprocess fails.
            logger.warning("%s MUX%d analysis failed", self.name, mux, exc_info=True)
            result.error = f"analysis failed ({type(error).__name__}: {error})"
        return RunResult(raw_result=result)

    def _calibrate(
        self,
        result: CaptureDelayRun,
        coarse_settings: list[Setting],
        measure_and_analyze: Callable[[str, list[Setting]], list[EdgeResult]],
        setting: Callable[[float], Setting],
        resolution: float,
    ) -> None:
        """Select, verify, and remeasure the delay, recording each step on ``result``."""
        mux, target, backend_kind = result.mux, result.target, result.backend
        coarse = measure_and_analyze("coarse", coarse_settings)
        center = float(np.median([edge.waveform.window_center_ns for edge in coarse]))
        result.center_ns = center
        result.coarse = coarse

        result.coarse_selection = select_delay(
            coarse, mux=mux, center=center, resolution_ns=resolution
        )
        selection = result.coarse_selection
        selected_total = selection.selected_total_ns
        if selected_total is None:
            result.error = f"coarse sweep: {selection.reason}"
            return

        if backend_kind == "quel1":
            # Confirm the 32 ns word offset at the chosen 128 ns block.
            delay, _ = split_total_delay(selected_total)
            words = self._sweep_values("capture_delay_word_range")
            result.fine = measure_and_analyze(
                "fine", [_quel1_setting(delay, int(w)) for w in words]
            )
            fine_edges = result.fine
            if selection.nominal_duration_fallback:
                # At the chosen block the ring-down hides every fall and only the
                # first words keep the rise clear of the window start, so the word
                # sweep alone cannot cluster either edge; pool it with the coarse
                # sweep that observed both.
                fine_edges = [*result.coarse, *result.fine]
            result.fine_selection = select_delay(
                fine_edges, mux=mux, center=center, resolution_ns=resolution
            )
            selection = result.fine_selection
            selected_total = selection.selected_total_ns
            if selected_total is None:
                result.error = f"word sweep: {selection.reason}"
                return

        nominal = selection.nominal_duration_fallback
        if nominal:
            logger.warning(
                "%s MUX%d: the pulse with ring-down on %s is wider than the capture window; "
                "centering the rise plus the nominal readout duration (%s ns) instead, so the "
                "ring-down tail may be clipped at the window end",
                self.name,
                mux,
                target,
                coarse[0].waveform.pulse_duration_ns,
            )

        def has_margins(edges: list[EdgeResult]) -> bool:
            return _edges_have_margins(edges) or (
                nominal and _nominal_pulse_has_margins(edges, MARGIN_NS)
            )

        result.verification = measure_and_analyze("verification", [setting(selected_total)])
        result.final = finalize_delay(
            result.verification, selection, center=center, resolution_ns=resolution
        )
        if result.final.final_total_ns is not None:
            result.final_check = measure_and_analyze(
                "final_check", [setting(result.final.final_total_ns)]
            )
            if has_margins(result.final_check):
                return

        # The rounded delay may clip a leading/trailing ringing lobe in the
        # verification, or ring-down fluctuation may push an edge out of the final
        # capture. Fall back to the nearest sweep delay whose rise and fall (or,
        # after the nominal-duration fallback, rise and nominal pulse end) were
        # captured with at least MARGIN_NS on each side.
        rejected_totals: list[float] = [selected_total]
        if result.final.final_total_ns is not None and not math.isclose(
            result.final.final_total_ns, selected_total
        ):
            rejected_totals.append(result.final.final_total_ns)

        def is_rejected(total: float) -> bool:
            return any(math.isclose(total, rejected) for rejected in rejected_totals)

        fallback_totals = sorted(
            {
                edge.waveform.total_delay_ns
                for edge in (*result.fine, *result.coarse)
                if has_margins([edge]) and not is_rejected(edge.waveform.total_delay_ns)
            },
            key=lambda total: abs(total - selected_total),
        )
        for candidate_total in fallback_totals:
            if is_rejected(candidate_total):
                continue
            candidate_verif = measure_and_analyze(
                "fallback_verification", [setting(candidate_total)]
            )
            candidate_final = finalize_delay(
                candidate_verif,
                replace(selection, selected_total_ns=candidate_total),
                center=center,
                resolution_ns=resolution,
            )
            candidate_final_total = candidate_final.final_total_ns
            if candidate_final_total is None:
                rejected_totals.append(candidate_total)
                continue
            if is_rejected(candidate_final_total):
                # Keep the verified fallback delay rather than bouncing back to a
                # delay that already failed.
                verif_edge = candidate_verif[0]
                if not has_margins([verif_edge]) or verif_edge.rise_ns is None:
                    rejected_totals.append(candidate_total)
                    continue
                if _edges_have_margins([verif_edge]) and verif_edge.fall_ns is not None:
                    verif_end, from_nominal = verif_edge.fall_ns, False
                else:
                    verif_end = verif_edge.rise_ns + verif_edge.waveform.pulse_duration_ns
                    from_nominal = True
                candidate_final = FinalReport(
                    mux=candidate_final.mux,
                    reason="ready",
                    final_total_ns=candidate_total,
                    predicted_midpoint_ns=(verif_edge.rise_ns + verif_end) / 2,
                    predicted_pre_margin_ns=verif_edge.rise_ns - verif_edge.time_start_ns,
                    predicted_post_margin_ns=verif_edge.time_stop_ns - verif_end,
                    nominal_duration_fallback=from_nominal,
                )
                candidate_final_total = candidate_total
            candidate_check = measure_and_analyze(
                "fallback_check", [setting(candidate_final_total)]
            )
            if has_margins(candidate_check):
                result.verification = candidate_verif
                result.final = candidate_final
                result.final_check = candidate_check
                result.error = None
                return
            rejected_totals.extend((candidate_total, candidate_final_total))

        # No fallback succeeded: keep the primary delay's captures for the figures.
        if result.final.final_total_ns is None:
            result.error = f"verification: {result.final.reason}"
        elif result.final.nominal_duration_fallback:
            # Detecting both edges is not enough here: the delay was chosen for
            # the rise and the nominal pulse, so those must keep the relaxed margin.
            if not _nominal_pulse_has_margins(result.final_check, min_margin_ns(resolution)):
                result.error = (
                    f"final check: rise and nominal pulse not captured with margin for {target}"
                )
        elif not _edges_captured(result.final_check) and not (
            nominal and _nominal_pulse_has_margins(result.final_check, min_margin_ns(resolution))
        ):
            result.error = f"final check: pulse edges not captured for {target}"
        # Otherwise both edges (or, after the nominal-duration fallback, the rise
        # and the nominal pulse) were captured with a margin slightly below
        # MARGIN_NS and no fallback did better, so the primary delay stands.

    def _measure(
        self,
        exp: Any,
        backend_kind: str,
        mux: int,
        target: str,
        frequency: float,
        settings: list[Setting],
    ) -> list[Waveform]:
        """Capture ``target`` once per delay setting."""
        system = exp.system_manager.experiment_system
        params = system.control_params

        def current() -> tuple[Any, ...]:
            # QuEL-3 has no word offset; reading it raises on that backend.
            if backend_kind == "quel1":
                return params.get_capture_delay(mux), params.get_capture_delay_word(mux)
            return (params.get_capture_delay(mux),)

        original = current()
        duration = float(self.run_parameters["readout_duration"].get_value())
        read_label = system.resolve_read_label(target)
        waveforms: list[Waveform] = []
        with exp.modified_frequencies({read_label: frequency}):
            for total_ns, label in settings:
                with exp.system_manager.modified_capture_delay({mux: total_ns}):
                    measured_result = exp.check_waveform(
                        targets=[target],
                        readout_amplitude=1.0,
                        readout_duration=duration,
                        add_pump_pulses=False,
                        n_shots=self.run_int("shots"),
                        plot=False,
                    )
                measured = measured_result.data[target]
                iq = np.asarray(measured.raw, dtype=np.complex128)
                if iq.ndim == 2:
                    iq = iq.mean(axis=0)
                waveforms.append(
                    Waveform(
                        mux=mux,
                        target=target,
                        total_delay_ns=total_ns,
                        time_ns=np.arange(iq.size) * float(measured.sampling_period),
                        iq=iq,
                        pulse_duration_ns=duration,
                        setting=label,
                    )
                )
        if current() != original:
            raise RuntimeError(f"MUX{mux}: capture delay settings were not restored")
        return waveforms

    @override
    def extract_raw_data(self, backend: QubexBackend, qid: str, run_result: RunResult) -> list[Any]:
        """Return the IQ captures of every sweep stage for saving before postprocess."""
        return list(_capture_raw_data(cast("CaptureDelayRun", run_result.raw_result)))

    @override
    def postprocess(
        self, backend: QubexBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        """Publish the final delay of the MUX with the sweep and check figures."""
        del backend, qid
        result = cast("CaptureDelayRun", run_result.raw_result)
        figures = _figures(result)
        final_total = result.final.final_total_ns if result.final is not None else None
        if result.error is not None or final_total is None:
            return self.reject(f"{self.name} MUX{result.mux}: {result.error}", figures=figures)
        output_parameters = copy.deepcopy(self.output_parameters)
        if result.backend == "quel1":
            delay, word = split_total_delay(final_total)
            output_parameters["capture_delay"].value = delay
            output_parameters["capture_delay_word"].value = word
            del output_parameters["capture_delay_ns"]
        else:
            output_parameters["capture_delay_ns"].value = final_total
            del output_parameters["capture_delay"]
            del output_parameters["capture_delay_word"]
        return PostProcessResult(output_parameters=output_parameters, figures=figures)


_RISE_COLOR = "#d62728"
_FALL_COLOR = "#ff7f0e"
_CENTER_COLOR = "#7f7f7f"


def _figures(result: CaptureDelayRun) -> list[go.Figure]:
    """Return sweep heatmaps and the final capture, most decisive first."""
    figures: list[tuple[str, go.Figure]] = []
    if result.final_check:
        figures.append(("final", _capture_figure(result, result.final_check, "Final capture")))
    if result.fine:
        figures.append(("word_sweep", _sweep_figure(result, result.fine, "capture_delay_word")))
    if result.coarse:
        figures.append(("delay_sweep", _sweep_figure(result, result.coarse, "capture_delay")))
    for role, figure in figures:
        set_figure_role(figure, role)
    return [figure for _, figure in figures]


def _sweep_figure(result: CaptureDelayRun, edges: list[EdgeResult], title: str) -> go.Figure:
    """Plot |IQ| for each delay/word pair with detected edges per target."""
    targets = list(dict.fromkeys(edge.target for edge in edges))
    figure = make_subplots(rows=len(targets), cols=1, subplot_titles=targets)
    for row, target in enumerate(targets, start=1):
        group = sorted(
            (edge for edge in edges if edge.target == target),
            key=lambda edge: edge.waveform.total_delay_ns,
        )
        columns = [edge.waveform.label for edge in group]
        figure.add_trace(
            go.Heatmap(
                x=columns,
                y=group[0].waveform.time_ns,
                z=np.array([np.abs(edge.waveform.iq) for edge in group]).T,
                colorscale="Blues",
                showscale=False,
                hovertemplate="delay %{x}<br>%{y} ns<br>|IQ| %{z:.3g}<extra></extra>",
            ),
            row=row,
            col=1,
        )
        for name, color, values in (
            ("Rise", _RISE_COLOR, [edge.rise_ns for edge in group]),
            ("Fall", _FALL_COLOR, [edge.fall_ns for edge in group]),
        ):
            points = [(x, y) for x, y in zip(columns, values, strict=True) if y is not None]
            figure.add_trace(
                go.Scatter(
                    x=[x for x, _ in points],
                    y=[y for _, y in points],
                    mode="markers",
                    marker={"color": color, "size": 7},
                    name=name,
                    legendgroup=name,
                    showlegend=row == 1,
                ),
                row=row,
                col=1,
            )
        figure.add_hline(
            y=result.center_ns, line_color=_CENTER_COLOR, line_dash="dash", row=row, col=1
        )
        figure.update_xaxes(
            title_text=(
                "capture_delay / word" if result.backend == "quel1" else "capture_delay (ns)"
            ),
            type="category",
            row=row,
            col=1,
        )
        figure.update_yaxes(title_text="Time in capture (ns)", row=row, col=1)
    figure.update_layout(
        title=f"MUX{result.mux} {title} sweep |IQ|",
        height=260 * len(targets) + 120,
        width=700,
    )
    return figure


def _capture_figure(result: CaptureDelayRun, edges: list[EdgeResult], title: str) -> go.Figure:
    """Plot I and Q of one capture per target with detected edges."""
    figure = make_subplots(
        rows=len(edges),
        cols=1,
        subplot_titles=[f"{edge.target} / capture_delay={edge.waveform.label}" for edge in edges],
    )
    for row, edge in enumerate(edges, start=1):
        for name, values in (("I", edge.waveform.iq.real), ("Q", edge.waveform.iq.imag)):
            figure.add_trace(
                go.Scatter(
                    x=edge.waveform.time_ns,
                    y=values,
                    mode="lines",
                    name=name,
                    legendgroup=name,
                    showlegend=row == 1,
                ),
                row=row,
                col=1,
            )
        for value, color in ((edge.rise_ns, _RISE_COLOR), (edge.fall_ns, _FALL_COLOR)):
            if value is not None:
                figure.add_vline(x=value, line_color=color, line_dash="dot", row=row, col=1)
        figure.add_vline(
            x=result.center_ns, line_color=_CENTER_COLOR, line_dash="dash", row=row, col=1
        )
        figure.update_xaxes(title_text="Time (ns)", row=row, col=1)
        figure.update_yaxes(title_text="Signal (arb. units)", row=row, col=1)
    figure.update_layout(
        title=f"MUX{result.mux} {title}",
        height=260 * len(edges) + 120,
        width=700,
    )
    return figure
