"""Measure EF frequency and anharmonicity with Qubex adaptive chevron analysis."""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from qubex.contrib.experiment import estimate_ef_frequency_from_chevron_adaptive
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
from qdash.workflow.calibtasks.qubex.base import (
    readout_duration_run_parameter,
)
from qdash.workflow.calibtasks.qubex.one_qubit_fine.efh_chevron import EFChevronTask

if TYPE_CHECKING:
    from qubex import Experiment
    from qubex.experiment.models.result import Result


class CheckAdaptiveEFChevron(EFChevronTask):
    """Adaptively measure f_ef and alpha = f_ef - f_ge using a stored Qubex GE pulse.

    The recorded HPI inputs enforce the calibration prerequisite. Qubex resolves the actual
    preparation waveform from the synchronized session when it constructs each sequence.
    """

    name: str = "CheckAdaptiveEFChevron"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Prepares the first excited state with the session's GE pulse and runs an adaptive "
            "chevron on the e-to-f transition. It writes ef_frequency (also published as "
            "control_frequency_ef) and qubit_anharmonicity = ef_frequency - control_frequency, "
            "stored in MHz."
        ),
        when_to_use=(
            "Run it to start EF calibration. The search starts from the configured EF frequency"
            " or, without one, from 18/19 of the GE frequency, with the GE amplitude divided by"
            " sqrt(2)."
        ),
        prerequisites=(
            (
                "GE and EF drive targets configured in the current session: run ConfigureEF, or"
                " start with ConfigureAll, using configuration_mode ge-ef-cr or ge-ef-fh."
            ),
            (
                "control_frequency, control_amplitude, readout_frequency, and readout_amplitude"
                " are stored; hpi_amplitude and hpi_duration stored by CreateHPIPulse."
            ),
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.control_frequency.required(fallback_parameter_names=("qubit_frequency",)),
        params.control_amplitude.with_description(
            "Calibrated GE amplitude used to derive the initial EF drive amplitude"
        ),
        params.hpi_amplitude,
        params.hpi_duration,
        params.readout_amplitude,
        params.readout_frequency.required(fallback_parameter_names=("resonator_frequency",)),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "detuning_range": RunParameterSpec(
            unit=Unit.GHz,
            value_type="np.linspace",
            default=(-0.05, 0.05, 41),
            description="Final EF detuning sweep around the adaptively estimated frequency",
        ),
        "time_range": RunParameterSpec(
            unit=Unit.ns,
            value_type="range",
            default=(0, 257, 8),
            description="Final EF drive duration sweep",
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
        return estimate_ef_frequency_from_chevron_adaptive(
            exp=exp,
            targets=[label],
            frequencies={label: frequency},
            amplitudes={label: amplitude},
            final_detuning_range=self.run_parameters["detuning_range"].get_value(),
            final_time_range=self.run_parameters["time_range"].get_value(),
            n_shots=self.run_parameters["shots"].get_value(),
            shot_interval=self.run_parameters["interval"].get_value(),
            plot=False,
            save_image=False,
        )
