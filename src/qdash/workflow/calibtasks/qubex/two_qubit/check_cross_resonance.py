import math
from typing import Any, ClassVar

import numpy as np
import plotly.graph_objects as go
from qubex.experiment.experiment_constants import CALIBRATION_SHOTS
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL
from typing_extensions import override

from qdash.common.units import Unit, convert_unit
from qdash.datamodel.task import (
    InputParameterSpec,
    OutputParameterSpec,
    RunParameterSpec,
    TaskDocumentation,
)
from qdash.workflow.calibtasks.base import (
    PostProcessResult,
    RunResult,
)
from qdash.workflow.calibtasks.qubex.base import (
    QubexTask,
    readout_duration_run_parameter,
    required_rabi_normalization_inputs,
)
from qdash.workflow.calibtasks.qubex.two_qubit.cr_controls import (
    copy_cr_entry,
    cr_pair_label,
    put_back_cr_entry,
    require_fresh_cr_entry,
    validate_fraction,
    validate_ramptime,
)
from qdash.workflow.calibtasks.qubex.validation import finite_value_error, first_validation_error
from qdash.workflow.engine.backend.qubex import QubexBackend
from qdash.workflow.engine.progress import ProgressPlan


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
    input_spec: ClassVar[dict[str, InputParameterSpec]] = {
        # Control qubit parameters
        "control_qubit_frequency": InputParameterSpec.database_or_default(
            default=0,
            parameter_name="control_frequency",
            fallback_parameter_names=("qubit_frequency",),
            qid_role="control",
            unit=Unit.GHz,
        ),
        "control_qubit_anharmonicity": InputParameterSpec.database_optional(
            parameter_name="qubit_anharmonicity",
            parameter_aliases=("anharmonicity",),
            qid_role="control",
            unit=Unit.GHz,
            user_override="forbidden",
            description="Measured control-qubit anharmonicity for the classical crosstalk metric.",
        ),
        "control_drag_hpi_amplitude": InputParameterSpec.required_database(
            parameter_name="drag_hpi_amplitude",
            qid_role="control",
            unit=Unit.au,
        ),
        "control_drag_hpi_duration": InputParameterSpec.required_database(
            parameter_name="drag_hpi_duration",
            parameter_aliases=("drag_hpi_length",),
            qid_role="control",
            unit=Unit.ns,
        ),
        "control_drag_hpi_beta": InputParameterSpec.required_database(
            parameter_name="drag_hpi_beta",
            qid_role="control",
            unit=Unit.au,
        ),
        "control_readout_frequency": InputParameterSpec.database_or_default(
            default=0,
            parameter_name="readout_frequency",
            fallback_parameter_names=("resonator_frequency",),
            qid_role="control",
            unit=Unit.GHz,
        ),
        "control_readout_amplitude": InputParameterSpec.database_or_default(
            default=0,
            parameter_name="readout_amplitude",
            qid_role="control",
            unit=Unit.au,
        ),
        # Control RabiParam normalizes measured IQ values; its readout duration is validated.
        **required_rabi_normalization_inputs(prefix="control_", qid_role="control"),
        # Target qubit parameters
        "target_qubit_frequency": InputParameterSpec.database_or_default(
            default=0,
            parameter_name="control_frequency",
            fallback_parameter_names=("qubit_frequency",),
            qid_role="target",
            unit=Unit.GHz,
        ),
        "target_drag_hpi_amplitude": InputParameterSpec.required_database(
            parameter_name="drag_hpi_amplitude",
            qid_role="target",
            unit=Unit.au,
        ),
        "target_drag_hpi_duration": InputParameterSpec.required_database(
            parameter_name="drag_hpi_duration",
            parameter_aliases=("drag_hpi_length",),
            qid_role="target",
            unit=Unit.ns,
        ),
        "target_drag_hpi_beta": InputParameterSpec.required_database(
            parameter_name="drag_hpi_beta",
            qid_role="target",
            unit=Unit.au,
        ),
        "target_readout_frequency": InputParameterSpec.database_or_default(
            default=0,
            parameter_name="readout_frequency",
            fallback_parameter_names=("resonator_frequency",),
            qid_role="target",
            unit=Unit.GHz,
        ),
        "target_readout_amplitude": InputParameterSpec.database_or_default(
            default=0,
            parameter_name="readout_amplitude",
            qid_role="target",
            unit=Unit.au,
        ),
        # Target RabiParam normalizes measured IQ values; its readout duration is validated.
        **required_rabi_normalization_inputs(prefix="target_", qid_role="target"),
    }

    # Output parameters with qid_role specifying where each is stored
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = {
        "cr_duration": OutputParameterSpec(
            qid_role="coupling", unit=Unit.ns, description="Duration of the CR pulse."
        ),
        "cr_amplitude": OutputParameterSpec(
            qid_role="control", unit=Unit.au, description="Amplitude of the CR pulse."
        ),
        "cr_phase": OutputParameterSpec(
            qid_role="control", unit=Unit.au, description="Phase of the CR pulse."
        ),
        "cr_beta": OutputParameterSpec(
            qid_role="control", unit=Unit.au, description="Beta of the CR pulse."
        ),
        "cancel_amplitude": OutputParameterSpec(
            qid_role="target", unit=Unit.au, description="Amplitude of the cancel pulse."
        ),
        "cancel_phase": OutputParameterSpec(
            qid_role="target", unit=Unit.au, description="Phase of the cancel pulse."
        ),
        "cancel_beta": OutputParameterSpec(
            qid_role="target", unit=Unit.au, description="Beta of the cancel pulse."
        ),
        "rotary_amplitude": OutputParameterSpec(
            qid_role="control", unit=Unit.au, description="Amplitude of the rotary pulse."
        ),
        "zx_rotation_rate": OutputParameterSpec(
            qid_role="coupling", unit=Unit.au, description="ZX rotation rate."
        ),
        "classical_xt_leakage_db": OutputParameterSpec(
            default=None,
            qid_role="coupling",
            unit=Unit.dB,
            description="Classical crosstalk from the first CR tomography relative to the CR drive.",
        ),
        "cr_ramptime": OutputParameterSpec(
            qid_role="coupling", unit=Unit.ns, description="CR pulse ramp time."
        ),
        "cr_max_amplitude": OutputParameterSpec(
            qid_role="coupling",
            unit=Unit.au,
            description="CR amplitude cap approved for this pair; CreateZX90 inherits it.",
        ),
        "cr_adiabatic_safe_factor": OutputParameterSpec(
            qid_role="coupling",
            unit=Unit.au,
            description="Adiabatic safety factor approved for this pair; CreateZX90 inherits it.",
        ),
    }

    # The pair's CR note entry before this run's fit, put back when the fit is rejected.
    _previous_cr_entry: dict[str, Any] | None = None

    def get_progress_plan(self) -> ProgressPlan:
        """Return the progress range emitted by Qubex CR calibration."""
        return ProgressPlan(4, 8)

    def _classical_xt_leakage_db(
        self, exp: Any, raw_result: Any, control: str, target: str, cr_amplitude: float
    ) -> float | None:
        anharmonicity = self.input_parameters.get("control_qubit_anharmonicity")
        if anharmonicity is None or anharmonicity.value is None:
            return None

        alpha = anharmonicity.value
        if anharmonicity.unit == Unit.MHz:
            try:
                alpha = convert_unit(alpha, Unit.MHz, Unit.GHz)
            except ValueError:
                return None
        elif anharmonicity.unit not in (Unit.GHz, ""):
            return None

        epsilon = 1e-12  # Qubex's numerical floor for the decomposition and dB conversion.
        if not math.isfinite(alpha) or alpha > -epsilon:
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
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        exp = self.get_experiment(backend)
        label = cr_pair_label(exp, qid)  # e.g., "0-1" → "Q00-Q01"
        result = run_result.raw_result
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
        coeffs_history = result["coeffs_history"]
        figures: list[Any] = []
        if coeffs_history:
            figures.append(self._plot_coeffs_history(coeffs_history, label=label))
        for figs in result["figs_history"]:
            figures.append(figs["fig_c"])
            figures.append(figs["fig_t"])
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
            put_back_cr_entry(exp.calib_note, label, self._previous_cr_entry)
        return PostProcessResult(
            output_parameters=output_parameters,
            figures=figures,
            raw_data=raw_data,
            validation_error=validation_error,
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
        label = cr_pair_label(exp, qid)  # e.g., "0-1" → "Q00-Q01"
        control, target = (
            exp.get_qubit_label(int(q)) for q in qid.split("-")
        )  # e.g., "0-1" → "Q00","Q01"

        for role, qubit in (("control", control), ("target", target)):
            readout_amplitude = self.input_parameters[f"{role}_readout_amplitude"]
            if readout_amplitude.value is not None:
                exp.params.readout_amplitude[qubit] = readout_amplitude.value

        x90 = {
            control: exp.drag_hpi_pulse[control],
            target: exp.drag_hpi_pulse[target],
        }
        previous = copy_cr_entry(exp.calib_note, label)
        self._previous_cr_entry = previous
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
            # Qubex stores every tomography iteration; this checks only that the stored
            # entry was written during this run, not that it is the last iteration.
            fit_result = require_fresh_cr_entry(previous, exp.calib_note.get_cr_param(label), label)
            if ramptime is not None and fit_result["ramptime"] != optional["ramptime"]:
                raise RuntimeError(
                    f"Qubex stored ramptime {fit_result['ramptime']} for {label}, not the "
                    f"requested {optional['ramptime']}"
                )
            # Qubex holds the CR amplitude fixed across tomography iterations.
            classical_xt_leakage_db = self._classical_xt_leakage_db(
                exp, raw_result, control, target, fit_result["cr_amplitude"]
            )
        except BaseException:
            put_back_cr_entry(exp.calib_note, label, previous)
            raise
        result = {
            "cr_duration": fit_result["duration"],
            "cr_amplitude": fit_result["cr_amplitude"],
            "cr_phase": fit_result["cr_phase"],
            "cr_beta": fit_result["cr_beta"],
            "cancel_amplitude": fit_result["cancel_amplitude"],
            "cancel_phase": fit_result["cancel_phase"],
            "cancel_beta": fit_result["cancel_beta"],
            "rotary_amplitude": fit_result["rotary_amplitude"],
            "zx_rotation_rate": fit_result["zx_rotation_rate"],
            "classical_xt_leakage_db": classical_xt_leakage_db,
            "cr_ramptime": fit_result["ramptime"],
            "coeffs_history": raw_result["coeffs_history"],
            "figs_history": raw_result.data["figs_history"],
            "max_amplitude": max_amplitude,
            "adiabatic_safe_factor": adiabatic_safe_factor,
        }
        return RunResult(raw_result=result)
