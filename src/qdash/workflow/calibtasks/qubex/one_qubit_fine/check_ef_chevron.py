"""Measure the EF transition with a fixed chevron sweep."""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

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
from qdash.workflow.calibtasks.qubex import params
from qdash.workflow.calibtasks.qubex.base import readout_duration_run_parameter
from qdash.workflow.calibtasks.qubex.one_qubit_fine.efh_chevron import EFChevronTask

if TYPE_CHECKING:
    from qubex import Experiment
    from qubex.experiment.models.result import Result


class CheckEFChevron(EFChevronTask):
    """Measure the EF resonance in a fixed detuning and duration range."""

    name: str = "CheckEFChevron"
    task_type: str = "qubit"
    fixed_sweep: ClassVar[bool] = True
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
    def _estimate_chevron(
        self, exp: Experiment, label: str, frequency: float, amplitude: float
    ) -> Result:
        return self._run_fixed_sweep(
            estimate_ef_frequency_from_chevron, exp, label, frequency, amplitude
        )
