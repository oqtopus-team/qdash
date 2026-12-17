from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

import numpy as np
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    PreFitRawData,
    RawDataPolicy,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
    inputs,
    outputs,
)
from qdash_qibocal_emulator.tasks import params
from qdash_qibocal_emulator.tasks.base import (
    QibocalEmulatorTask,
    finite_or_none,
    fitted_entry,
    frequency_sweep,
    iq_complex,
    iq_magnitude,
    qubit_entry,
    signal_figure,
)
from qdash_qibocal_emulator.tasks.fits import qubit_spectroscopy_curve
from qdash_qibocal_emulator.units import hz_array_to_ghz, hz_to_ghz

if TYPE_CHECKING:
    from qdash_qibocal_emulator.backend import ProtocolOutput, QubitTarget


class CheckQubitSpectroscopy(QibocalEmulatorTask):
    """Find the qubit transition with Qibocal ``qubit_spectroscopy``."""

    name: str = "CheckQubitSpectroscopy"
    task_type: str = "qubit"
    raw_data_policy: ClassVar[RawDataPolicy] = "required"
    protocol: ClassVar[str] = "qubit_spectroscopy"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Sweeps the drive frequency with a long saturation pulse using Qibocal "
            "qubit_spectroscopy, reading out at the stored readout_frequency, fits the "
            "0-1 transition, and writes qubit_frequency in GHz."
        ),
        when_to_use=(
            "Run it after CheckResonatorSpectroscopy to find the qubit frequency. Set "
            "frequency_range when the platform's drive frequency is not near the qubit."
        ),
        prerequisites=("readout_frequency stored by CheckResonatorSpectroscopy.",),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.readout_frequency,
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "frequency_range": RunParameterSpec(
            unit=Unit.GHz,
            value_type="np.arange",
            default=None,
            description=(
                "Absolute sweep as [start, stop, step] in GHz. Leave blank to sweep "
                "frequency_width around the platform's drive frequency."
            ),
        ),
        "frequency_width": RunParameterSpec(
            unit=Unit.MHz,
            value_type="float",
            default=40.0,
            description="Sweep width around the drive frequency when frequency_range is blank",
        ),
        "frequency_step": RunParameterSpec(
            unit=Unit.MHz,
            value_type="float",
            default=0.5,
            description="Sweep step when frequency_range is blank",
        ),
        "drive_duration": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=2000,
            description="Saturation drive pulse duration",
        ),
        "drive_amplitude": RunParameterSpec(
            unit=Unit.au,
            value_type="float",
            default=0.1,
            description="Saturation drive pulse amplitude",
        ),
        "shots": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=1024,
            description="Number of shots per frequency point",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.qubit_frequency.with_description(
            "Qubit 0-1 frequency fitted by Qibocal qubit spectroscopy"
        ),
    )

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return self.run_protocol(
            backend,
            qid,
            {
                "frequency": frequency_sweep(
                    self.run_value("frequency_range"),
                    self.run_value("frequency_width"),
                    self.run_value("frequency_step"),
                ),
                "drive_duration": self.run_value("drive_duration"),
                "drive_amplitude": self.run_value("drive_amplitude"),
                "nshots": self.run_value("shots"),
            },
        )

    @override
    def pre_fit_raw_data(self, output: ProtocolOutput, target: QubitTarget) -> PreFitRawData:
        """Return the IQ samples against the drive frequency in Hz."""
        iq = np.asarray(qubit_entry(output.data.data, target), dtype=float)
        frequencies = qubit_entry(output.data.drive_frequencies, target)
        return self.raw_data(target, iq_complex(iq[:, 0], iq[:, 1]), {"frequency_hz": frequencies})

    @override
    def postprocess(
        self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        output = self.protocol_output(run_result)
        target = self.qibocal_backend(backend).target(qid)
        frequencies = qubit_entry(output.data.drive_frequencies, target)
        # Qibocal stores raw IQ samples, one (I, Q) row per frequency point.
        iq = np.asarray(qubit_entry(output.data.data, target), dtype=float)
        try:
            frequency_hz = finite_or_none(qubit_entry(output.results.frequency, target))
        except KeyError:
            frequency_hz = None
        fit_y = qubit_spectroscopy_curve(fitted_entry(output.results, target), frequencies)
        figure = signal_figure(
            title=f"Qubit spectroscopy Q{qid}",
            x=hz_array_to_ghz(frequencies),
            y=iq_magnitude(iq[:, 0], iq[:, 1]),
            fit_x=None if fit_y is None else hz_array_to_ghz(frequencies),
            fit_y=fit_y,
            x_title="Drive frequency (GHz)",
            y_title="Signal (a.u.)",
            marker_x=None if frequency_hz is None else hz_to_ghz(frequency_hz),
            marker_label="qubit_frequency",
        )
        if frequency_hz is None or frequency_hz <= 0:
            return PostProcessResult(
                output_parameters={},
                figures=[figure],
                validation_error=f"Qubit spectroscopy fit failed for qid={qid}",
            )
        self.output_parameters["qubit_frequency"].value = hz_to_ghz(frequency_hz)
        return PostProcessResult(
            output_parameters=self.attach_execution_id(execution_id), figures=[figure]
        )
