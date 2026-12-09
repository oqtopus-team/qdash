"""Measure the EF transition with a fixed chevron sweep."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, ClassVar

from qubex.contrib.experiment import estimate_ef_frequency_from_chevron
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL, DEFAULT_SHOTS
from typing_extensions import override

from qdash.common.units import Unit
from qdash.datamodel.parameter_spec import inputs, outputs
from qdash.datamodel.task import (
    InputParameterSpec,
    OutputParameterSpec,
    RunParameterSpec,
    TaskDocumentation,
)
from qdash.workflow.calibtasks.base import PostProcessResult, RunResult
from qdash.workflow.calibtasks.qubex import params
from qdash.workflow.calibtasks.qubex._runtime.output_units import from_ghz
from qdash.workflow.calibtasks.qubex._runtime.validation import (
    finite_value_error,
    first_validation_error,
    require_ef_configuration,
)
from qdash.workflow.calibtasks.qubex.base import QubexTask, readout_duration_run_parameter
from qdash.workflow.calibtasks.qubex.one_qubit_fine.efh_chevron import (
    fixed_chevron_inputs,
    fixed_sweep_frequency_error,
    order_chevron_figures,
    resolve_ef_seed_frequency,
    run_fixed_chevron_sweep,
    validate_fixed_chevron_snapshot,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.workflow.backends.qubex import QubexBackend


class CheckEFChevron(QubexTask):
    """Measure the EF resonance in a fixed detuning and duration range."""

    name: str = "CheckEFChevron"
    task_type: str = "qubit"
    persist_calibration_note: ClassVar[bool] = False
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Measures the EF resonance with one fixed chevron sweep and estimates "
            "anharmonicity from the GE drive frequency."
        ),
        when_to_use=(
            "Use when the sweep center and drive amplitude are known. Turn off Update "
            "calibration values in the Task Workbench to keep the measurement in task history."
        ),
        prerequisites=(
            "Configure GE and EF targets in the current session using ge-ef-cr or ge-ef-fh.",
            "CreateHPIPulse has stored the GE preparation pulse calibration.",
            "The GE drive amplitude and frequency and the readout amplitude and frequency are stored.",
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.control_frequency.required(fallback_parameter_names=("qubit_frequency",)),
        params.control_amplitude.with_description(
            "Calibrated GE amplitude used to derive the EF drive amplitude"
        ),
        params.hpi_amplitude,
        params.hpi_duration,
        params.readout_amplitude,
        params.readout_frequency.required(fallback_parameter_names=("resonator_frequency",)),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "center_frequency": RunParameterSpec(
            unit=Unit.GHz,
            value_type="float",
            default=None,
            description=(
                "EF sweep center. Defaults to the configured EF frequency or "
                "18/19 of the GE drive frequency."
            ),
        ),
        "drive_amplitude": RunParameterSpec(
            unit=Unit.au,
            value_type="float",
            default=None,
            description="Normalized EF drive amplitude. Defaults to GE amplitude divided by sqrt(2).",
        ),
        "detuning_range": RunParameterSpec(
            unit=Unit.GHz,
            value_type="np.linspace",
            default=(-0.05, 0.05, 41),
            description="EF detuning sweep relative to center_frequency",
        ),
        "time_range": RunParameterSpec(
            unit=Unit.ns,
            value_type="range",
            default=(0, 257, 8),
            description="EF drive duration sweep",
        ),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=DEFAULT_SHOTS // 4,
            description="Number of shots per EF chevron point",
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="float",
            default=DEFAULT_INTERVAL,
            description="Time interval between shots",
        ),
        "minimum_peak_background_rms_ratio": RunParameterSpec(
            unit=Unit.au,
            value_type="float",
            default=5.0,
            description="Minimum matched-transform peak/background RMS ratio",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.ef_frequency.publish("ef_frequency", "control_frequency_ef"),
        params.qubit_anharmonicity,
    )

    @override
    def validate_run_snapshot(self, parameters: Mapping[str, Any]) -> None:
        validate_fixed_chevron_snapshot(self.name, parameters)

    @override
    def prepare_run(self, backend: QubexBackend, qid: str) -> None:
        """Leave the session untouched; ``run`` applies and restores pulse inputs in place."""

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        exp = self.get_experiment(backend)
        label = exp.ctx.resolve_ef_label(self.get_qubit_label(backend, qid))
        result = run_result.raw_result
        frequency = result.data["resonant_frequencies"].get(label)
        ge_frequency = self._get_calibration_value("control_frequency")
        anharmonicity = None if frequency is None else frequency - ge_frequency
        threshold = self.run_parameters["minimum_peak_background_rms_ratio"].get_value()
        threshold_error = finite_value_error(
            threshold, "minimum_peak_background_rms_ratio", minimum=0
        )
        self.output_parameters["ef_frequency"].value = frequency
        # Qubex frequencies are in GHz; QDash stores the anharmonicity in MHz.
        self.output_parameters["qubit_anharmonicity"].value = from_ghz(anharmonicity, Unit.MHz)
        return PostProcessResult(
            output_parameters=self.attach_execution_id(execution_id),
            figures=order_chevron_figures(result, label),
            validation_error=first_validation_error(
                finite_value_error(frequency, "ef_frequency", minimum=0),
                finite_value_error(anharmonicity, "qubit_anharmonicity", maximum=0),
                fixed_sweep_frequency_error(result, label, frequency),
                threshold_error,
                finite_value_error(
                    result.data["peak_background_rms_ratios"].get(label),
                    "EF chevron peak/background RMS ratio",
                    minimum=threshold if threshold_error is None else None,
                ),
            ),
        )

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        require_ef_configuration(exp, label)
        control_amplitude = self._get_calibration_value("control_amplitude")
        ge_frequency = self._get_calibration_value("control_frequency")
        ef_frequency = resolve_ef_seed_frequency(exp, label, ge_frequency)
        with (
            fixed_chevron_inputs(self, backend, qid, label, control_amplitude),
            exp.modified_frequencies(
                {
                    exp.ctx.resolve_ge_label(label): ge_frequency,
                    exp.ctx.resolve_read_label(label): self._get_calibration_value(
                        "readout_frequency"
                    ),
                }
            ),
        ):
            result = run_fixed_chevron_sweep(
                self,
                estimate_ef_frequency_from_chevron,
                exp,
                label,
                ef_frequency,
                control_amplitude / math.sqrt(2),
            )
        return RunResult(raw_result=result)

    @override
    def batch_run(self, backend: QubexBackend, qids: list[str]) -> RunResult:
        raise NotImplementedError(f"{self.name} does not support batch execution")
