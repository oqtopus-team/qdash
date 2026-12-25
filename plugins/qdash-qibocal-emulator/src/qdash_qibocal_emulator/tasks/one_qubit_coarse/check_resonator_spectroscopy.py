from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    PreFitRawData,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
    outputs,
)
from qdash_qibocal_emulator.tasks import params
from qdash_qibocal_emulator.tasks.base import (
    ProtocolRequest,
    QibocalEmulatorTask,
    finite_or_none,
    fitted_entry,
    frequency_sweep,
    polar_complex,
    qubit_entry,
    signal_figure,
)
from qdash_qibocal_emulator.tasks.fits import resonator_curve
from qdash_qibocal_emulator.units import hz_array_to_ghz, hz_to_ghz

if TYPE_CHECKING:
    from qdash_qibocal_emulator.backend import ProtocolOutput, QubitTarget


class CheckResonatorSpectroscopy(QibocalEmulatorTask):
    """Find the readout resonator with Qibocal ``resonator_spectroscopy``."""

    name: str = "CheckResonatorSpectroscopy"
    task_type: str = "qubit"
    protocol: ClassVar[str] = "resonator_spectroscopy"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Sweeps the readout probe frequency with Qibocal resonator_spectroscopy on a "
            "Qibolab platform, fits the resonance, and writes readout_frequency in GHz."
        ),
        when_to_use=(
            "Run it first on a new chip of the qibocal_emulator backend; it needs no stored "
            "calibration. Set frequency_range when the platform's probe frequency is not "
            "near the resonator."
        ),
        prerequisites=(
            "None from calibration storage; the sweep centers on the platform's probe frequency.",
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = {}
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "frequency_range": RunParameterSpec(
            unit=Unit.GHz,
            value_type="np.arange",
            default=None,
            description=(
                "Absolute sweep as [start, stop, step] in GHz. Leave blank to sweep "
                "frequency_width around the platform's probe frequency."
            ),
        ),
        "frequency_width": RunParameterSpec(
            unit=Unit.MHz,
            value_type="float",
            default=20.0,
            description="Sweep width around the probe frequency when frequency_range is blank",
        ),
        "frequency_step": RunParameterSpec(
            unit=Unit.MHz,
            value_type="float",
            default=0.2,
            description="Sweep step when frequency_range is blank",
        ),
        "readout_amplitude": RunParameterSpec(
            unit=Unit.au,
            value_type="float",
            default=0.1,
            description="Readout probe amplitude",
        ),
        "shots": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=1024,
            description="Number of shots per frequency point",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.readout_frequency.with_description(
            "Readout frequency fitted by Qibocal resonator spectroscopy"
        ),
    )

    @override
    def build_request(self) -> ProtocolRequest:
        return self.protocol_request(
            {
                "frequency": frequency_sweep(
                    self.optional_run_bounds("frequency_range"),
                    self.run_float("frequency_width"),
                    self.run_float("frequency_step"),
                ),
                "amplitude": self.run_float("readout_amplitude"),
                "nshots": self.run_int("shots"),
            },
        )

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return self.run_protocol(backend, qid, self.build_request())

    @override
    def pre_fit_raw_data(self, output: ProtocolOutput, target: QubitTarget) -> PreFitRawData:
        """Return the complex readout response against the readout frequency in Hz."""
        trace = qubit_entry(output.data.data, target)
        return self.raw_data(
            target, polar_complex(trace.signal, trace.phase), {"frequency_hz": trace.freq}
        )

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        output = self.protocol_output(run_result)
        target = self.qibocal_backend(backend).target(qid)
        trace = qubit_entry(output.data.data, target)
        try:
            frequency_hz = finite_or_none(qubit_entry(output.results.frequency, target))
        except KeyError:
            frequency_hz = None
        fit_y = resonator_curve(fitted_entry(output.results, target), trace.freq)
        figure = signal_figure(
            title=f"Resonator spectroscopy Q{qid}",
            x=hz_array_to_ghz(trace.freq),
            y=trace.signal,
            fit_x=None if fit_y is None else hz_array_to_ghz(trace.freq),
            fit_y=fit_y,
            x_title="Readout frequency (GHz)",
            y_title="Signal (a.u.)",
            marker_x=None if frequency_hz is None else hz_to_ghz(frequency_hz),
            marker_label="readout_frequency",
        )
        if frequency_hz is None or frequency_hz <= 0:
            return self.reject(f"Resonator spectroscopy fit failed for qid={qid}", figures=[figure])
        return self.accept(
            outputs={params.readout_frequency: hz_to_ghz(frequency_hz)}, figures=[figure]
        )
