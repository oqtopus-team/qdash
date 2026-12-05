import copy
import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Literal, cast

import numpy as np
from qubex.analysis.fitting import fit_sqrt_lorentzian
from qubex.experiment.experiment_constants import DEFAULT_RABI_FREQUENCY
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL
from typing_extensions import override

from qdash.common.units import Unit
from qdash.datamodel.parameter_spec import inputs, outputs
from qdash.datamodel.task import (
    InputParameterSpec,
    OutputParameterSpec,
    RunParameterSpec,
    TaskDocumentation,
    TaskWarning,
)
from qdash.workflow.calibtasks.base import (
    PostProcessResult,
    RunResult,
)
from qdash.workflow.calibtasks.quality_warnings import FLOAT_TOLERANCE, frequency_edge_warning
from qdash.workflow.calibtasks.qubex import params
from qdash.workflow.calibtasks.qubex.base import QubexTask
from qdash.workflow.engine.backend.qubex import QubexBackend
from qdash.workflow.logging_config import run_logger

if TYPE_CHECKING:
    import plotly.graph_objs as go

logger = logging.getLogger(__name__)

MAX_COARSE_CONTROL_AMPLITUDE = 1.0
# A coarse control amplitude at or above this is at the drive ceiling.
SATURATED_CONTROL_AMPLITUDE = 0.99
DEFAULT_RETRY_POWER_OFFSETS_DB = (10.0, 20.0)
DEFAULT_MIN_R2 = 0.5
# Each side's share of the sweep used to fit the linear phase background; together
# the outer 20% of the sweep.
DETREND_EDGE_FRACTION = 0.1
# The detrended fit replaces the raw one only when it improves R² by more than this.
DETREND_MIN_R2_GAIN = 0.05
# A fitted f0 this close to the sweep bounds is pinned by the fit bounds, not measured.
FIT_EDGE_MARGIN_GHZ = 0.003
# Retry amplitudes this close (relative) to one already measured are skipped.
AMPLITUDE_RTOL = 1e-3
LOW_FIT_R2 = "low_fit_r2"
# Run parameters added after snapshots of this task were first recorded.
SNAPSHOT_DEFAULTED_RUN_PARAMETERS = ("retry_power_offsets_db", "min_r2")


@dataclass(frozen=True)
class _AttemptFit:
    """One drive amplitude's measurement with the fit chosen for it."""

    control_amplitude: float
    method: Literal["raw", "detrended"]
    r2: float | None
    f0: float | None
    rabi_rate: float | None
    estimated_amplitude: float | None
    fig: Any
    accepted: bool
    reason: str

    def summary(self) -> dict[str, Any]:
        return {
            "control_amplitude": self.control_amplitude,
            "method": self.method,
            "r2": self.r2,
            "f0": self.f0,
            "rabi_rate": self.rabi_rate,
            "estimated_amplitude": self.estimated_amplitude,
            "accepted": self.accepted,
            "reason": self.reason,
        }


def _finite(value: Any) -> float | None:
    """``value`` as a float when it is a finite number, else None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def retry_amplitudes(seed: float, offsets_db: list[float]) -> list[float]:
    """Drive amplitudes to try: the seed, then each dB offset from it, capped and deduplicated."""
    amplitudes: list[float] = [min(seed, MAX_COARSE_CONTROL_AMPLITUDE)]
    for offset in offsets_db:
        exponent = float(offset) / 20.0
        # Saturate in the log domain so a huge offset caps instead of overflowing 10**x.
        if seed <= 0.0:
            amplitude = amplitudes[0]
        elif exponent >= math.log10(MAX_COARSE_CONTROL_AMPLITUDE / seed):
            amplitude = MAX_COARSE_CONTROL_AMPLITUDE
        else:
            amplitude = seed * float(10.0**exponent)
        if not any(math.isclose(amplitude, tried, rel_tol=AMPLITUDE_RTOL) for tried in amplitudes):
            amplitudes.append(amplitude)
    return amplitudes


def detrended_phases(frequencies: np.ndarray, phases: np.ndarray) -> np.ndarray | None:
    """Phases minus a line fitted to the outer edges of the sweep, or None if too short."""
    count = frequencies.size
    edge = max(round(count * DETREND_EDGE_FRACTION), 2)
    if count != phases.size or 2 * edge >= count:
        return None
    index = np.r_[0:edge, count - edge : count]
    x = frequencies[index]
    y = phases[index]
    mask = np.isfinite(y)
    if np.count_nonzero(mask) < 2:
        return None
    slope, intercept = np.polyfit(x[mask], y[mask], 1)
    return phases - (slope * frequencies + intercept)


class CheckControlAmplitude(QubexTask):
    """Task to estimate the control amplitude.

    Sweeps the drive frequency around the operational control frequency
    (``control_frequency`` ± ``frequency_span``) using the dedicated 1024 ns
    Qubex spectroscopy readout pulse and fits a sqrt-Lorentzian
    to scale the drive amplitude so that the resulting Rabi rate matches
    ``target_rabi_rate``.
    """

    name: str = "CheckControlAmplitude"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Sweeps the drive frequency over ±150 MHz around control_frequency and fits the "
            "phase response to a square-root Lorentzian whose width gives the Rabi rate. It "
            "rescales the drive amplitude to the target Rabi rate (12.5 MHz by default) and "
            "refines coarse_qubit_frequency and coarse_control_amplitude. A fit is accepted "
            "when its R² reaches min_r2 and f0 is clear of the sweep edges; otherwise the "
            "sweep is repeated at higher drive powers (retry_power_offsets_db). When no "
            "attempt is accepted, the input control_frequency and seed amplitude are kept "
            "with a low_fit_r2 warning."
        ),
        when_to_use=(
            "Run it after CheckQubitSpectroscopy to improve the amplitude and frequency seeds "
            "for CheckAdaptiveChevron. The values remain coarse and are not calibrated "
            "control_amplitude or qubit_frequency."
        ),
        prerequisites=(
            (
                "control_frequency (or coarse_qubit_frequency), readout_frequency (or "
                "resonator_frequency), readout_amplitude, and coarse_control_amplitude are "
                "stored, normally by CheckQubitSpectroscopy."
            ),
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        # Coarse f01 from CheckQubitSpectroscopy (5 MHz grid). The sqrt-Lorentzian
        # fit refines this to sub-MHz precision. New workflows pass it through
        # control_frequency; coarse_qubit_frequency remains a legacy fallback.
        params.control_frequency.required(fallback_parameter_names=("coarse_qubit_frequency",)),
        params.readout_frequency.required(fallback_parameter_names=("resonator_frequency",)),
        params.readout_amplitude,
        # Seed drive amplitude. Comes from CheckQubitSpectroscopy and is the
        # threshold amplitude where f01 first appears in the spectroscopy heatmap
        # — NOT a Rabi-rate-derived control_amplitude.
        params.coarse_control_amplitude,
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "simultaneous_drive": RunParameterSpec(
            unit=Unit.au,
            value_type="bool",
            default=True,
            description=(
                "Whether control and readout pulses start together. "
                "False starts readout after the control pulse ends."
            ),
        ),
        "frequency_span": RunParameterSpec(
            unit=Unit.GHz,
            value_type="float",
            default=0.15,
            description="Half-span around control_frequency for the sweep (±span, default ±150 MHz)",
        ),
        "frequency_step": RunParameterSpec(
            unit=Unit.GHz,
            value_type="float",
            default=0.0025,
            description="Frequency step (default 2.5 MHz, ~120 points over ±150 MHz)",
        ),
        "target_rabi_rate": RunParameterSpec(
            unit=Unit.GHz,
            value_type="float",
            default=DEFAULT_RABI_FREQUENCY,
            description="Target Rabi rate used to scale the estimated control amplitude",
        ),
        "retry_power_offsets_db": RunParameterSpec(
            unit=Unit.dB,
            value_type="list",
            default=DEFAULT_RETRY_POWER_OFFSETS_DB,
            description=(
                "Drive-power offsets in dB above coarse_control_amplitude, tried in order "
                "only while no fit passes the acceptance gate. Amplitudes are capped at "
                "1.0 a.u. and repeated amplitudes are skipped. Empty measures once."
            ),
        ),
        "min_r2": RunParameterSpec(
            unit=Unit.none,
            value_type="float",
            default=DEFAULT_MIN_R2,
            description=(
                "Minimum sqrt-Lorentzian fit R² for a result to be accepted. A rejected "
                "result keeps the input control_frequency and the seed amplitude."
            ),
        ),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=8192,
            description=(
                "Number of shots per frequency point. Higher than the usual "
                "CALIBRATION_SHOTS (2048) because this is a 1D scan and the "
                "phase response can still be small near the spectroscopy-derived "
                "seed amplitude — extra averaging is needed to get the signal "
                "above the noise floor for a stable sqrt-Lorentzian fit."
            ),
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=DEFAULT_INTERVAL,
            description="Shot interval",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.coarse_control_amplitude.with_description(
            "Refined coarse drive-amplitude seed for downstream chevron tasks. "
            "Still a coarse calibration value, but improved over the spectroscopy seed "
            "and capped at 1.0 a.u."
        ),
        params.coarse_qubit_frequency.publish(
            "coarse_qubit_frequency", "control_frequency"
        ).with_description(
            "Refined f01 estimate from the bounded sqrt-Lorentzian fit "
            "(better than the spectroscopy 5 MHz grid, but still NOT a "
            "calibrated qubit_frequency — that comes from CheckAdaptiveChevron's "
            "Rabi-detuning fit)."
        ),
    )

    def _build_frequency_range(self, qubit_frequency: float) -> Any:
        span = float(self.run_parameters["frequency_span"].get_value())
        step = float(self.run_parameters["frequency_step"].get_value())
        return np.arange(qubit_frequency - span, qubit_frequency + span, step)

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        """Process the results of the task."""
        label = self.get_qubit_label(backend, qid)
        result = run_result.raw_result[label]

        estimated_amplitude = result.get("estimated_amplitude")
        rabi_rate = result.get("rabi_rate")
        f0 = result.get("f0")
        r2 = result.get("r2")
        # Results recorded before the acceptance gate carry no verdict and stay accepted.
        fit_accepted = bool(result.get("fit_accepted", True))
        fig = cast("go.Figure | None", result.get("fig"))

        figures: list[go.Figure] = []
        if fig is not None:
            figures.append(fig)

        output_params_copy = copy.deepcopy(self.output_parameters)
        coarse_input_param = self.input_parameters["coarse_control_amplitude"]
        coarse_floor = (
            float(coarse_input_param.value) if coarse_input_param.value is not None else None
        )
        control_frequency_param = self.input_parameters["control_frequency"]
        coarse_frequency = (
            float(control_frequency_param.value)
            if control_frequency_param.value is not None
            else None
        )
        if fit_accepted and estimated_amplitude is not None:
            calibrated_amplitude = float(estimated_amplitude)
            if coarse_floor is not None and calibrated_amplitude < coarse_floor:
                run_logger(logger).info(
                    f"Estimated control amplitude for qid={qid} was below "
                    f"coarse_control_amplitude; using floor {coarse_floor:.6f} a.u. "
                    f"instead of {calibrated_amplitude:.6f} a.u."
                )
                calibrated_amplitude = coarse_floor
            if calibrated_amplitude > MAX_COARSE_CONTROL_AMPLITUDE:
                run_logger(logger).info(
                    f"Estimated coarse control amplitude for qid={qid} exceeded "
                    f"{MAX_COARSE_CONTROL_AMPLITUDE:.1f} a.u.; using cap instead of "
                    f"{calibrated_amplitude:.6f} a.u."
                )
                calibrated_amplitude = MAX_COARSE_CONTROL_AMPLITUDE
            output_params_copy["coarse_control_amplitude"].value = calibrated_amplitude
            rabi_rate_msg = (
                f", rabi_rate={float(rabi_rate) * 1e3:.3f} MHz" if rabi_rate is not None else ""
            )
            run_logger(logger).info(
                f"Estimated coarse control amplitude for qid={qid}: "
                f"{calibrated_amplitude:.6f} a.u.{rabi_rate_msg}"
            )
        else:
            reason = (
                "sqrt-Lorentzian fit did not converge"
                if fit_accepted
                else "no sqrt-Lorentzian fit passed the acceptance gate"
            )
            run_logger(logger).warning(
                f"Failed to estimate control amplitude for qid={qid}: "
                f"{reason}; propagating spectroscopy coarse values"
            )
            if coarse_floor is not None:
                output_params_copy["coarse_control_amplitude"].value = min(
                    coarse_floor, MAX_COARSE_CONTROL_AMPLITUDE
                )
            if coarse_frequency is not None:
                output_params_copy["coarse_qubit_frequency"].value = coarse_frequency

        # Refine coarse_qubit_frequency from the bounded sqrt-Lorentzian fit center.
        # The fit's f0 is constrained to [sweep_min, sweep_max] (see
        # qubex/analysis/fitting.py:1318-1322), so we never extrapolate outside
        # the sweep — unlike fit_detuned_rabi.
        if fit_accepted and f0 is not None:
            output_params_copy["coarse_qubit_frequency"].value = float(f0)
            r2_msg = f", R²={float(r2):.3f}" if r2 is not None else ""
            run_logger(logger).info(
                f"Refined coarse_qubit_frequency for qid={qid}: {float(f0):.6f} GHz{r2_msg}"
            )

        for value in output_params_copy.values():
            value.execution_id = execution_id

        amplitude = output_params_copy["coarse_control_amplitude"].value
        warnings = self._quality_warnings(
            None if amplitude is None else float(amplitude),
            None if f0 is None or not fit_accepted else float(f0),
            coarse_frequency,
        )
        if not fit_accepted:
            warnings.insert(0, self._rejected_fit_warning(result))
        return PostProcessResult(
            output_parameters=output_params_copy,
            figures=figures,
            warnings=warnings,
        )

    def _rejected_fit_warning(self, result: Mapping[str, Any]) -> TaskWarning:
        """Why no attempt was accepted, naming the best observed R²."""
        attempts = result.get("attempts") or []
        min_r2 = _finite(result.get("min_r2"))
        best_r2 = _finite(result.get("r2"))
        best = "no converged fit" if best_r2 is None else f"best R²={best_r2:.3f}"
        amplitude = _finite(result.get("control_amplitude"))
        at = "" if amplitude is None else f" at control_amplitude={amplitude:.6g}"
        gate = "" if min_r2 is None else f" (min R²={min_r2:g})"
        reason = result.get("fit_reason")
        detail = f"; {reason}" if reason else ""
        return TaskWarning(
            code=LOW_FIT_R2,
            message=(
                f"No sqrt-Lorentzian fit accepted over {len(attempts)} drive amplitude(s){gate}: "
                f"{best}{at}{detail}; kept the input control_frequency"
            ),
        )

    def _quality_warnings(
        self,
        amplitude: float | None,
        fitted_frequency: float | None,
        control_frequency: float | None,
    ) -> list[TaskWarning]:
        """Borderline signals on an accepted result: a saturated drive, or a fit at the sweep edge."""
        warnings: list[TaskWarning] = []
        if amplitude is not None and amplitude >= SATURATED_CONTROL_AMPLITUDE - FLOAT_TOLERANCE:
            warnings.append(
                TaskWarning(
                    code="amplitude_saturated",
                    message=(
                        f"coarse_control_amplitude={amplitude:.6g} "
                        f"(>= {SATURATED_CONTROL_AMPLITUDE})"
                    ),
                )
            )
        if fitted_frequency is not None and control_frequency is not None:
            sweep = self._build_frequency_range(control_frequency)
            if len(sweep) > 0:
                edge = frequency_edge_warning(
                    fitted_frequency, float(sweep[0]), float(sweep[-1]), range_name="sweep"
                )
                if edge is not None:
                    warnings.append(edge)
        return warnings

    def _run_value(self, name: str) -> Any:
        """A run parameter's value, or its declared default when the snapshot lacks it."""
        parameter = self.run_parameters.get(name)
        if parameter is None:
            parameter = self.run_spec[name].create_model()
        return None if parameter.value is None else parameter.get_value()

    @override
    def resolve_run_parameters(self, backend: QubexBackend, qid: str) -> None:
        """Restore run parameters that snapshots recorded before they existed lack."""
        super().resolve_run_parameters(backend, qid)
        for name in SNAPSHOT_DEFAULTED_RUN_PARAMETERS:
            if name not in self.run_parameters:
                self.run_parameters[name] = self.run_spec[name].create_model()

    def _evaluate_attempt(
        self,
        measured: Mapping[str, Any],
        amplitude: float,
        sweep: np.ndarray,
        target_rabi_rate: float,
        min_r2: float,
        label: str,
    ) -> _AttemptFit:
        """Pick the raw or edge-detrended fit of one measurement and gate it.

        A fit that passes the gate always wins over one that fails it, so a
        better-R² detrended fit pinned at the sweep edge never replaces a passing
        raw fit. Between two passing or two failing fits, the detrended one wins
        only when it improves R² by at least ``DETREND_MIN_R2_GAIN``.
        """
        raw_r2 = _finite(measured.get("r2"))
        raw_f0 = _finite(measured.get("f0"))
        raw_estimated = _finite(measured.get("estimated_amplitude"))
        raw = _AttemptFit(
            control_amplitude=amplitude,
            method="raw",
            r2=raw_r2,
            f0=raw_f0,
            rabi_rate=_finite(measured.get("rabi_rate")),
            estimated_amplitude=raw_estimated,
            fig=measured.get("fig"),
            **self._verdict(raw_r2, raw_f0, raw_estimated, sweep, min_r2),
        )

        detrended = self._detrended_fit(measured, amplitude, target_rabi_rate, label)
        if detrended is None:
            return raw
        d_r2, d_f0, d_rabi, d_estimated, d_fig = detrended
        candidate = _AttemptFit(
            control_amplitude=amplitude,
            method="detrended",
            r2=d_r2,
            f0=d_f0,
            rabi_rate=d_rabi,
            estimated_amplitude=d_estimated,
            fig=d_fig if d_fig is not None else raw.fig,
            **self._verdict(d_r2, d_f0, d_estimated, sweep, min_r2),
        )
        if candidate.accepted != raw.accepted:
            return candidate if candidate.accepted else raw
        if raw.r2 is None or d_r2 >= raw.r2 + DETREND_MIN_R2_GAIN:
            return candidate
        return raw

    @classmethod
    def _verdict(
        cls,
        r2: float | None,
        f0: float | None,
        estimated_amplitude: float | None,
        sweep: np.ndarray,
        min_r2: float,
    ) -> dict[str, Any]:
        """The ``accepted`` and ``reason`` fields of an attempt fit."""
        reason = cls._rejection_reason(r2, f0, estimated_amplitude, sweep, min_r2)
        return {"accepted": reason is None, "reason": reason or "passed"}

    @staticmethod
    def _detrended_fit(
        measured: Mapping[str, Any], amplitude: float, target_rabi_rate: float, label: str
    ) -> tuple[float, float | None, float | None, float | None, Any] | None:
        """Refit the unwrapped phase after removing a line fitted to the sweep edges.

        A sloped phase background tilts the raw sqrt-Lorentzian fit; removing it
        recovers resonances the raw fit misses. Returns ``(r2, f0, rabi_rate,
        estimated_amplitude, figure)``, or None without raw sweep data or a fit.
        """
        frequencies = measured.get("frequency_range")
        phases = measured.get("phases")
        if frequencies is None or phases is None:
            return None
        x = np.asarray(frequencies, dtype=float).ravel()
        y = np.asarray(phases, dtype=float).ravel()
        corrected = detrended_phases(x, y)
        if corrected is None:
            return None
        try:
            fit = fit_sqrt_lorentzian(
                x, corrected, plot=False, target=label, title="Qubit resonance fit (detrended)"
            )
        except (RuntimeError, ValueError):
            return None
        r2 = _finite(fit.get("r2"))
        if r2 is None:
            return None
        rabi_rate = _finite(fit.get("Omega"))
        estimated = (
            target_rabi_rate / rabi_rate * amplitude
            if rabi_rate is not None and rabi_rate > 0.0
            else None
        )
        return r2, _finite(fit.get("f0")), rabi_rate, _finite(estimated), fit.figure

    @staticmethod
    def _rejection_reason(
        r2: float | None,
        f0: float | None,
        estimated_amplitude: float | None,
        sweep: np.ndarray,
        min_r2: float,
    ) -> str | None:
        """Why a fit fails the acceptance gate, or None when it passes."""
        if r2 is None:
            return "fit did not converge"
        if r2 < min_r2:
            return f"R²={r2:.3f} < {min_r2:g}"
        if f0 is None:
            return "f0 is not finite"
        if len(sweep) > 0 and (
            f0 - float(sweep[0]) < FIT_EDGE_MARGIN_GHZ
            or float(sweep[-1]) - f0 < FIT_EDGE_MARGIN_GHZ
        ):
            return f"f0={f0:.6f} GHz is within {FIT_EDGE_MARGIN_GHZ * 1e3:g} MHz of the sweep edge"
        if estimated_amplitude is None:
            return "estimated amplitude is not finite"
        return None

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        """Run the task."""
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        resonator_label = self.get_resonator_label(backend, qid)

        control_frequency_param = self.input_parameters["control_frequency"]
        readout_freq_param = self.input_parameters["readout_frequency"]
        seed_amp_param = self.input_parameters["coarse_control_amplitude"]
        if control_frequency_param is None or control_frequency_param.value is None:
            raise ValueError("control_frequency input parameter is required")
        if readout_freq_param is None or readout_freq_param.value is None:
            raise ValueError("readout_frequency input parameter is required")
        if seed_amp_param is None or seed_amp_param.value is None:
            raise ValueError("coarse_control_amplitude input parameter is required")

        control_frequency = float(control_frequency_param.value)
        readout_frequency = float(readout_freq_param.value)
        readout_amplitude = self._get_readout_amplitude_value()
        coarse_control_amplitude = float(seed_amp_param.value)
        frequency_range = self._build_frequency_range(control_frequency)

        run_logger(logger).info(
            f"[run] CheckControlAmplitude params for {label}: "
            f"control_frequency={control_frequency:.6f} GHz, "
            f"sweep=[{frequency_range[0]:.6f}, {frequency_range[-1]:.6f}] GHz "
            f"({len(frequency_range)} points), "
            f"coarse_control_amplitude={coarse_control_amplitude:.6f}, "
            f"readout_frequency={readout_frequency:.6f} GHz, "
            f"readout_amplitude={readout_amplitude:.6f}"
        )

        target_rabi_rate = float(self._run_value("target_rabi_rate"))
        min_r2 = float(self._run_value("min_r2"))
        offsets = self._run_value("retry_power_offsets_db")
        amplitudes = retry_amplitudes(
            coarse_control_amplitude, [] if offsets is None else list(offsets)
        )

        # `measure_qubit_resonance` does not accept readout_frequency, so we
        # apply it via the modified_frequencies context manager.
        # Note: we use measure_qubit_resonance (not the deprecated
        # estimate_control_amplitude) because it applies np.unwrap to the
        # phases before fitting — the deprecated version fits raw phases that
        # wrap at ±π near resonance, which makes fit_sqrt_lorentzian unstable
        # (e.g. R²≈0 with nonsensical Omega).
        attempts: list[tuple[Mapping[str, Any], _AttemptFit]] = []
        with self._modified_qubit_readout_frequencies(
            exp,
            qubit_label=label,
            resonator_label=resonator_label,
            frequency_overrides={label: control_frequency, resonator_label: readout_frequency},
        ):
            for amplitude in amplitudes:
                measured = exp.measure_qubit_resonance(
                    label,
                    simultaneous_drive=self.run_parameters["simultaneous_drive"].get_value(),
                    frequency_range=frequency_range,
                    control_amplitude=amplitude,
                    readout_amplitude=readout_amplitude,
                    target_rabi_rate=target_rabi_rate,
                    n_shots=int(self.run_parameters["shots"].get_value()),
                    shot_interval=float(self.run_parameters["interval"].get_value()),
                )
                fit = self._evaluate_attempt(
                    measured, amplitude, frequency_range, target_rabi_rate, min_r2, label
                )
                attempts.append((measured, fit))
                run_logger(logger).info(
                    f"[run] CheckControlAmplitude attempt for {label}: "
                    f"control_amplitude={amplitude:.6g}, method={fit.method}, "
                    f"R²={'n/a' if fit.r2 is None else f'{fit.r2:.3f}'}, "
                    f"{'accepted' if fit.accepted else 'rejected'} ({fit.reason})"
                )
                if fit.accepted:
                    break

        measured, chosen = next(
            ((m, f) for m, f in attempts if f.accepted),
            max(attempts, key=lambda pair: -math.inf if pair[1].r2 is None else pair[1].r2),
        )
        result = dict(measured)
        result.update(
            {
                "estimated_amplitude": chosen.estimated_amplitude,
                "rabi_rate": chosen.rabi_rate,
                "f0": chosen.f0,
                "r2": chosen.r2,
                "fig": chosen.fig,
                "control_amplitude": chosen.control_amplitude,
                "fit_method": chosen.method,
                "fit_accepted": chosen.accepted,
                "fit_reason": chosen.reason,
                "min_r2": min_r2,
                "attempts": [fit.summary() for _, fit in attempts],
            }
        )

        self.save_calibration(backend)
        return RunResult(raw_result={label: result})
