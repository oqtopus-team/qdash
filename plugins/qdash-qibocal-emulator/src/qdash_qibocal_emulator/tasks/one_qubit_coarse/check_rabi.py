from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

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
    iq_complex,
    iq_magnitude,
    qubit_entry,
    signal_figure,
)
from qdash_qibocal_emulator.tasks.fits import match_sign, principal_component, rabi_amplitude_curve

if TYPE_CHECKING:
    from qdash_qibocal_emulator.backend import ProtocolOutput, QubitTarget


class CheckRabi(QibocalEmulatorTask):
    """Calibrate the pi pulse amplitude with Qibocal ``rabi_amplitude_signal``."""

    name: str = "CheckRabi"
    task_type: str = "qubit"
    raw_data_policy: ClassVar[RawDataPolicy] = "required"
    protocol: ClassVar[str] = "rabi_amplitude_signal"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Sweeps the drive amplitude of a fixed-length pulse at the stored "
            "qubit_frequency with Qibocal rabi_amplitude_signal, fits the Rabi oscillation, "
            "and writes the pi pulse amplitude and duration."
        ),
        when_to_use=(
            "Run it after CheckQubitSpectroscopy to calibrate the pi pulse that CheckT1 and "
            "later measurements use."
        ),
        prerequisites=(
            "qubit_frequency stored by CheckQubitSpectroscopy.",
            "readout_frequency stored by CheckResonatorSpectroscopy.",
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.qubit_frequency,
        params.readout_frequency,
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "amplitude_range": RunParameterSpec(
            unit=Unit.au,
            value_type="np.arange",
            default=(0.0, 0.5, 0.01),
            description="Drive amplitude sweep as [start, stop, step] in a.u.",
        ),
        "pulse_duration": RunParameterSpec(
            unit=Unit.ns,
            value_type="float",
            default=40.0,
            description="Drive pulse duration held fixed during the sweep",
        ),
        "shots": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=1024,
            description="Number of shots per amplitude point",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.pi_amplitude.with_description("Pi pulse amplitude fitted from the Rabi sweep"),
        params.pi_duration.with_description("Pi pulse duration used in the Rabi sweep"),
    )

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        start, stop, step = (float(v) for v in self.run_value("amplitude_range"))
        return self.run_protocol(
            backend,
            qid,
            {
                "min_amp": start,
                "max_amp": stop,
                "step_amp": step,
                "pulse_length": self.run_value("pulse_duration"),
                "nshots": self.run_value("shots"),
            },
        )

    @override
    def pre_fit_raw_data(self, output: ProtocolOutput, target: QubitTarget) -> PreFitRawData:
        """Return the IQ samples against the drive amplitude in a.u."""
        trace = qubit_entry(output.data.data, target)
        return self.raw_data(target, iq_complex(trace.i, trace.q), {"amplitude_au": trace.amp})

    @override
    def postprocess(
        self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        output = self.protocol_output(run_result)
        target = self.qibocal_backend(backend).target(qid)
        trace = qubit_entry(output.data.data, target)
        try:
            fit = (
                finite_or_none(qubit_entry(output.results.amplitude, target)),
                finite_or_none(qubit_entry(output.results.length, target)),
            )
        except KeyError:
            fit = (None, None)
        amplitude, duration = fit
        # Qibocal fits the first principal component of (I, Q), so the data are plotted in
        # that space whenever the fit can be drawn; otherwise the IQ magnitude is shown.
        fit_y = rabi_amplitude_curve(fitted_entry(output.results, target), trace.amp)
        if fit_y is None:
            y, y_title = iq_magnitude(trace.i, trace.q), "Signal magnitude (a.u.)"
        else:
            y = match_sign(principal_component(trace.i, trace.q), fit_y)
            y_title = "Signal, first principal component (a.u.)"
        figure = signal_figure(
            title=f"Rabi amplitude Q{qid}",
            x=trace.amp,
            y=y,
            x_title="Drive amplitude (a.u.)",
            y_title=y_title,
            fit_x=None if fit_y is None else trace.amp,
            fit_y=fit_y,
            marker_x=amplitude,
            marker_label="pi_amplitude",
        )
        if amplitude is None or amplitude <= 0 or duration is None or duration <= 0:
            return PostProcessResult(
                output_parameters={},
                figures=[figure],
                validation_error=f"Rabi fit failed for qid={qid}",
            )
        self.output_parameters["pi_amplitude"].value = amplitude
        self.output_parameters["pi_duration"].value = duration
        return PostProcessResult(
            output_parameters=self.attach_execution_id(execution_id), figures=[figure]
        )
