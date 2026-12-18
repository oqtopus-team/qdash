import math
import warnings
from collections.abc import Mapping
from typing import Any, ClassVar

import numpy as np
from qubex.experiment.experiment_constants import CALIBRATION_SHOTS
from qubex.experiment.models.result import Result
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL
from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    ProgressPlan,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
    inputs,
    outputs,
)
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks import params
from qdash_qubex.tasks._runtime.figures import build_figures, missing_figures_warning
from qdash_qubex.tasks._runtime.raw_data import scan_raw_data
from qdash_qubex.tasks._runtime.validation import (
    finite_value_error,
    first_validation_error,
)
from qdash_qubex.tasks.base import (
    QubexTask,
    readout_duration_run_parameter,
    required_rabi_normalization_inputs,
)
from qdash_qubex.tasks.two_qubit.cr_controls import (
    DEFAULT_ADIABATIC_SAFE_FACTOR,
    DEFAULT_MAX_AMPLITUDE,
    copy_cr_entry,
    cr_pair_label,
    exceeds,
    finite_number,
    put_back_cr_entry,
    require_fresh_cr_entry,
    resolve_bound,
    validate_ramptime,
)

# Rough scan the task runs for a fixed duration without an explicit amplitude_range. It
# mirrors the Qubex rough stage (20 points from 0 to twice the input CR amplitude, then
# 50 points from 0.8 to 1.2 times the rough root) without the Qubex duration retry.
_ROUGH_POINTS = 20
_ROUGH_SPAN = 2.0
_FINE_POINTS = 50
_FINE_LOWER = 0.8
_FINE_UPPER = 1.2
# Qubex fits a degree-3 polynomial to each amplitude scan.
_MIN_SCAN_POINTS = 4

_CR_OUTPUT_NAMES = (
    "cr_duration",
    "cr_amplitude",
    "cr_phase",
    "cr_beta",
    "cancel_amplitude",
    "cancel_phase",
    "cancel_beta",
    "rotary_amplitude",
    "zx_rotation_rate",
    "zx90_gate_time",
    "cr_ramptime",
)


_FIT_FIGURE_KEYS = ("n1", "n3", "fig")
"""Figures of the final ``calibrate_zx90`` fit, in the order they are published."""


def _payload_figure(payload: object, *path: str) -> Any:
    """Return a fit figure from a qubex ``calibrate_zx90`` result, or None when it has none.

    ``path`` names the nested payloads to descend first, e.g. ``"n1"``. Qubex deprecates
    the ``"fig"`` payload key in favor of ``Result.figure``, but its own
    ``calibrate_zx90`` still sets only the payload key, so fall back to it quietly. A
    missing figure never fails the run: the calibration note is decided without it.
    """
    for key in path:
        payload = payload.get(key) if isinstance(payload, Mapping) else None
    if isinstance(payload, Result) and payload.figure is not None:
        return payload.figure
    if not isinstance(payload, Mapping):
        return None
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore", message="Accessing legacy figure payload key", category=DeprecationWarning
        )
        return payload.get("fig")


def _scan_signals(payload: object, stage: str) -> list[tuple[str, Any, Any]]:
    """Return ``(name, amplitude_range, signal)`` of each repetition count in a scan.

    Qubex ``calibrate_zx90`` measures the amplitude sweep with one and with three
    repetitions (``n1``, ``n3``); the fitted signal is their difference. Only plain
    lookups run here, so collecting the signals cannot fail the run.
    """
    data = payload.data if isinstance(payload, Result) else payload
    if not isinstance(data, Mapping):
        return []
    amplitudes = data.get("amplitude_range")
    scans: list[tuple[str, Any, Any]] = []
    for key in ("n1", "n3"):
        nested = data.get(key)
        if isinstance(nested, Mapping) and nested.get("signal") is not None:
            scans.append((f"{stage}_{key}", amplitudes, nested["signal"]))
    return scans


class CreateZX90(QubexTask):
    """Task to create ZX90 gate.

    Qubex ``calibrate_zx90`` scans the CR amplitude at a CR duration and fits the root.
    Without ``duration`` and ``amplitude_range`` Qubex starts from the input
    ``cr_duration`` and lengthens it once when its rough scan finds no root. With
    ``duration`` the task runs the rough scan itself at that duration and fails when no
    root is found, so the duration is never lengthened.

    The accepted amplitude must be the fitted root Qubex reports, inside the scanned
    range, and at or below the approved cap ``min(max_amplitude,
    amplitude(adiabatic_safe_factor * |f_control - f_target|))``. When the final fit has
    no root Qubex stores 1.0; the task rejects that result from the missing root, puts
    the pair's Qubex CR note entry back, and does not save the note file.
    """

    name: str = "CreateZX90"
    task_type: str = "coupling"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Builds an echoed CR ZX90 gate with a DRAG pi echo on the control qubit, calibrates"
            " its CR amplitude by sweeping and fitting the target response, and writes the CR "
            "parameters plus zx90_gate_time."
        ),
        when_to_use=(
            "Run it after CheckCrossResonance. CheckZX90, the Bell tasks, "
            "ZX90InterleavedRandomizedBenchmarkingV2, and Check2QGateCoherenceLimit use its "
            "result."
        ),
        prerequisites=(
            (
                "The coupling qid is control-target; control-qubit and target-qubit inputs are "
                "read from each qubit's stored calibration."
            ),
            (
                "DRAG half-pi pulses (CreateDRAGHPIPulse) on both qubits and a DRAG pi pulse "
                "(CreateDRAGPIPulse) on the control qubit."
            ),
            (
                "CR parameters (cr_*, cancel_*, rotary_amplitude, zx_rotation_rate, "
                "cr_ramptime) stored by CheckCrossResonance."
            ),
        ),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=CALIBRATION_SHOTS,
            description="Number of shots",
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=DEFAULT_INTERVAL,
            description="Time interval",
        ),
        "duration": RunParameterSpec(
            unit=Unit.ns,
            value_type="float",
            default=None,
            description=(
                "Fixed CR duration. The amplitude is fitted at this duration only; the task "
                "fails instead of lengthening it. Unset keeps the Qubex duration behavior."
            ),
        ),
        "ramptime": RunParameterSpec(
            unit=Unit.ns,
            value_type="float",
            default=None,
            description="CR ramp time. Unset uses the input cr_ramptime.",
        ),
        "amplitude_range": RunParameterSpec(
            unit=Unit.au,
            value_type="np.linspace",
            default=None,
            description=(
                "CR amplitude scan as (start, stop, num). Skips the rough scan and its "
                "duration retry. Unset derives the scan from the input cr_amplitude."
            ),
        ),
        "adiabatic_safe_factor": RunParameterSpec(
            unit=Unit.au,
            value_type="float",
            default=None,
            description=(
                "Safety factor for the adiabatic amplitude cap. Unset inherits "
                "cr_adiabatic_safe_factor from CheckCrossResonance, else 0.75. A looser "
                "value than the inherited one is rejected."
            ),
        ),
        "max_amplitude": RunParameterSpec(
            unit=Unit.au,
            value_type="float",
            default=None,
            description=(
                "Maximum CR amplitude. Unset inherits cr_max_amplitude from "
                "CheckCrossResonance, else 1.0. A looser value than the inherited one is "
                "rejected."
            ),
        ),
        "rotary_multiple": RunParameterSpec(
            unit=Unit.au,
            value_type="float",
            default=None,
            description=(
                "Rotary tone Rabi rate as a multiple of the ZX rate. Unset uses the Qubex "
                "default (9)."
            ),
        ),
        "duration_buffer": RunParameterSpec(
            unit=Unit.au,
            value_type="float",
            default=None,
            description=(
                "Factor Qubex applies when it derives the duration (input cr_duration is 0) "
                "or lengthens it on retry. Unset uses the Qubex default (1.05)."
            ),
        ),
    }

    # Input parameters from control and target qubits
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        # CR parameters (from CheckCrossResonance)
        params.cr_duration.role("coupling"),
        params.cr_amplitude.role("control"),
        params.cr_phase.role("control"),
        params.cr_beta.role("control"),
        params.cancel_amplitude.role("target"),
        params.cancel_phase.role("target"),
        params.cancel_beta.role("target"),
        params.rotary_amplitude.role("control"),
        params.zx_rotation_rate.role("coupling"),
        params.cr_ramptime.role("coupling"),
        # Bounds approved by CheckCrossResonance; absent for pairs characterized before
        # CheckCrossResonance recorded them.
        params.cr_max_amplitude.role("coupling").optional(),
        params.cr_adiabatic_safe_factor.role("coupling").optional(),
        # Control/target RabiParams calibrate ZX90 and normalize IQ; validate both contexts.
        **required_rabi_normalization_inputs(prefix="control_", qid_role="control"),
        **required_rabi_normalization_inputs(prefix="target_", qid_role="target"),
        # Control qubit parameters
        control_qubit_frequency=params.control_frequency.role("control").or_default(
            0, fallback_parameter_names=("qubit_frequency",)
        ),
        control_drag_hpi_amplitude=params.drag_hpi_amplitude.role("control"),
        control_drag_hpi_duration=params.drag_hpi_duration.role("control").required(
            parameter_aliases=("drag_hpi_length",)
        ),
        control_drag_hpi_beta=params.drag_hpi_beta.role("control"),
        control_drag_pi_amplitude=params.drag_pi_amplitude.role("control"),
        control_drag_pi_duration=params.drag_pi_duration.role("control").required(
            parameter_aliases=("drag_pi_length",)
        ),
        control_drag_pi_beta=params.drag_pi_beta.role("control"),
        control_readout_frequency=params.readout_frequency.role("control").or_default(
            0, fallback_parameter_names=("resonator_frequency",)
        ),
        control_readout_amplitude=params.readout_amplitude.role("control").or_default(0),
        # Target qubit parameters
        target_qubit_frequency=params.control_frequency.role("target").or_default(
            0, fallback_parameter_names=("qubit_frequency",)
        ),
        target_readout_frequency=params.readout_frequency.role("target").or_default(
            0, fallback_parameter_names=("resonator_frequency",)
        ),
        target_readout_amplitude=params.readout_amplitude.role("target").or_default(0),
    )

    # Output parameters with qid_role specifying where each is stored
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.cr_duration.role("coupling"),
        params.cr_amplitude.role("control"),
        params.cr_phase.role("control"),
        params.cr_beta.role("control"),
        params.cancel_amplitude.role("target"),
        params.cancel_phase.role("target"),
        params.cancel_beta.role("target"),
        params.rotary_amplitude.role("control"),
        params.zx_rotation_rate.role("coupling"),
        params.zx90_gate_time.role("coupling"),
        params.cr_ramptime.role("coupling"),
    )

    def get_progress_plan(self) -> ProgressPlan:
        """Return the progress range emitted by Qubex ZX90 calibration."""
        return ProgressPlan(3, 4)

    @override
    def extract_raw_data(self, run_result: RunResult) -> list[Any]:
        """Return each measured amplitude scan for saving before postprocess."""
        result = run_result.raw_result
        artifacts = (
            scan_raw_data(
                result["label"],
                signal,
                {"amplitude_range": amplitudes},
                source_type=f"qubex.calibrate_zx90.{name}",
            )
            for name, amplitudes, signal in result.get("scans", [])
        )
        return [artifact for artifact in artifacts if artifact is not None]

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        """Check the stored fit, build the gate, and publish or put the CR entry back.

        These checks run here, after the executor saved the measured scans, so a failed
        check fails the task without losing the measurement. Any failure, including one
        raised here, puts the pair's CR note entry back to the one the run started from.
        """
        result = run_result.raw_result
        if result.get("error") is not None:
            # The rough scan found no amplitude to measure at; the note was not changed.
            raise result["error"]
        exp = self.get_experiment(backend)
        try:
            return self._publish(backend, exp, execution_id, result, qid)
        except BaseException:
            put_back_cr_entry(exp.calib_note, result["label"], result["previous_cr_entry"])
            raise

    def _fit_values(self, exp: Any, result: dict[str, Any]) -> dict[str, Any]:
        """Return the output values of the stored fit, with its rejection reason or None."""
        label = result["label"]
        raw_result = result["qubex_result"]
        kwargs = result["kwargs"]
        fit_result = require_fresh_cr_entry(
            result["previous_cr_entry"], exp.calib_note.get_cr_param(label), label
        )
        root = self._fit_root(raw_result, "final")
        scanned = np.asarray(raw_result["amplitude_range"], dtype=float)
        rejection = self._rejection(label, root, scanned, result["cap"], fit_result, kwargs)
        zx90_gate_time = math.nan
        if rejection is None:
            control, target = result["control"], result["target"]
            zx90 = exp.zx90(
                control_qubit=control,
                target_qubit=target,
                x180=kwargs["x180"],
                cr_duration=float(fit_result["duration"]),
                cr_ramptime=float(fit_result["ramptime"]),
                cr_amplitude=float(fit_result["cr_amplitude"]),
                cr_phase=float(fit_result["cr_phase"]),
                cr_beta=float(fit_result["cr_beta"]),
                cancel_amplitude=float(fit_result["cancel_amplitude"]),
                cancel_phase=float(fit_result["cancel_phase"]),
                cancel_beta=float(fit_result["cancel_beta"]),
                rotary_amplitude=float(fit_result["rotary_amplitude"]),
            )
            zx90_gate_time = zx90.duration
        return {
            "cr_duration": fit_result["duration"],
            "cr_amplitude": fit_result["cr_amplitude"],
            "cr_phase": fit_result["cr_phase"],
            "cr_beta": fit_result["cr_beta"],
            "cancel_amplitude": fit_result["cancel_amplitude"],
            "cancel_phase": fit_result["cancel_phase"],
            "cancel_beta": fit_result["cancel_beta"],
            "rotary_amplitude": fit_result["rotary_amplitude"],
            "zx_rotation_rate": fit_result["zx_rotation_rate"],
            "cr_ramptime": fit_result["ramptime"],
            "zx90_gate_time": zx90_gate_time,
            "rejection": rejection,
        }

    def _publish(
        self,
        backend: QubexBackend,
        exp: Any,
        execution_id: str,
        result: dict[str, Any],
        qid: str,
    ) -> PostProcessResult:
        values = self._fit_values(exp, result)
        for name in _CR_OUTPUT_NAMES:
            self.output_parameters[name].value = values[name]
        output_parameters = self.attach_execution_id(execution_id)
        nonnegative = {"cr_duration", "zx90_gate_time"}
        validation_error = first_validation_error(
            values["rejection"],
            *(
                finite_value_error(
                    self.output_parameters[name].value,
                    f"CreateZX90 {name} for {qid}",
                    minimum=0.0 if name in nonnegative else None,
                )
                for name in _CR_OUTPUT_NAMES
            ),
        )
        if validation_error is None:
            self.save_calibration(backend)
        else:
            # Keep the rejected fit out of the Qubex note before the executor records it.
            put_back_cr_entry(exp.calib_note, result["label"], result["previous_cr_entry"])
        # Collected after the note decision so a missing figure cannot skip it.
        figures, figure_warnings = build_figures(
            lambda: [
                *result["rough_figures"],
                *(result[key] for key in _FIT_FIGURE_KEYS if result.get(key) is not None),
            ],
            task_name=self.name,
            qid=qid,
        )
        missing = [key for key in _FIT_FIGURE_KEYS if result.get(key) is None]
        if missing and not figure_warnings:
            figure_warnings.append(missing_figures_warning(self.name, qid, missing))
        return PostProcessResult(
            output_parameters=output_parameters,
            figures=figures,
            raw_data=[],
            validation_error=validation_error,
            warnings=figure_warnings,
        )

    def _input_value(self, name: str) -> Any:
        parameter = self.input_parameters.get(name)
        return None if parameter is None else parameter.value

    def _amplitude_range(self) -> tuple[float, float, int] | None:
        raw = self.run_parameters["amplitude_range"].value
        if raw is None:
            return None
        if not isinstance(raw, (list, tuple)) or len(raw) != 3:
            raise ValueError(f"amplitude_range must be (start, stop, num), got {raw!r}")
        start = finite_number(raw[0], "amplitude_range start")
        stop = finite_number(raw[1], "amplitude_range stop")
        num = finite_number(raw[2], "amplitude_range num")
        if num != int(num) or num < _MIN_SCAN_POINTS:
            raise ValueError(
                f"amplitude_range num must be an integer of at least {_MIN_SCAN_POINTS}, "
                f"got {raw[2]!r}"
            )
        if start < 0 or stop <= start:
            raise ValueError(f"amplitude_range must satisfy 0 <= start < stop, got {raw!r}")
        return start, stop, int(num)

    def _qubex_kwargs(self) -> dict[str, Any]:
        """Validate the run controls and return the calibrate_zx90 keyword arguments.

        Every check runs before any acquisition.
        """
        run = self.run_parameters
        kwargs: dict[str, Any] = {}
        if run["duration"].value is not None:
            duration = finite_number(run["duration"].value, "duration")
            if duration <= 0:
                raise ValueError(f"duration must be positive (ns), got {duration}")
            kwargs["duration"] = duration
        if run["ramptime"].value is not None:
            kwargs["ramptime"] = validate_ramptime(run["ramptime"].value)
        else:
            kwargs["ramptime"] = validate_ramptime(
                self._input_value("cr_ramptime"), "input cr_ramptime"
            )
        input_duration = finite_number(self._input_value("cr_duration"), "input cr_duration")
        if input_duration < 0:
            raise ValueError(f"input cr_duration must not be negative, got {input_duration}")
        duration = kwargs.get("duration", input_duration)
        # An input cr_duration of 0 lets Qubex derive a duration that includes the ramps.
        if duration > 0 and 2 * kwargs["ramptime"] > duration:
            raise ValueError(
                f"CR duration {duration} ns must be at least 2 * ramptime "
                f"({2 * kwargs['ramptime']} ns)"
            )
        kwargs["adiabatic_safe_factor"] = resolve_bound(
            run["adiabatic_safe_factor"].value,
            self._input_value("cr_adiabatic_safe_factor"),
            "adiabatic_safe_factor",
            DEFAULT_ADIABATIC_SAFE_FACTOR,
        )
        kwargs["max_amplitude"] = resolve_bound(
            run["max_amplitude"].value,
            self._input_value("cr_max_amplitude"),
            "max_amplitude",
            DEFAULT_MAX_AMPLITUDE,
        )
        if run["rotary_multiple"].value is not None:
            rotary_multiple = finite_number(run["rotary_multiple"].value, "rotary_multiple")
            if rotary_multiple <= 0:
                raise ValueError(f"rotary_multiple must be positive, got {rotary_multiple}")
            kwargs["rotary_multiple"] = rotary_multiple
        if run["duration_buffer"].value is not None:
            duration_buffer = finite_number(run["duration_buffer"].value, "duration_buffer")
            if duration_buffer < 1:
                raise ValueError(f"duration_buffer must be at least 1, got {duration_buffer}")
            kwargs["duration_buffer"] = duration_buffer
        return kwargs

    @staticmethod
    def _fit_root(payload: Any, what: str) -> float:
        """Return the polynomial-fit root Qubex reported, NaN when it found none."""
        try:
            root = payload["root"]
        except (KeyError, TypeError) as exc:
            raise RuntimeError(
                f"The Qubex calibrate_zx90 result has no {what} root, so the fit cannot be verified"
            ) from exc
        return math.nan if root is None else float(root)

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        kwargs = self._qubex_kwargs()
        explicit_range = self._amplitude_range()
        cr_amplitude = finite_number(self._input_value("cr_amplitude"), "input cr_amplitude")
        if cr_amplitude <= 0:
            raise ValueError(f"input cr_amplitude must be positive, got {cr_amplitude}")
        exp = self.get_experiment(backend)
        control, target = (
            exp.get_qubit_label(int(q)) for q in qid.split("-")
        )  # e.g., "0-1" → "Q00","Q01"
        label = cr_pair_label(exp, qid)  # e.g., "Q00-Q01"
        # Same cap as the Qubex scan clip.
        f_delta = abs(float(exp.qubits[target].frequency) - float(exp.qubits[control].frequency))
        adiabatic_cap = finite_number(
            exp.calc_control_amplitude(control, kwargs["adiabatic_safe_factor"] * f_delta),
            "adiabatic CR amplitude cap",
        )
        cap = min(max(adiabatic_cap, 0.0), kwargs["max_amplitude"])
        if cap <= 0:
            raise ValueError(f"The approved CR amplitude cap for {label} is {cap}")
        if explicit_range is not None and exceeds(explicit_range[1], cap):
            raise ValueError(
                f"amplitude_range stop {explicit_range[1]} exceeds the approved CR amplitude "
                f"cap {cap} for {label}"
            )
        x180 = {control: exp.drag_pi_pulse[control]}
        kwargs.update(
            x180=x180,
            n_shots=self.run_parameters["shots"].get_value(),
            shot_interval=self.run_parameters["interval"].get_value(),
        )

        rough_figures: list[Any] = []
        scans: list[tuple[str, Any, Any]] = []
        result: dict[str, Any] = {
            "label": label,
            "scans": scans,
            "rough_figures": rough_figures,
            "n1": None,
            "n3": None,
            "fig": None,
        }
        scan = explicit_range
        if "duration" in kwargs and scan is None:
            rough_stop = min(_ROUGH_SPAN * cr_amplitude, cap)
            rough = exp.calibrate_zx90(
                control,
                target,
                amplitude_range=np.linspace(0.0, rough_stop, _ROUGH_POINTS),
                store_params=False,
                **kwargs,
            )
            scans.extend(_scan_signals(rough, "rough"))
            rough_figure = _payload_figure(rough, "n1")
            if rough_figure is not None:
                rough_figures.append(rough_figure)
            try:
                # The Qubex rough stage uses the n_repetitions = 1 root.
                rough_root = self._fit_root(rough["n1"], "rough n1")
            except (RuntimeError, ValueError, TypeError, KeyError) as error:
                # Returned so the rough scan is saved; postprocess raises the error.
                return RunResult(raw_result={**result, "error": error})
            if math.isnan(rough_root) or rough_root <= 0:
                error = ValueError(
                    f"No ZX90 amplitude root for {label} at the fixed duration "
                    f"{kwargs['duration']} ns in the rough scan [0, {rough_stop}]"
                )
                return RunResult(raw_result={**result, "error": error})
            scan = (_FINE_LOWER * rough_root, min(_FINE_UPPER * rough_root, cap), _FINE_POINTS)
        if scan is not None:
            kwargs["amplitude_range"] = np.linspace(*scan)

        previous = copy_cr_entry(exp.calib_note, label)
        try:
            raw_result = exp.calibrate_zx90(control, target, store_params=True, **kwargs)
        except BaseException:
            put_back_cr_entry(exp.calib_note, label, previous)
            raise
        scans.extend(_scan_signals(raw_result, "final"))
        # The fit is checked and the gate built in postprocess, after the scans are saved.
        return RunResult(
            raw_result={
                **result,
                "n1": _payload_figure(raw_result, "n1"),
                "n3": _payload_figure(raw_result, "n3"),
                "fig": _payload_figure(raw_result),
                "qubex_result": raw_result,
                "previous_cr_entry": previous,
                "control": control,
                "target": target,
                "cap": cap,
                "kwargs": kwargs,
            }
        )

    @staticmethod
    def _rejection(
        label: str,
        root: float,
        scanned: np.ndarray,
        cap: float,
        fit_result: dict[str, Any],
        kwargs: dict[str, Any],
    ) -> str | None:
        """Return why the Qubex result must not be accepted, or None."""
        stored_amplitude = finite_number(fit_result["cr_amplitude"], "stored cr_amplitude")
        if math.isnan(root):
            return (
                f"ZX90 amplitude fit for {label} found no root in "
                f"[{scanned.min()}, {scanned.max()}]; Qubex stored the fallback cr_amplitude "
                f"{stored_amplitude}, which was rejected"
            )
        if not math.isclose(stored_amplitude, root, rel_tol=1e-9, abs_tol=1e-12):
            return (
                f"Qubex stored cr_amplitude {stored_amplitude} for {label}, not the fitted "
                f"root {root}"
            )
        if exceeds(scanned.min(), root) or exceeds(root, scanned.max()):
            return (
                f"ZX90 amplitude root {root} for {label} is outside the scanned range "
                f"[{scanned.min()}, {scanned.max()}]"
            )
        if exceeds(root, cap):
            return f"ZX90 amplitude {root} for {label} exceeds the approved CR amplitude cap {cap}"
        final_duration = finite_number(fit_result["duration"], "stored duration")
        if "duration" in kwargs and not math.isclose(final_duration, kwargs["duration"]):
            return (
                f"Qubex used CR duration {final_duration} ns for {label}, not the requested "
                f"{kwargs['duration']} ns"
            )
        stored_ramptime = finite_number(fit_result["ramptime"], "stored ramptime")
        if not math.isclose(stored_ramptime, kwargs["ramptime"]):
            return (
                f"Qubex used CR ramptime {stored_ramptime} ns for {label}, not the requested "
                f"{kwargs['ramptime']} ns"
            )
        return None
