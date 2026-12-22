import math
from typing import Any, ClassVar

import numpy as np
import plotly.graph_objects as go
from qubex.experiment.experiment_constants import CALIBRATION_SHOTS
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
from qdash_qubex.tasks._runtime.figures import build_figures
from qdash_qubex.tasks._runtime.output_units import to_ghz
from qdash_qubex.tasks._runtime.raw_data import cr_tomography_raw_data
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
    copy_cr_entry,
    put_back_cr_entry,
    require_fresh_cr_entry,
    validate_fraction,
    validate_ramptime,
)


class CheckCrossResonance(QubexTask):
    """Task to check the cross resonance pulse (obtain_cr_params).

    A run that fails or whose result is rejected puts the pair's Qubex CR note entry
    back to the entry the run started from and does not save the note file.
    """

    name: str = "CheckCrossResonance"
    task_type: str = "coupling"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Calibrates the cross-resonance drive of a fixed-frequency control-target pair by "
            "iterative CR Hamiltonian tomography, adjusting a target cancel tone until the IX "
            "and IY terms vanish. It writes CR amplitude, phase, and beta, cancel tone, rotary "
            "amplitude, zx_rotation_rate, ramp time, and classical crosstalk in dB when the "
            "control qubit has a measured anharmonicity in the database."
        ),
        when_to_use=(
            "Run it first in two-qubit calibration, after both qubits have DRAG half-pi pulses;"
            " CreateZX90 starts from its parameters."
        ),
        prerequisites=(
            (
                "The coupling qid is control-target; control-qubit and target-qubit inputs are "
                "read from each qubit's stored calibration."
            ),
            "DRAG half-pi pulses (CreateDRAGHPIPulse) and Rabi parameters on both qubits.",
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
        "adiabatic_safe_factor": RunParameterSpec(
            unit=Unit.au,
            value_type="float",
            default=0.75,
            description="Safety factor for the adiabatic condition",
        ),
        "max_amplitude": RunParameterSpec(
            unit=Unit.au,
            value_type="float",
            default=1.0,
            description="Maximum CR pulse amplitude",
        ),
        "max_time_range": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=4096,
            description="Maximum CR pulse search duration",
        ),
        "ramptime": RunParameterSpec(
            unit=Unit.ns,
            value_type="float",
            default=None,
            description=(
                "CR pulse ramp time. Unset uses the Qubex default (16 ns, or 32 ns when the "
                "control f_ge is at or above the target f_ef)."
            ),
        ),
    }

    # Input parameters from control and target qubits
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        # Control qubit parameters
        control_qubit_frequency=params.control_frequency.role("control").or_default(
            0, fallback_parameter_names=("qubit_frequency",)
        ),
        control_qubit_anharmonicity=params.qubit_anharmonicity.role("control")
        .optional(parameter_aliases=("anharmonicity",), user_override="forbidden")
        .with_description(
            "Measured control-qubit anharmonicity for the classical crosstalk metric."
        ),
        control_drag_hpi_amplitude=params.drag_hpi_amplitude.role("control"),
        control_drag_hpi_duration=params.drag_hpi_duration.role("control").required(
            parameter_aliases=("drag_hpi_length",)
        ),
        control_drag_hpi_beta=params.drag_hpi_beta.role("control"),
        control_readout_frequency=params.readout_frequency.role("control").or_default(
            0, fallback_parameter_names=("resonator_frequency",)
        ),
        control_readout_amplitude=params.readout_amplitude.role("control").or_default(0),
        # Control RabiParam normalizes measured IQ values; its readout duration is validated.
        **required_rabi_normalization_inputs(prefix="control_", qid_role="control"),
        # Target qubit parameters
        target_qubit_frequency=params.control_frequency.role("target").or_default(
            0, fallback_parameter_names=("qubit_frequency",)
        ),
        target_drag_hpi_amplitude=params.drag_hpi_amplitude.role("target"),
        target_drag_hpi_duration=params.drag_hpi_duration.role("target").required(
            parameter_aliases=("drag_hpi_length",)
        ),
        target_drag_hpi_beta=params.drag_hpi_beta.role("target"),
        target_readout_frequency=params.readout_frequency.role("target").or_default(
            0, fallback_parameter_names=("resonator_frequency",)
        ),
        target_readout_amplitude=params.readout_amplitude.role("target").or_default(0),
        # Target RabiParam normalizes measured IQ values; its readout duration is validated.
        **required_rabi_normalization_inputs(prefix="target_", qid_role="target"),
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
        params.classical_xt_leakage_db.role("coupling").with_default(None),
        params.cr_ramptime.role("coupling"),
        params.cr_max_amplitude.role("coupling"),
        params.cr_adiabatic_safe_factor.role("coupling"),
    )

    def get_progress_plan(self) -> ProgressPlan:
        """Return the progress range emitted by Qubex CR calibration."""
        return ProgressPlan(4, 8)

    def _classical_xt_leakage_db(
        self, exp: Any, raw_result: Any, control: str, target: str, cr_amplitude: float
    ) -> float | None:
        anharmonicity = self.input_parameters.get("control_qubit_anharmonicity")
        if anharmonicity is None or anharmonicity.value is None:
            return None

        value = anharmonicity.value
        if isinstance(value, bool) or not math.isfinite(value):
            return None
        # Preprocessing already converted the stored value to the declared input unit.
        alpha = to_ghz(float(value), params.qubit_anharmonicity.unit)

        epsilon = 1e-12  # Qubex's numerical floor for the decomposition and dB conversion.
        if alpha > -epsilon:
            return None

        try:
            if raw_result["params_history"][0]["cancel_amplitude"] != 0.0:
                return None
            history = raw_result["coeffs_history"]
            ix, iy, zx, zy = (float(history[term][0]) for term in ("IX", "IY", "ZX", "ZY"))
            detuning = float(exp.qubits[control].frequency) - float(exp.qubits[target].frequency)
            amplitude = float(cr_amplitude)
            if not math.isfinite(amplitude) or amplitude <= 0.0:
                return None
            rabi_rate = abs(float(exp.calc_rabi_rate(control, amplitude)))
        except (IndexError, KeyError, TypeError, ValueError, ZeroDivisionError):
            return None

        if rabi_rate == 0.0 or not math.isfinite(rabi_rate):
            return None

        quantum_scale = detuning / alpha
        classical_rate = math.hypot(ix - quantum_scale * zx, iy - quantum_scale * zy)
        leakage_ratio = classical_rate / max(rabi_rate, epsilon)
        leakage_db = 20 * math.log10(max(leakage_ratio, epsilon))
        return leakage_db if math.isfinite(leakage_db) else None

    def _plot_coeffs_history(self, coeffs_history: dict[str, Any], label: str) -> go.Figure:
        fig = go.Figure()
        n_steps = 0
        for key, value in coeffs_history.items():
            n_steps = max(n_steps, len(value))
            fig.add_trace(
                go.Scatter(
                    x=np.arange(1, len(value) + 1),
                    y=value * 1e3,
                    mode="lines+markers",
                    name=f"{key}/2",
                )
            )
        fig.update_layout(
            title=f"CR Hamiltonian coefficients : {label}",
            xaxis_title="Number of steps",
            yaxis_title="Coefficient (MHz)",
            xaxis={"tickmode": "array", "tickvals": np.arange(1, n_steps + 1)},
        )
        return fig

    @override
    def extract_raw_data(self, run_result: RunResult) -> list[Any]:
        """Return the CR Hamiltonian tomography history for saving before postprocess."""
        result = run_result.raw_result
        qubex_result = result["qubex_result"]
        artifact = cr_tomography_raw_data(
            result["label"],
            qubex_result["coeffs_history"],
            qubex_result.data.get("params_history", []),
            source_type="qubex.obtain_cr_params",
        )
        return [] if artifact is None else [artifact]

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        """Check the stored fit and publish it, or put the CR entry back.

        These checks run here, after the executor saved the tomography history, so a
        failed check fails the task without losing the measurement. Any failure,
        including one raised here, puts the pair's CR note entry back to the one the run
        started from.
        """
        exp = self.get_experiment(backend)
        raw = run_result.raw_result
        try:
            return self._publish(backend, exp, execution_id, raw, self._fit_values(exp, raw), qid)
        except BaseException:
            put_back_cr_entry(exp.calib_note, raw["label"], raw["previous_cr_entry"])
            raise

    def _fit_values(self, exp: Any, raw: dict[str, Any]) -> dict[str, Any]:
        """Return the output values of the CR entry Qubex stored during the run."""
        label = raw["label"]
        # Qubex stores every tomography iteration; this checks only that the stored
        # entry was written during this run, not that it is the last iteration.
        fit_result = require_fresh_cr_entry(
            raw["previous_cr_entry"], exp.calib_note.get_cr_param(label), label
        )
        ramptime = raw["requested_ramptime"]
        if ramptime is not None and fit_result["ramptime"] != ramptime:
            raise RuntimeError(
                f"Qubex stored ramptime {fit_result['ramptime']} for {label}, not the "
                f"requested {ramptime}"
            )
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
            # Qubex holds the CR amplitude fixed across tomography iterations.
            "classical_xt_leakage_db": self._classical_xt_leakage_db(
                exp, raw["qubex_result"], raw["control"], raw["target"], fit_result["cr_amplitude"]
            ),
            "cr_ramptime": fit_result["ramptime"],
            "max_amplitude": raw["max_amplitude"],
            "adiabatic_safe_factor": raw["adiabatic_safe_factor"],
        }

    def _publish(
        self,
        backend: QubexBackend,
        exp: Any,
        execution_id: str,
        raw: dict[str, Any],
        result: dict[str, Any],
        qid: str,
    ) -> PostProcessResult:
        label = raw["label"]
        self.output_parameters["cr_duration"].value = result["cr_duration"]
        self.output_parameters["cr_amplitude"].value = result["cr_amplitude"]
        self.output_parameters["cr_phase"].value = result["cr_phase"]
        self.output_parameters["cr_beta"].value = result["cr_beta"]
        self.output_parameters["cancel_amplitude"].value = result["cancel_amplitude"]
        self.output_parameters["cancel_phase"].value = result["cancel_phase"]
        self.output_parameters["cancel_beta"].value = result["cancel_beta"]
        self.output_parameters["rotary_amplitude"].value = result["rotary_amplitude"]
        self.output_parameters["zx_rotation_rate"].value = result["zx_rotation_rate"]
        self.output_parameters["classical_xt_leakage_db"].value = result.get(
            "classical_xt_leakage_db"
        )
        self.output_parameters["cr_ramptime"].value = result["cr_ramptime"]
        self.output_parameters["cr_max_amplitude"].value = result["max_amplitude"]
        self.output_parameters["cr_adiabatic_safe_factor"].value = result["adiabatic_safe_factor"]

        output_parameters = dict(self.attach_execution_id(execution_id))
        if output_parameters["classical_xt_leakage_db"].value is None:
            del output_parameters["classical_xt_leakage_db"]
        raw_data: list[Any] = []
        validation_error = first_validation_error(
            finite_value_error(
                self.output_parameters["cr_duration"].value,
                f"CheckCrossResonance cr_duration for {label}",
                minimum=0.0,
            ),
            finite_value_error(
                self.output_parameters["cr_amplitude"].value,
                f"CheckCrossResonance cr_amplitude for {label}",
            ),
            finite_value_error(
                self.output_parameters["cr_phase"].value,
                f"CheckCrossResonance cr_phase for {label}",
            ),
            finite_value_error(
                self.output_parameters["cr_beta"].value,
                f"CheckCrossResonance cr_beta for {label}",
            ),
            finite_value_error(
                self.output_parameters["cancel_amplitude"].value,
                f"CheckCrossResonance cancel_amplitude for {label}",
            ),
            finite_value_error(
                self.output_parameters["cancel_phase"].value,
                f"CheckCrossResonance cancel_phase for {label}",
            ),
            finite_value_error(
                self.output_parameters["cancel_beta"].value,
                f"CheckCrossResonance cancel_beta for {label}",
            ),
            finite_value_error(
                self.output_parameters["rotary_amplitude"].value,
                f"CheckCrossResonance rotary_amplitude for {label}",
            ),
            finite_value_error(
                self.output_parameters["zx_rotation_rate"].value,
                f"CheckCrossResonance zx_rotation_rate for {label}",
            ),
            finite_value_error(
                self.output_parameters["cr_ramptime"].value,
                f"CheckCrossResonance cr_ramptime for {label}",
            ),
        )
        if validation_error is None:
            self.save_calibration(backend)
        else:
            # Keep the rejected fit out of the Qubex note before the executor records it.
            put_back_cr_entry(exp.calib_note, label, raw["previous_cr_entry"])

        # Built after the note decision so a plotting error cannot skip it.
        def make_figures() -> list[Any]:
            qubex_result = raw["qubex_result"]
            coeffs_history = qubex_result["coeffs_history"]
            figures: list[Any] = []
            if coeffs_history:
                figures.append(self._plot_coeffs_history(coeffs_history, label=label))
            for figs in qubex_result.data["figs_history"]:
                figures.append(figs["fig_c"])
                figures.append(figs["fig_t"])
            return figures

        figures, warnings = build_figures(make_figures, task_name=self.name, qid=qid)
        return PostProcessResult(
            output_parameters=output_parameters,
            figures=figures,
            raw_data=raw_data,
            validation_error=validation_error,
            warnings=warnings,
        )

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        adiabatic_safe_factor = validate_fraction(
            self.run_parameters["adiabatic_safe_factor"].get_value(), "adiabatic_safe_factor"
        )
        max_amplitude = validate_fraction(
            self.run_parameters["max_amplitude"].get_value(), "max_amplitude"
        )
        ramptime = self.run_parameters["ramptime"].value
        optional: dict[str, Any] = {}
        if ramptime is not None:
            optional["ramptime"] = validate_ramptime(ramptime)
        exp = self.get_experiment(backend)
        label = self.get_coupling_label(backend, qid)
        control, target = self.get_coupling_labels(backend, qid)

        readout_amplitudes = {
            qubit: float(parameter.value)
            for role, qubit in (("control", control), ("target", target))
            if (parameter := self.input_parameters[f"{role}_readout_amplitude"]).value is not None
        }

        x90 = {
            control: exp.drag_hpi_pulse[control],
            target: exp.drag_hpi_pulse[target],
        }
        previous = copy_cr_entry(exp.calib_note, label)
        with self.session_overrides(backend, readout_amplitude=readout_amplitudes):
            try:
                raw_result = exp.obtain_cr_params(
                    control,
                    target,
                    x90=x90,
                    n_shots=self.run_parameters["shots"].get_value(),
                    shot_interval=self.run_parameters["interval"].get_value(),
                    adiabatic_safe_factor=adiabatic_safe_factor,
                    max_amplitude=max_amplitude,
                    max_time_range=self.run_parameters["max_time_range"].get_value(),
                    **optional,
                )
            except BaseException:
                put_back_cr_entry(exp.calib_note, label, previous)
                raise
        # The stored fit is checked in postprocess, after the tomography history is saved.
        return RunResult(
            raw_result={
                "label": label,
                "control": control,
                "target": target,
                "qubex_result": raw_result,
                "previous_cr_entry": previous,
                "requested_ramptime": optional.get("ramptime"),
                "max_amplitude": max_amplitude,
                "adiabatic_safe_factor": adiabatic_safe_factor,
            }
        )
